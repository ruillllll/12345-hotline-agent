"""Public policy intake, independent review, and publication to the fact plane."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from app.storage.store import DataStore

from .access import Action, ScopeCode, allows
from .memory import PUBLIC, AuditTrail
from .models import Policy, PolicyClause, PolicyVersion
from .policy_facts import CLAUSES, POLICIES, VERSIONS, PolicyFactPlane, PolicyQuery
from .policy_retrieval import QueryEmbeddings
from .workbench import PRINCIPALS

DRAFTS = "gov12345_policy_intake"
REVIEWS = "gov12345_policy_reviews"


class IngestError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        self.status = status
        self.detail = detail


class ClauseIndex(Protocol):
    async def upsert_clauses(self, rows: Sequence[tuple[str, list[float]]]) -> None: ...


class PolicyManifest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    assignment_id: ScopeCode
    policy: Policy
    version: PolicyVersion
    source_text: str = Field(min_length=1, max_length=1_000_000)
    clauses: tuple[PolicyClause, ...] = Field(min_length=1, max_length=300)

    @model_validator(mode="after")
    def verify_snapshot(self) -> PolicyManifest:
        policy, version = self.policy, self.version
        if policy.synthetic or policy.data_classes != PUBLIC or policy.current_version_id is not None:
            raise ValueError("政策入库仅接收未发布的公开政策")
        if version.policy_id != policy.id or version.status != "draft" or version.review_status != "draft":
            raise ValueError("政策版本必须关联到本次提交的政策，并且处于草稿状态")
        if (version.version == 1) == (version.supersedes_version_id is not None):
            raise ValueError("首版不得携带前版，后续版本必须指定前版")
        if version.supersedes_version_id == version.id:
            raise ValueError("政策版本不得替代自身")
        if version.published_on is None or version.effective_from is None:
            raise ValueError("必须注明发布日期和生效日期")
        url = version.source_url
        if url.scheme != "https" or url.username is not None or url.password is not None:
            raise ValueError("官方来源须为无凭据的 HTTPS 链接")
        if not version.source_sha256 or version.source_sha256.lower() != hashlib.sha256(
            self.source_text.encode("utf-8"),
        ).hexdigest():
            raise ValueError("来源 SHA-256 与文本快照不一致")
        if len({clause.id for clause in self.clauses}) != len(self.clauses):
            raise ValueError("条款 ID 不得重复")
        if len({clause.locator for clause in self.clauses}) != len(self.clauses):
            raise ValueError("条款定位不得重复")
        for clause in self.clauses:
            if (
                clause.policy_version_id != version.id or len(clause.id.encode("utf-8")) > 256
                or len(clause.text) > 8_000 or clause.text not in self.source_text
            ):
                raise ValueError("条款须关联本版本，并逐字出现在来源文本快照内")
        if len(self.model_dump_json().encode("utf-8")) > 5_000_000:
            raise ValueError("入库清单超过大小上限")
        return self


class PolicyIngest:
    def __init__(
        self, store: DataStore, index: ClauseIndex | None, embeddings: QueryEmbeddings | None,
    ) -> None:
        self.store = store
        self.facts = PolicyFactPlane(store)
        self.audit = AuditTrail(store)
        self.index = index
        self.embeddings = embeddings

    async def management_assignments(self, actor: str) -> dict:
        assignments = []
        principal = await self.store.get(PRINCIPALS, actor)
        raw = (principal or {}).get("assignments", {})
        if not isinstance(raw, dict):
            raw = {}
        for assignment_id, value in raw.items():
            try:
                query = PolicyQuery.model_validate({key: item for key, item in value.items() if key != "as_of"})
            except (AttributeError, TypeError, ValidationError):
                continue
            can_submit = allows(query.grants, Action.CONFIGURE, query.scope, PUBLIC)
            can_review = allows(query.grants, Action.REVIEW_DRAFT, query.scope, PUBLIC)
            if can_submit or can_review:
                assignments.append({
                    "id": assignment_id, "scope": query.scope, "matter_code": query.matter_code,
                    "allowed_levels": sorted(query.allowed_levels),
                    "can_submit": can_submit, "can_review": can_review,
                })
        return {
            "assignments": assignments,
            "index_configured": self.index is not None and self.embeddings is not None,
        }

    async def authorize_preview(self, actor: str, assignment_id: str) -> None:
        await self._query(actor, assignment_id, Action.CONFIGURE)

    async def list_intake(self, actor: str, assignment_id: str) -> list[dict]:
        query = await self._query(actor, assignment_id, (Action.CONFIGURE, Action.REVIEW_DRAFT))
        results = []
        for row in await self.store.find(DRAFTS):
            try:
                manifest = PolicyManifest.model_validate(row["manifest"])
                if manifest.assignment_id != assignment_id:
                    continue
                self._check_policy_scope(manifest.policy, query)
            except (KeyError, TypeError, ValidationError, IngestError):
                continue
            decision = await self.store.get(REVIEWS, manifest.version.id)
            status = (decision or {}).get("decision", "in_review")
            if status not in {"approved", "rejected"}:
                status = "in_review"
            policy = await self.facts._get(POLICIES, manifest.policy.id, Policy)
            current = (
                await self.facts._get(VERSIONS, policy.current_version_id, PolicyVersion)
                if policy and policy.current_version_id else None
            )
            # Partial index writes leave orphaned fact rows. Only a published head or its chain counts.
            if current and current.policy_id == manifest.policy.id:
                ancestors = await self.facts._ancestors(current)
                if ancestors is not None and manifest.version.id in {current.id, *ancestors}:
                    status = "published"
            results.append({
                "version_id": manifest.version.id, "title": manifest.policy.title, "status": status,
                "submitted_by": row["submitted_by"], "submitted_at": row["submitted_at"],
            })
        await self._audit(actor, query, "policy_list", assignment_id)
        return sorted(results, key=lambda row: (row["submitted_at"], row["version_id"]), reverse=True)

    async def stage(self, actor: str, manifest: PolicyManifest) -> dict:
        query = await self._query(actor, manifest.assignment_id, Action.CONFIGURE)
        self._check_policy_scope(manifest.policy, query)
        version_id = manifest.version.id
        row = {
            "_id": version_id,
            "submitted_by": actor,
            "submitted_at": datetime.now(timezone.utc).isoformat(),
            "manifest": manifest.model_dump(mode="json"),
        }
        await self._audit(actor, query, "policy_stage", version_id)
        if not await self.store.insert_once(DRAFTS, row):
            existing = await self.store.get(DRAFTS, version_id)
            if (
                existing is None or existing["submitted_by"] != actor
                or PolicyManifest.model_validate(existing["manifest"]) != manifest
            ):
                raise IngestError(409, "该版本 ID 已提交")
        return {"version_id": version_id, "status": "in_review"}

    async def inspect(self, actor: str, version_id: str, assignment_id: str) -> dict:
        query, row, manifest = await self._draft(
            actor, version_id, assignment_id, (Action.CONFIGURE, Action.REVIEW_DRAFT),
        )
        await self._audit(actor, query, "policy_inspect", version_id)
        review = await self.store.get(REVIEWS, version_id)
        return {
            "manifest": manifest, "submitted_by": row["submitted_by"],
            "submitted_at": row["submitted_at"], "review": review,
        }

    async def review(
        self, actor: str, version_id: str, assignment_id: str, *, approve: bool,
        verified_official_source: bool = False,
    ) -> dict:
        query, submitted, manifest = await self._draft(actor, version_id, assignment_id, Action.REVIEW_DRAFT)
        if actor == submitted["submitted_by"]:
            raise IngestError(403, "提交人不能审核自己的政策版本")
        if approve and not verified_official_source:
            raise IngestError(422, "批准前须确认官方来源、文本与条款位置")
        decision = "approved" if approve else "rejected"
        row = {
            "_id": version_id, "decision": decision, "reviewed_by": actor,
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
            "source_sha256": manifest.version.source_sha256,
            "verified_official_source": verified_official_source,
        }
        await self._audit(actor, query, f"policy_{decision}", version_id)
        if not await self.store.insert_once(REVIEWS, row):
            existing = await self.store.get(REVIEWS, version_id)
            if existing is None or existing["decision"] != decision or existing["reviewed_by"] != actor:
                raise IngestError(409, "该版本已有审核决定")
        return {"version_id": version_id, "status": decision}

    async def publish(self, actor: str, version_id: str, assignment_id: str) -> dict:
        query, submitted, manifest = await self._draft(actor, version_id, assignment_id, Action.CONFIGURE)
        decision = await self.store.get(REVIEWS, version_id)
        if (
            not decision or decision.get("decision") != "approved"
            or not decision.get("reviewed_by") or decision["reviewed_by"] == submitted["submitted_by"]
            or decision.get("verified_official_source") is not True
            or decision.get("source_sha256") != manifest.version.source_sha256
        ):
            raise IngestError(409, "该版本尚未经独立来源审核")

        version = manifest.version.model_copy(update={"review_status": "approved", "status": "active"})
        head = await self.store.get(POLICIES, manifest.policy.id)
        if head and head.get("current_version_id") == version_id:
            policy = self.facts._parse(head, Policy)
            if (
                policy != manifest.policy.model_copy(update={"current_version_id": version_id})
                or await self.facts._get(VERSIONS, version_id, PolicyVersion) != version
            ):
                raise IngestError(409, "当前版本与提交清单不一致")
            await self._mark_previous_superseded(version)
            return {"version_id": version_id, "status": "published"}
        if not self.facts._effective(version, query.as_of):
            raise IngestError(409, "该政策版本在当前日期未生效")
        await self._check_chain(head, manifest, query)
        if self.index is None or self.embeddings is None:
            raise IngestError(503, "政策向量索引尚未配置，当前版本保持原状")

        await self._audit(actor, query, "policy_publish_attempt", version_id)
        await self._insert_record(VERSIONS, version)
        for clause in manifest.clauses:
            await self._insert_record(CLAUSES, clause)
        await self._index(manifest)

        policy = manifest.policy.model_copy(update={"current_version_id": version_id})
        final = self._row(policy)
        if head is None:
            switched = await self.store.insert_once(POLICIES, final)
        else:
            switched = await self.store.compare_and_replace(
                POLICIES, final, {"current_version_id": version.supersedes_version_id},
            )
        if not switched:
            observed = await self.store.get(POLICIES, policy.id)
            if observed is None or observed.get("current_version_id") != version_id:
                raise IngestError(409, "政策当前版本已变更，请核对版本链")
        await self._mark_previous_superseded(version)
        return {"version_id": version_id, "status": "published"}

    async def _mark_previous_superseded(self, version: PolicyVersion) -> None:
        if not version.supersedes_version_id:
            return
        previous = await self.store.get(VERSIONS, version.supersedes_version_id)
        if previous and previous.get("policy_id") == version.policy_id and previous.get("status") == "active":
            await self.store.compare_and_replace(
                VERSIONS, {**previous, "status": "superseded"},
                {"status": "active", "policy_id": version.policy_id},
            )

    async def _query(self, actor: str, assignment_id: str, action: Action | tuple[Action, ...]) -> PolicyQuery:
        principal = await self.store.get(PRINCIPALS, actor)
        try:
            raw = principal["assignments"][assignment_id] if principal else {}
            query = PolicyQuery.model_validate({key: value for key, value in raw.items() if key != "as_of"})
            actions = action if isinstance(action, tuple) else (action,)
            if any(allows(query.grants, item, query.scope, PUBLIC) for item in actions):
                return query
        except (AttributeError, KeyError, TypeError, ValidationError):
            pass
        raise IngestError(403, "未获得该事项的公开政策管理权限")

    @staticmethod
    def _check_policy_scope(policy: Policy, query: PolicyQuery) -> None:
        scope = query.scope
        if (
            policy.applicable_region_codes != {scope.region_code} or policy.level not in query.allowed_levels
            or policy.business_line != scope.business_line or policy.department_id != scope.department_id
            or policy.matter_codes != {query.matter_code}
        ):
            raise IngestError(403, "清单超出受信分配的地域、层级、条线、部门或事项")

    async def _draft(
        self, actor: str, version_id: str, assignment_id: str, action: Action | tuple[Action, ...],
    ) -> tuple[PolicyQuery, dict, PolicyManifest]:
        query = await self._query(actor, assignment_id, action)
        row = await self.store.get(DRAFTS, version_id)
        if not row:
            raise IngestError(404, "政策版本未找到")
        manifest = PolicyManifest.model_validate(row["manifest"])
        if manifest.assignment_id != assignment_id:
            raise IngestError(404, "政策版本未找到")
        self._check_policy_scope(manifest.policy, query)
        return query, row, manifest

    async def _check_chain(self, head: dict | None, manifest: PolicyManifest, query: PolicyQuery) -> None:
        version = manifest.version
        if head is None:
            if version.version != 1:
                raise IngestError(409, "政策首个发布版本须为 1")
            return
        existing = self.facts._parse(head, Policy)
        if existing is None or existing.synthetic or existing.data_classes != PUBLIC or not existing.current_version_id:
            raise IngestError(409, "现有政策记录不适用于该发布流程")
        self._check_policy_scope(existing, query)
        if existing.current_version_id != version.supersedes_version_id:
            raise IngestError(409, "新版本必须直接替代已发布的当前版本")
        previous = await self.facts._get(VERSIONS, existing.current_version_id, PolicyVersion)
        if (
            previous is None or previous.policy_id != version.policy_id or previous.version != version.version - 1
            or previous.review_status != "approved" or await self.facts._ancestors(previous) is None
            or (previous.effective_from is not None and version.effective_from < previous.effective_from)
        ):
            raise IngestError(409, "政策版本链或生效日期无效")

    async def _index(self, manifest: PolicyManifest) -> None:
        try:
            for offset in range(0, len(manifest.clauses), 32):
                clauses = manifest.clauses[offset:offset + 32]
                vectors = await self.embeddings.embed([
                    "\n".join(filter(None, (
                        manifest.policy.title, manifest.policy.document_number, clause.locator, clause.text,
                    ))) for clause in clauses
                ])
                if len(vectors) != len(clauses) or not all(
                    vector and all(math.isfinite(value) for value in vector) and any(vector) for vector in vectors
                ):
                    raise ValueError("向量数量或内容无效")
                await self.index.upsert_clauses([(clause.id, vector) for clause, vector in zip(clauses, vectors)])
        except Exception as exc:
            raise IngestError(503, "政策向量索引写入失败，当前版本保持原状") from exc

    async def _insert_record(self, collection: str, record: BaseModel) -> None:
        row = self._row(record)
        if not await self.store.insert_once(collection, row):
            current = await self.store.get(collection, row["_id"])
            if current is None or self.facts._parse(current, type(record)) != record:
                raise IngestError(409, "版本或条款 ID 已被另一条事实占用")

    async def _audit(self, actor: str, query: PolicyQuery, operation: str, version_id: str) -> None:
        await self.audit.record(
            actor, query.scope, operation, "policy_version", version_id, version_id, data_classes=PUBLIC,
        )

    @staticmethod
    def _row(model: BaseModel) -> dict:
        row = model.model_dump(mode="json")
        row["_id"] = row.pop("id")
        return row
