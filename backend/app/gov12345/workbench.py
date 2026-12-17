"""坐席工作台。所有提交都留在本系统的内部待分办队列。"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .access import Action, ScopeCode, allows
from .harness import GovHarness, HarnessResult, classify
from .loop import Cause, Disposition, GovLoop, SignalKind, Source
from .memory import CASE, PUBLIC, AuditTrail, GovMemory
from .policy_facts import PolicyQuery, PolicyReference
from .privacy import MASK, contains_contact, contains_personal_text, redact, redact_location

PRINCIPALS = "gov12345_principals"
CASES = "gov12345_cases"


class DeskError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        self.status, self.detail = status, detail


class RequestFields(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Start(RequestFields):
    assignment_id: ScopeCode
    text: str = Field(min_length=1, max_length=2000)
    session_id: Optional[ScopeCode] = Field(default=None, max_length=96)


class Revision(RequestFields):
    revision: int = Field(ge=1)


class EditDraft(Revision):
    summary: Optional[str] = Field(default=None, min_length=1, max_length=2000)
    occurred_at: Optional[str] = Field(default=None, max_length=80)
    location: Optional[str] = Field(default=None, max_length=100)
    expectation: Optional[str] = Field(default=None, max_length=250)


class Followup(Revision):
    callback_status: Literal["pending", "reached", "unreachable"]
    satisfaction: Optional[Literal["positive", "neutral", "negative"]] = None


class FeedbackBody(Revision):
    source: Source
    disposition: Disposition
    causes: tuple[Cause, ...] = Field(default=(), max_length=7)


class SignalBody(RequestFields):
    revision: int = Field(ge=1, strict=True)
    kind: SignalKind


class DraftFields(BaseModel):
    intent: str
    matter_code: str
    region_code: str
    urgency: Literal["operator_review"] = "operator_review"
    summary: str
    occurred_at: Optional[str] = None
    location: Optional[str] = None
    expectation: Optional[str] = None
    contact: Optional[str] = None
    field_sources: dict[str, str]
    missing_fields: tuple[str, ...]
    policy_refs: tuple[PolicyReference, ...] = ()


_LABELS = {"occurred_at": "发生时间", "location": "发生地点", "expectation": "希望|诉求期望"}
_POLICY_FOLLOWUP = re.compile(
    r"(?:(?:刚才|之前|前面|上面|上一条)(?:提到的|说的|的)?)?"
    r"(?:(?:这|那|该)(?:一)?条(?:政策|规定|条款)?的?)?"
    r"(?:原文|(?:政策)?依据)(?:是什么|是哪一条|呢)?[?。]?"
)


def extract_draft(text: str, result: HarnessResult, query: PolicyQuery) -> DraftFields:
    fields = {}
    for field, label in _LABELS.items():
        match = re.search(rf"(?:{label})[：:]\s*([^，,；;。\n]+)", text)
        if match:
            sanitizer = redact_location if field == "location" else redact
            fields[field] = sanitizer(match[1].strip())[:250]
    has_contact = contains_contact(text)
    return DraftFields(
        intent=result.intent, matter_code=query.matter_code, region_code=query.scope.region_code,
        summary=redact(text), contact=MASK if has_contact else None,
        field_sources={"summary": "redacted_input", "intent": "intent_rules", "region_code": "trusted_assignment",
                       "matter_code": "trusted_assignment", **{key: "explicit_label" for key in fields},
                       **({"contact": "presence_only"} if has_contact else {})},
        missing_fields=tuple(key for key in _LABELS if key not in fields),
        policy_refs=result.citations, **fields,
    )


class Workbench:
    def __init__(self, harness: GovHarness, memory: GovMemory, audit: AuditTrail) -> None:
        self.harness, self.memory, self.audit = harness, memory, audit
        self.store = audit.store
        self.loop = GovLoop(self.store, harness)

    async def assignments(self, actor: str, action: Action = Action.READ) -> dict[str, PolicyQuery]:
        record = await self.store.get(PRINCIPALS, actor)
        if not record or not isinstance(record.get("assignments"), dict):
            return {}
        assignments = {}
        for key, value in record["assignments"].items():
            try:
                query = PolicyQuery.model_validate({k: v for k, v in value.items() if k != "as_of"})
                if allows(query.grants, action, query.scope, CASE | PUBLIC):
                    assignments[key] = query
            except (AttributeError, TypeError, ValidationError):
                continue
        return assignments

    async def start(self, actor: str, body: Start) -> dict:
        query = (await self.assignments(actor)).get(body.assignment_id)
        if query is None:
            raise DeskError(403, "未获得该事项的政务授权")
        case_id = uuid4().hex
        session = body.session_id or case_id
        await self.audit.record(actor, query.scope, "query", "interaction", case_id, case_id)
        emergency = classify(body.text)[0] == "emergency"
        strategy, group = None, "baseline"
        if emergency:
            result = await self.harness.run(body.text, query)
        else:
            followup = _POLICY_FOLLOWUP.fullmatch(unicodedata.normalize("NFKC", body.text).strip()) is not None
            context = await self.memory.build(
                actor, session, query, assignment_id=body.assignment_id, load_followup=followup,
            )
            strategy, group = await self.loop.select(query, actor)
            effect = strategy["effect"] if strategy and group == "candidate" else None
            options = {}
            if followup:
                options["followup_refs"] = context.followup_refs
            if effect and strategy.get("payload") is not None:
                options["strategy_payload"] = strategy["payload"]
            result = await self.harness.run(
                body.text, query, limit=3 if "concise" in context.hints else 5, effect=effect, **options,
            )
        # 长期交互记录保留版本指针和结构化结果，普通回复正文仅在本次请求中返回。
        persisted = result.model_dump(mode="json")
        if result.action == "answer":
            persisted["message"] = "已保留历史引用，使用前请重新核验。"
        can_draft = allows(query.grants, Action.EDIT_DRAFT, query.scope, CASE)
        draft = extract_draft(body.text, result, query) if result.action == "draft" and can_draft else None
        row = {
            "_id": case_id, "owner": actor, "scope": query.scope.model_dump(), "assignment_id": body.assignment_id,
            "matter_code": query.matter_code,
            "status": "draft" if draft else "recorded", "revision": 1, "result": persisted,
            "draft": draft.model_dump(mode="json") if draft else None,
            "summary_redacted": draft.summary if draft else redact(body.text) if result.action == "answer" else "",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "callback_status": "pending", "satisfaction": None, "handling_department_id": None,
        }
        if not await self.store.insert_once(CASES, row):
            raise RuntimeError("交互 ID 冲突")
        await self.loop.observe(
            case_id, query, result, strategy, group, has_missing_fields=bool(draft and draft.missing_fields),
        )
        for ref in result.citations:
            await self.audit.record(actor, query.scope, "cite", "policy_clause", ref.clause_id, case_id)
        if result.route and result.route.primary_department_id:
            await self.audit.record(actor, query.scope, "route_suggestion", "department",
                                    result.route.primary_department_id, case_id)
        if not emergency:
            await self.memory.remember(
                actor, session, query, result.intent, result.citations if result.action == "answer" else (),
                assignment_id=body.assignment_id,
            )
        response = {**self.public(row), "result": result.model_dump(mode="json")}
        if body.session_id is None:
            response["session_id"] = session
        return response

    async def load(self, actor: str, case_id: str, *, edit: bool = False, review: bool = False) -> tuple[dict, PolicyQuery]:
        row = await self.store.get(CASES, case_id)
        if not row or (row.get("owner") != actor and not review):
            raise DeskError(404, "交互不存在")
        assignments = await self.assignments(actor)
        query = assignments.get(row["assignment_id"])
        if review:
            query = next((item for item in assignments.values()
                          if item.scope.model_dump() == row["scope"] and item.matter_code == row["matter_code"]
                          and allows(item.grants, Action.REVIEW_DRAFT, item.scope, CASE)), None)
        if query is None or query.scope.model_dump() != row["scope"] or query.matter_code != row["matter_code"]:
            raise DeskError(404, "交互不存在")
        if edit and not allows(query.grants, Action.EDIT_DRAFT, query.scope, CASE):
            raise DeskError(403, "未获得工单编辑授权")
        return row, query

    async def mutate(self, actor: str, case_id: str, operation: str, body: Revision) -> dict:
        row, query = await self.load(actor, case_id, edit=True)
        if row["revision"] != body.revision:
            raise DeskError(409, "修订已变化，请刷新")
        status = row["status"]
        if operation == "draft" and status == "recorded" and row["result"]["action"] == "answer":
            result = HarnessResult.model_validate(row["result"])
            row["draft"] = extract_draft(row["summary_redacted"], result, query).model_dump(mode="json")
            row["status"] = "draft"
        elif operation == "edit" and status in {"draft", "confirmed"} and isinstance(body, EditDraft):
            edits = {
                key: (redact_location(value) if key == "location" else redact(value))
                for key, value in body.model_dump(exclude={"revision"}, exclude_none=True).items()
            }
            row["draft"].update(edits)
            row["draft"]["field_sources"].update({key: "operator_edit" for key in edits})
            row["draft"]["missing_fields"] = [key for key in _LABELS if not row["draft"].get(key)]
            row["status"] = "draft"
            row.pop("confirmed_by", None)
            row["handling_department_id"] = None
        elif operation in {"confirm", "submit_local"} and status == ("draft" if operation == "confirm" else "confirmed"):
            await self._verify_draft(row, query)
            if operation == "confirm":
                row["confirmed_by"] = actor
                row["status"] = "confirmed"
                route = row["result"].get("route")
                row["handling_department_id"] = route.get("primary_department_id") if route else None
            else:
                if row.get("confirmed_by") != actor:
                    raise DeskError(403, "提交需要本人确认")
                row["status"] = "submitted_local"
        elif operation == "followup" and status == "submitted_local" and isinstance(body, Followup):
            row.update(body.model_dump(exclude={"revision"}))
        else:
            raise DeskError(409, "当前状态不允许该操作")
        request_id = uuid4().hex
        await self.audit.record(actor, query.scope, f"{operation}_attempt", "interaction", case_id, request_id)
        row.update(revision=body.revision + 1, last_actor=actor, last_operation=operation,
                   updated_at=datetime.now(timezone.utc).isoformat())
        if not await self.store.replace_revision(CASES, row, body.revision):
            raise DeskError(409, "修订已变化，请刷新")
        await self.audit.record(actor, query.scope, operation, "interaction", case_id, request_id)
        return self.public(row)

    async def evidence(self, actor: str, case_id: str) -> dict:
        row, query = await self.load(actor, case_id)
        result = HarnessResult.model_validate(row["result"])
        route = result.route
        references = (*result.citations, *(route.basis if route else ()))
        checks = []
        seen = set()
        for ref in references:
            key = (ref.policy_id, ref.version_id, ref.clause_id)
            if key in seen:
                continue
            seen.add(key)
            checked = await self.harness.qa.facts.verify_citation(ref, query)
            item = checked.evidence
            entry = {"reference": ref.model_dump(), "status": checked.status}
            if item and item.policy.data_classes == PUBLIC and not contains_personal_text(item.clause.text):
                entry.update(text=item.clause.text, locator=item.clause.locator, source=str(item.version.source_url))
                await self.audit.record(actor, query.scope, "cite_read", "policy_clause", ref.clause_id, case_id)
            elif item:
                entry["status"] = "manual_review"
            checks.append(entry)
        return {"citations": checks}

    async def feedback(self, actor: str, case_id: str, body: FeedbackBody) -> dict:
        row, query = await self.load(actor, case_id, review=body.source == "quality_review")
        action = Action.REVIEW_DRAFT if body.source == "quality_review" else Action.EDIT_DRAFT
        if not allows(query.grants, action, query.scope, CASE):
            raise DeskError(403, "未获得该反馈类型的授权")
        if row["revision"] != body.revision:
            raise DeskError(409, "修订已变化，请刷新")
        if body.source in {"citizen", "callback"} and row["status"] != "submitted_local":
            raise DeskError(409, "评价和回访须关联已内部提交的记录")
        try:
            key = await self.loop.feedback(case_id, query, body.revision, body.source, body.disposition, body.causes)
        except ValueError as exc:
            raise DeskError(409, str(exc)) from None
        await self.audit.record(actor, query.scope, "feedback", "interaction", case_id, key)
        return {"id": key}

    async def signal(self, actor: str, case_id: str, body: SignalBody) -> dict:
        row, query = await self.load(actor, case_id, edit=True)
        if row["revision"] != body.revision:
            raise DeskError(409, "修订已变化，请刷新")
        try:
            key, inserted = await self.loop.signal(case_id, query, body.revision, body.kind)
        except ValueError as exc:
            raise DeskError(409, str(exc)) from None
        if inserted:
            await self.audit.record(actor, query.scope, f"signal_{body.kind}", "interaction", case_id, key)
        return {"id": key}

    async def strategy_query(self, actor: str, assignment_id: str) -> PolicyQuery:
        query = (await self.assignments(actor, Action.CONFIGURE)).get(assignment_id)
        if query is None:
            raise DeskError(403, "未获得策略管理授权")
        return query

    async def _verify_draft(self, row: dict, query: PolicyQuery) -> None:
        for raw in row["draft"]["policy_refs"]:
            if not (await self.harness.qa.facts.verify_citation(PolicyReference.model_validate(raw), query)).evidence:
                raise DeskError(409, "政策引用已变化，请重新核验")
        route = row["result"].get("route")
        if route and route["status"] == "suggested":
            if (await self.harness.route(query)).model_dump(mode="json") != route:
                raise DeskError(409, "转办依据已变化，请重新核验")

    @staticmethod
    def public(row: dict) -> dict:
        return {"id": row["_id"], "handling_department_id": row.get("handling_department_id"), **{key: row[key] for key in (
            "status", "revision", "result", "draft", "callback_status", "satisfaction",
        )}}
