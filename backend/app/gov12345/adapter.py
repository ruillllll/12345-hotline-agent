"""政务模式的容器入口，仅依赖政务领域契约。"""

from typing import Optional

from app.integrations.pi_runtime import PiAgentRuntimeClient

from .access import allows
from .models import (
    AgentFeedback,
    AuditLog,
    ComplianceCheck,
    Department,
    Jurisdiction,
    Policy,
    PolicyClause,
    PolicyVersion,
    RoutingRule,
    ServiceGuide,
    SkillCandidate,
    Ticket,
    TicketDraft,
)

from .policy_search import PolicyQA
from .policy_ingest import PolicyIngest
from .harness import GovHarness
from .memory import AuditTrail, GovMemory
from .workbench import Workbench


class Gov12345Adapter:
    model_types = (
        Policy, PolicyVersion, PolicyClause, ServiceGuide, Jurisdiction, Department,
        RoutingRule, Ticket, TicketDraft, AgentFeedback, SkillCandidate, ComplianceCheck, AuditLog,
    )

    allows = staticmethod(allows)

    def __init__(
        self, policy_qa: Optional[PolicyQA] = None, *, sessions=None, memory_ttl: int = 1800,
        pi_runtime: Optional[PiAgentRuntimeClient] = None,
        policy_ingest: Optional[PolicyIngest] = None,
        harness_timeout: float = 8.0, pi_step_timeout: float = 1.5, strict_model: bool = False,
    ) -> None:
        self.policy_qa = policy_qa
        self.policy_ingest = policy_ingest
        self.harness = (GovHarness(policy_qa, timeout=harness_timeout, pi_runtime=pi_runtime,
                                   pi_step_timeout=pi_step_timeout, strict_model=strict_model) if policy_qa is not None else None)
        self.memory = GovMemory(policy_qa.facts, sessions, memory_ttl) if policy_qa is not None and sessions is not None else None
        self.audit = AuditTrail(policy_qa.facts.store) if policy_qa is not None else None
        self.workbench = (
            Workbench(self.harness, self.memory, self.audit) if self.harness and self.memory and self.audit else None
        )
