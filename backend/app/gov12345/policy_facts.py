"""政务政策事实平面。MongoDB 记录是条款、授权与版本的核验来源。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Literal, Optional, TypeVar

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.storage.store import DataStore

from .access import AccessGrant, AccessScope, Action, ScopeCode, allows
from .models import Policy, PolicyClause, PolicyLevel, PolicyVersion, ServiceGuide

POLICIES = "gov12345_policies"
VERSIONS = "gov12345_policy_versions"
CLAUSES = "gov12345_policy_clauses"
GUIDES = "gov12345_service_guides"

Record = TypeVar("Record", bound=BaseModel)
CHINA_TIME = timezone(timedelta(hours=8))


class PolicyQuery(BaseModel):
    """内部查询上下文，范围、层级和授权须由可信服务装配。"""

    model_config = ConfigDict(extra="forbid", frozen=True)

    scope: AccessScope
    matter_code: ScopeCode
    allowed_levels: frozenset[PolicyLevel] = Field(min_length=1)
    grants: tuple[AccessGrant, ...]
    as_of: date = Field(default_factory=lambda: datetime.now(CHINA_TIME).date())


class PolicyReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    policy_id: ScopeCode
    version_id: ScopeCode
    clause_id: ScopeCode


class PolicyEvidence(BaseModel):
    reference: PolicyReference
    policy: Policy
    version: PolicyVersion
    clause: PolicyClause


class GuideEvidence(BaseModel):
    guide: ServiceGuide
    support: tuple[PolicyEvidence, ...]


class CitationCheck(BaseModel):
    status: Literal["verified", "superseded", "unavailable"] = "unavailable"
    evidence: Optional[PolicyEvidence] = None


class PolicyFactPlane:
    def __init__(self, store: DataStore) -> None:
        self.store = store

    async def verify_citation(self, reference: PolicyReference, query: PolicyQuery) -> CitationCheck:
        return await self.resolve_candidate(reference.clause_id, query, expected=reference)

    async def searchable_clauses(self, query: PolicyQuery) -> dict[str, PolicyEvidence]:
        evidence: dict[str, PolicyEvidence] = {}
        rows = await self.store.find(POLICIES, {
            "business_line": query.scope.business_line, "department_id": query.scope.department_id,
        })
        for row in rows:
            policy = self._parse(row, Policy)
            if policy is None or not policy.current_version_id or not self._authorized(policy, query):
                continue
            version = await self._get(VERSIONS, policy.current_version_id, PolicyVersion)
            if (
                version is None or version.policy_id != policy.id or not self._effective(version, query.as_of)
                or await self._ancestors(version) is None
            ):
                continue
            for raw_clause in await self.store.find(CLAUSES, {"policy_version_id": version.id}):
                clause = self._parse(raw_clause, PolicyClause)
                if clause is not None:
                    reference = PolicyReference(policy_id=policy.id, version_id=version.id, clause_id=clause.id)
                    evidence[clause.id] = PolicyEvidence(
                        reference=reference, policy=policy, version=version, clause=clause,
                    )
        return evidence

    async def searchable_guides(
        self, query: PolicyQuery, clauses: dict[str, PolicyEvidence],
    ) -> list[GuideEvidence]:
        rows = await self.store.find(GUIDES, {
            "jurisdiction_code": query.scope.region_code, "matter_code": query.matter_code,
            "department_id": query.scope.department_id, "business_line": query.scope.business_line,
        })
        series: dict[tuple[str, str], list[ServiceGuide]] = {}
        for row in rows:
            guide = self._parse(row, ServiceGuide)
            if (
                guide is None or guide.synthetic or guide.review_status != "approved"
                or not guide.effective_from or guide.effective_from > query.as_of
            ):
                continue
            key = ("series", guide.series_id) if guide.series_id else ("matter", guide.matter_code)
            series.setdefault(key, []).append(guide)
        guides: list[GuideEvidence] = []
        for versions in series.values():
            versions.sort(key=lambda item: item.version, reverse=True)
            guide = versions[0]
            if (
                (len(versions) > 1 and versions[1].version == guide.version)
                or not guide.source_sha256
                or (guide.effective_to is not None and guide.effective_to <= query.as_of)
                or not allows(query.grants, Action.READ, query.scope, guide.data_classes)
                or not guide.policy_clause_ids or not all(id_ in clauses for id_ in guide.policy_clause_ids)
            ):
                continue
            guides.append(GuideEvidence(guide=guide, support=tuple(clauses[id_] for id_ in guide.policy_clause_ids)))
        return guides

    async def resolve_candidate(
        self, clause_id: str, query: PolicyQuery, *, expected: Optional[PolicyReference] = None,
    ) -> CitationCheck:
        clause = await self._get(CLAUSES, clause_id, PolicyClause)
        if clause is None:
            return CitationCheck()
        hit = await self._get(VERSIONS, clause.policy_version_id, PolicyVersion)
        if hit is None:
            return CitationCheck()
        reference = PolicyReference(policy_id=hit.policy_id, version_id=hit.id, clause_id=clause.id)
        if expected is not None and reference != expected:
            return CitationCheck()

        policy = await self._get(POLICIES, hit.policy_id, Policy)
        if policy is None or not policy.current_version_id or not self._authorized(policy, query):
            return CitationCheck()
        current = hit if hit.id == policy.current_version_id else await self._get(
            VERSIONS, policy.current_version_id, PolicyVersion,
        )
        if current is None or current.policy_id != policy.id:
            return CitationCheck()
        ancestors = await self._ancestors(current)
        if ancestors is None or not self._effective(current, query.as_of):
            return CitationCheck()
        if hit.id != current.id:
            return CitationCheck(status="superseded" if hit.id in ancestors else "unavailable")
        return CitationCheck(
            status="verified", evidence=PolicyEvidence(
                reference=reference, policy=policy, version=current, clause=clause,
            ),
        )

    async def confirm_evidence(self, evidence: list[PolicyEvidence]) -> tuple[PolicyEvidence, ...]:
        """组装答复前，每项政策只采用一次读取的当前版本指针。"""
        latest: dict[str, tuple[Optional[Policy], Optional[PolicyVersion]]] = {}
        for policy_id in dict.fromkeys(item.policy.id for item in evidence):
            policy = await self._get(POLICIES, policy_id, Policy)
            version = (
                await self._get(VERSIONS, policy.current_version_id, PolicyVersion)
                if policy and policy.current_version_id else None
            )
            latest[policy_id] = (policy, version)
        confirmed: list[PolicyEvidence] = []
        for item in evidence:
            if (
                latest[item.policy.id] == (item.policy, item.version)
                and await self._get(CLAUSES, item.clause.id, PolicyClause) == item.clause
            ):
                confirmed.append(item)
        return tuple(confirmed)

    async def _get(self, collection: str, record_id: str, model: type[Record]) -> Optional[Record]:
        row = await self.store.get(collection, record_id)
        if row is None or row.get("_id") != record_id:
            return None
        return self._parse(row, model)

    @staticmethod
    def _parse(row: dict, model: type[Record]) -> Optional[Record]:
        fields = {key: value for key, value in row.items() if key != "_id"}
        fields["id"] = row.get("_id")
        try:
            return model.model_validate(fields)
        except ValidationError:
            return None

    async def _ancestors(self, version: PolicyVersion) -> Optional[set[str]]:
        ancestors: set[str] = set()
        while version.supersedes_version_id:
            previous = await self._get(VERSIONS, version.supersedes_version_id, PolicyVersion)
            if (
                previous is None or previous.policy_id != version.policy_id
                or previous.version != version.version - 1 or previous.review_status != "approved"
            ):
                return None
            ancestors.add(previous.id)
            version = previous
        return ancestors if version.version == 1 else None

    @staticmethod
    def _authorized(policy: Policy, query: PolicyQuery) -> bool:
        return (
            not policy.synthetic
            and policy.level in query.allowed_levels
            and query.scope.region_code in policy.applicable_region_codes
            and policy.business_line == query.scope.business_line
            and policy.department_id == query.scope.department_id
            and query.matter_code in policy.matter_codes
            and allows(query.grants, Action.READ, query.scope, policy.data_classes)
        )

    @staticmethod
    def _effective(version: PolicyVersion, as_of: date) -> bool:
        return (
            version.status == "active" and version.review_status == "approved"
            and version.source_sha256 is not None
            and version.effective_from is not None and version.effective_from <= as_of
            and (version.published_on is None or version.published_on <= as_of)
            and (version.effective_to is None or as_of < version.effective_to)
            and (version.revoked_on is None or as_of < version.revoked_on)
        )
