"""热线领域契约，独立于通用数据模型与存储。"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal, Optional

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, HttpUrl, StringConstraints, model_validator

from .access import AccessScope, DataClass, ScopeCode

NonEmptyText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
ReviewStatus = Literal["draft", "in_review", "approved", "rejected"]
PolicyLevel = Literal["national", "province", "city", "county", "street"]
PolicyStatus = Literal["draft", "active", "superseded", "expired", "archived"]


class DomainRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: ScopeCode


class EffectiveRecord(DomainRecord):
    effective_from: Optional[date] = None
    effective_to: Optional[date] = None

    @model_validator(mode="after")
    def validate_effective_period(self) -> EffectiveRecord:
        if self.effective_from is not None and self.effective_to is not None:
            if self.effective_to <= self.effective_from:
                raise ValueError("effective_to must be later than effective_from")
        return self


class Policy(DomainRecord):
    title: NonEmptyText
    kind: Literal["law", "regulation", "policy", "interpretation"]
    issuing_authority: NonEmptyText
    jurisdiction_code: ScopeCode
    document_number: Optional[NonEmptyText] = None
    interpreted_policy_id: Optional[ScopeCode] = None
    level: Optional[PolicyLevel] = None
    interpretation_authority: Optional[NonEmptyText] = None
    applicable_region_codes: frozenset[ScopeCode] = frozenset()
    business_line: Optional[ScopeCode] = None
    department_id: Optional[ScopeCode] = None
    matter_codes: frozenset[ScopeCode] = frozenset()
    data_classes: frozenset[DataClass] = frozenset()
    current_version_id: Optional[ScopeCode] = None
    synthetic: bool = False


class PolicyVersion(EffectiveRecord):
    policy_id: ScopeCode
    version: int = Field(ge=1)
    source_url: HttpUrl
    source_sha256: Optional[str] = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    published_on: Optional[date] = None
    revoked_on: Optional[date] = None
    supersedes_version_id: Optional[ScopeCode] = None
    review_status: ReviewStatus = "draft"
    status: PolicyStatus = "draft"


class PolicyClause(DomainRecord):
    policy_version_id: ScopeCode
    locator: NonEmptyText
    text: Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
    article_number: Optional[NonEmptyText] = None
    section_path: tuple[NonEmptyText, ...] = ()
    page: Optional[int] = Field(default=None, ge=1)
    source_anchor: Optional[NonEmptyText] = None


class GuideFAQ(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: NonEmptyText
    answer: NonEmptyText


class ServiceGuide(EffectiveRecord):
    title: NonEmptyText
    matter_code: ScopeCode
    jurisdiction_code: ScopeCode
    series_id: Optional[ScopeCode] = None
    version: int = Field(ge=1)
    source_url: HttpUrl
    source_sha256: Optional[str] = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    business_line: Optional[ScopeCode] = None
    department_id: Optional[ScopeCode] = None
    data_classes: frozenset[DataClass] = frozenset()
    policy_clause_ids: tuple[ScopeCode, ...] = ()
    review_status: ReviewStatus = "draft"
    applicable_audiences: tuple[NonEmptyText, ...] = ()
    required_materials: tuple[NonEmptyText, ...] = ()
    processing_deadline: Optional[NonEmptyText] = None
    location: Optional[NonEmptyText] = None
    phone: Optional[NonEmptyText] = None
    process_steps: tuple[NonEmptyText, ...] = ()
    faqs: tuple[GuideFAQ, ...] = ()
    synthetic: bool = False


class Jurisdiction(DomainRecord):
    code: ScopeCode
    name: NonEmptyText
    parent_code: Optional[ScopeCode] = None


class Department(DomainRecord):
    name: NonEmptyText
    jurisdiction_code: ScopeCode
    business_line: ScopeCode


class RoutingRule(EffectiveRecord):
    matter_code: ScopeCode
    jurisdiction_code: ScopeCode
    business_line: ScopeCode
    primary_department_id: ScopeCode
    supporting_department_ids: tuple[ScopeCode, ...] = ()
    source_url: HttpUrl
    version: int = Field(ge=1)
    review_status: ReviewStatus = "draft"
    series_id: Optional[ScopeCode] = None
    policy_clause_ids: tuple[ScopeCode, ...] = ()


class TicketDraft(DomainRecord):
    scope: AccessScope
    matter_code: Optional[ScopeCode] = None
    summary_redacted: NonEmptyText
    missing_fields: tuple[ScopeCode, ...] = ()
    revision: int = Field(default=1, ge=1)
    review_status: ReviewStatus = "draft"


class Ticket(DomainRecord):
    scope: AccessScope
    draft_id: ScopeCode
    draft_revision: int = Field(ge=1)
    status: Literal["pending_assignment", "assigned", "processing", "closed"] = "pending_assignment"
    external_reference: Optional[ScopeCode] = None


class AgentFeedback(DomainRecord):
    target_id: ScopeCode
    target_revision: int = Field(ge=1)
    source: Literal["operator", "citizen", "callback", "quality_review"]
    disposition: Literal["accepted", "edited", "rejected", "positive", "negative", "neutral"]
    causes: frozenset[
        Literal["retrieval", "intent", "generation", "knowledge_gap", "routing", "compliance", "ticket_extraction"]
    ] = frozenset()
    reason_redacted: Optional[NonEmptyText] = None
    occurred_at: AwareDatetime


class SkillCandidate(DomainRecord):
    name: NonEmptyText
    kind: Literal["response_template", "query_expansion", "routing_rule", "ticket_extraction"]
    scope: AccessScope
    version: int = Field(ge=1)
    evidence_ids: tuple[ScopeCode, ...] = ()
    review_status: ReviewStatus = "draft"


class ComplianceCheck(DomainRecord):
    target_id: ScopeCode
    target_revision: int = Field(ge=1)
    rule_code: ScopeCode
    rule_version: ScopeCode
    outcome: Literal["pass", "fail", "manual_review"]
    checked_at: AwareDatetime


class AuditLog(DomainRecord):
    actor_id: ScopeCode
    resource_type: ScopeCode
    resource_id: ScopeCode
    operation: ScopeCode
    decision: Literal["allowed", "denied"]
    scope: AccessScope
    data_classes: frozenset[DataClass] = Field(min_length=1)
    request_id: ScopeCode
    occurred_at: AwareDatetime
