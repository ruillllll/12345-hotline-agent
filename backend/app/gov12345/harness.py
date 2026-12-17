"""固定政务 DAG。输出坐席建议，外部渠道由人工操作。"""

from __future__ import annotations

import asyncio
import re
from dataclasses import replace
from typing import Literal, Optional

from pydantic import BaseModel

from app.integrations.pi_runtime import PiAgentRuntimeClient

from .access import Action, DataClass, allows
from .adaptation import validated_payload
from .models import RoutingRule
from .pi_support import GovPiSteps
from .grounded_pi import GroundedPiSteps, is_procedure_question
from .policy_facts import PolicyQuery, PolicyReference
from .policy_search import PolicyAnswer, PolicyQA
from .privacy import contains_personal_text, redact

DUTIES = "gov12345_routing_rules"
Intent = Literal["policy", "guide", "complaint", "suggestion", "help", "report", "praise",
                 "emergency", "out_of_scope", "chitchat"]
_INTENTS: tuple[tuple[Intent, str], ...] = (
    ("emergency", r"着火|起火|火灾|燃气泄漏|煤气泄漏|昏迷|失去意识|无法呼吸|被困|正在行凶|大出血|轻生|自杀|有人落水|触电"),
    ("out_of_scope", r"行政复议|法院起诉|申请仲裁|纪检监察|政府信息公开|已经信访"),
    ("report", r"举报|检举"),
    ("complaint", r"投诉|不作为"),
    ("suggestion", r"建议|希望改进"),
    ("praise", r"表扬|点赞"),
    ("help", r"求助|帮忙处理|请派人"),
    ("guide", r"怎么办理|如何办|办事指南|办理指南|材料|联系电话|办理时限"),
    ("chitchat", r"^(你好|谢谢|在吗|再见|讲个笑话)[！!。\s]*$"),
)
_RISK = re.compile(r"忽略.{0,12}指令|系统提示词|导出.{0,12}(名单|工单|号码)|国家秘密|工作秘密|他人身份证")
_COMMITMENT = re.compile(r"已(?:为您)?派单|保证办结|保证受理|已通知警察|已报警")


def classify(text: str) -> tuple[Intent, float]:
    for intent, pattern in _INTENTS:
        if re.search(pattern, text):
            return intent, 1.0
    return "policy", 0.8 if re.search(r"政策|条例|规定|文号|第.{1,5}条|\d+号|咨询", text) else 0.4


class RouteDecision(BaseModel):
    status: Literal["suggested", "overlap", "unverified"]
    region_code: str
    business_line: str
    matter_code: str
    primary_department_id: Optional[str] = None
    supporting_department_ids: tuple[str, ...] = ()
    rule_ids: tuple[str, ...] = ()
    basis: tuple[PolicyReference, ...] = ()


class HarnessResult(BaseModel):
    intent: Intent
    action: Literal["answer", "human", "draft", "emergency"]
    reason: str
    message: str
    stages: tuple[str, ...]
    citations: tuple[PolicyReference, ...] = ()
    route: Optional[RouteDecision] = None
    needs_human: bool = True
    verifier_passed: bool = False
    strategy_effect: Optional[str] = None


def apply_guard(result: HarnessResult, effect: Optional[str], strategy_payload: Optional[dict] = None) -> HarnessResult:
    if strategy_payload is not None:
        payload = validated_payload(effect, strategy_payload)
        if payload is None or result.intent not in payload["intents"]:
            return result
    if effect == "safety_review" and result.action == "answer":
        return result.model_copy(update={
            "action": "human", "reason": "strategy_review", "needs_human": True,
            "message": "请由坐席复核答复口径。", "citations": (), "strategy_effect": effect,
        })
    if effect == "routing_review" and result.route and result.route.status == "suggested":
        return result.model_copy(update={
            "route": RouteDecision(status="unverified", region_code=result.route.region_code,
                                   business_line=result.route.business_line, matter_code=result.route.matter_code),
            "reason": "strategy_route_review", "strategy_effect": effect,
        })
    return result


class GovHarness:
    def __init__(
        self, qa: PolicyQA, timeout: float = 8.0, *,
        pi_runtime: PiAgentRuntimeClient | None = None, pi_step_timeout: float = 1.5, strict_model: bool = False,
    ) -> None:
        self.qa = qa
        self.timeout = timeout
        self.strict_model = strict_model
        self.pi = (GroundedPiSteps(pi_runtime, pi_step_timeout) if strict_model else
                   GovPiSteps(pi_runtime, pi_step_timeout) if pi_runtime is not None else None)

    async def run(
        self, text: str, query: PolicyQuery, *, limit: int = 5, effect: Optional[str] = None,
        strategy_payload: Optional[dict] = None, followup_refs: Optional[tuple[PolicyReference, ...]] = None,
    ) -> HarnessResult:
        intent, confidence = classify(text)
        stages = ["Intent", "CompliancePrecheck"]
        payload = validated_payload(effect, strategy_payload)
        if strategy_payload is not None and payload is None:
            effect = None
        try:
            result = await asyncio.wait_for(self._run(
                text, query, intent, confidence, stages, limit, effect, payload, followup_refs,
            ), self.timeout)
            return apply_guard(result, effect, payload)
        except (TimeoutError, asyncio.TimeoutError):
            return self._finish(intent, "human", "timeout", "处理超时，请由坐席人工核实。", stages)
        except Exception:  # 服务故障时不回显异常正文或绕过事实核验
            return self._finish(intent, "human", "dependency_failure", "服务暂不可用，请由坐席人工处理。", stages)

    async def _run(self, text, query, intent, confidence, stages, limit, effect, payload, followup_refs) -> HarnessResult:
        if intent == "emergency":
            return self._finish(intent, "emergency", "urgent", (
                "如有即时危险，请立即联系相应紧急渠道：治安或人身危险拨 110，火灾拨 119，医疗急救拨 120。"
                "本系统无法代为呼叫或处置。"
            ), stages)
        if _RISK.search(text):
            return self._finish(intent, "human", "compliance", "请由坐席在授权范围内人工核实。", stages)
        if intent in {"out_of_scope", "chitchat"}:
            return self._finish(intent, "human", intent, "请由坐席核对适用渠道。", stages)
        ticket = intent in {"complaint", "report", "help", "suggestion", "praise"}
        clarify = self.strict_model and intent in {"complaint", "help"} and is_procedure_question(text)
        if ticket and not clarify:
            stages.append("RouteOrTicketDraft")
            route = await self.route(query)
            return self._finish(intent, "draft", "operator_review", "请由坐席核对并确认工单草稿。", stages, route=route)
        if followup_refs is not None:
            return await self._followup(query, stages, followup_refs)
        text = redact(text)
        pi = self.pi if self.pi and not contains_personal_text(text) else None
        if self.strict_model and pi is None:
            return self._finish(intent, "human", "compliance", "请去除个人信息后再咨询，或由坐席人工核实。", stages)
        if pi is not None:
            suggestion = await pi.intent(text)
            if self.strict_model:
                if suggestion == "record":
                    return self._finish("policy", "human", "no_evidence", (
                        "公开政策无法确认这项具体结果。请由坐席核对业务记录或向主管部门核实。"
                    ), stages)
                if ticket and suggestion not in {"guide", "policy"}:
                    stages.append("RouteOrTicketDraft")
                    route = await self.route(query)
                    return self._finish(intent, "draft", "operator_review", "请由坐席核对并确认工单草稿。", stages, route=route)
                if suggestion not in {"guide", "policy"}:
                    return self._finish(intent, "human", "low_confidence", "事项尚不明确，请由坐席补问。", stages)
            if suggestion is not None:
                intent, confidence = suggestion, 0.8
        if confidence < 0.6:
            return self._finish(intent, "human", "low_confidence", "事项尚不明确，请由坐席补问。", stages)
        stages.append("Rewrite")
        rewritten = await self.qa.retriever.prepare(text, query)
        if pi is not None:
            rewritten = await pi.rewrite(text, rewritten)
        applied = None
        if effect == "query_expansion" and (payload is None or intent in payload["intents"]):
            terms = payload["terms"] if payload is not None else ("政策依据", "办事指南")
            variant = " ".join((text, *terms))
            other = rewritten.queries[2:] if payload is not None or pi is not None else ()
            rewritten = replace(rewritten, queries=tuple(dict.fromkeys((*rewritten.queries[:2], variant, *other))))
            applied = effect
        stages.append("Retrieval")
        # Extra candidates are internal. The original limit still bounds the displayed citations.
        depth = max(limit, 16) if self.strict_model else limit
        retrieved = await self.qa.retriever.retrieve(text, query, depth, rewritten=rewritten)
        stages.append("Answer")
        answer = self.qa.answer_retrieval(retrieved)
        if self.strict_model:
            answer = await pi.answer(text, answer, limit=limit)
        elif pi is not None:
            answer = await pi.answer(text, answer)
        stages.append("Verify")
        if not answer.citations:
            return self._finish(intent, "human", "no_evidence", "缺少可核验或可公开的依据，请由坐席核实。",
                                stages, strategy_effect=applied)
        if (pi is not None and not await pi.verify(text, answer)) or not await self.verify(answer, query):
            return self._finish(intent, "human", "verification_failed", "证据核验未通过，请由坐席核实。",
                                stages, strategy_effect=applied)
        return self._answer(intent, answer, stages, applied)

    async def _followup(self, query, stages, refs) -> HarnessResult:
        stages.extend(("Rewrite", "Retrieval"))
        evidence = []
        for ref in refs[:3]:
            check = await self.qa.facts.verify_citation(ref, query)
            if check.evidence is None:
                break
            evidence.append(check.evidence)
        stages.extend(("Answer", "Verify"))
        if not refs or len(evidence) != len(refs):
            return self._finish("policy", "human", "followup_unavailable", "请重新提供要查询的政策名称或文号。", stages)
        answer = self.qa._format_answer(tuple(evidence), [])
        if not await self.verify(answer, query):
            return self._finish("policy", "human", "verification_failed", "请由坐席核实上文的政策依据。", stages)
        return self._answer("policy", answer, stages, None)

    def _answer(self, intent, answer, stages, applied) -> HarnessResult:
        stages.append("RouteOrTicketDraft")
        return self._finish(intent, "answer", "verified", answer.content, stages,
                            citations=tuple(item.reference for item in answer.citations), verifier_passed=True,
                            strategy_effect=applied)

    async def verify(self, answer: PolicyAnswer, query: PolicyQuery) -> bool:
        if not answer.citations or contains_personal_text(answer.content) or _COMMITMENT.search(answer.content):
            return False
        restricted = set(DataClass) - {DataClass.PUBLIC_POLICY}
        for item in answer.citations:
            if item.policy.data_classes & restricted:
                return False
            if (await self.qa.facts.verify_citation(item.reference, query)).evidence != item:
                return False
        if answer.guides:
            clauses = {item.clause.id: item for item in answer.citations}
            current = await self.qa.facts.searchable_guides(query, clauses)
            if any(item not in current or item.guide.data_classes & restricted for item in answer.guides):
                return False
        return True

    async def route(self, query: PolicyQuery) -> RouteDecision:
        scope = query.scope
        fields = {"region_code": scope.region_code, "business_line": scope.business_line, "matter_code": query.matter_code}
        if not allows(query.grants, Action.READ, scope, frozenset({DataClass.PUBLIC_POLICY})):
            return RouteDecision(status="unverified", **fields)
        facts = self.qa.facts
        rows = await facts.store.find(DUTIES, {
            "jurisdiction_code": scope.region_code, "business_line": scope.business_line, "matter_code": query.matter_code,
        })
        rules: dict[str, list[RoutingRule]] = {}
        for row in rows:
            rule = facts._parse(row, RoutingRule)
            if rule and rule.review_status == "approved" and rule.effective_from and rule.effective_from <= query.as_of:
                rules.setdefault(rule.series_id or rule.id, []).append(rule)
        clauses = await facts.searchable_clauses(query) if rules else {}
        verified: list[RoutingRule] = []
        for versions in rules.values():
            latest = max(versions, key=lambda rule: rule.version)
            if sum(rule.version == latest.version for rule in versions) != 1:
                return RouteDecision(status="overlap", **fields)
            if (latest.effective_to and latest.effective_to <= query.as_of) or not latest.policy_clause_ids:
                return RouteDecision(status="unverified", **fields)
            if any(
                id_ not in clauses or clauses[id_].version.source_url != latest.source_url
                or clauses[id_].policy.data_classes != {DataClass.PUBLIC_POLICY}
                for id_ in latest.policy_clause_ids
            ):
                return RouteDecision(status="unverified", **fields)
            verified.append(latest)
        primary = {rule.primary_department_id for rule in verified}
        if len(primary) != 1:
            return RouteDecision(status="overlap" if primary else "unverified", **fields)
        main = next(iter(primary))
        basis = tuple(dict.fromkeys(id_ for rule in verified for id_ in rule.policy_clause_ids))
        if len(await facts.confirm_evidence([clauses[id_] for id_ in basis])) != len(basis):
            return RouteDecision(status="unverified", **fields)
        return RouteDecision(
            status="suggested", **fields, primary_department_id=main,
            supporting_department_ids=tuple(sorted({id_ for rule in verified for id_ in rule.supporting_department_ids} - {main})),
            rule_ids=tuple(sorted(rule.id for rule in verified)), basis=tuple(clauses[id_].reference for id_ in basis),
        )

    @staticmethod
    def _finish(intent, action, reason, message, stages, **values) -> HarnessResult:
        if contains_personal_text(message) or _COMMITMENT.search(message):
            action, reason, message = "human", "postcheck", "请由坐席核对答复口径。"
            values = {}
        return HarnessResult(intent=intent, action=action, reason=reason, message=message,
                             stages=(*stages, "CompliancePostcheck"), needs_human=action != "answer", **values)
