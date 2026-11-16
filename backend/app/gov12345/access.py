"""热线授权的角色、范围和数据标签。"""

from collections.abc import Iterable
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

ScopeCode = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\s*]+$")]


class Role(str, Enum):
    OPERATOR = "operator"
    TEAM_LEAD = "team_lead"
    DEPARTMENT_HANDLER = "department_handler"
    ADMINISTRATOR = "administrator"
    AUDITOR = "auditor"


class Action(str, Enum):
    READ = "read"
    EDIT_DRAFT = "edit_draft"
    REVIEW_DRAFT = "review_draft"
    HANDLE_TICKET = "handle_ticket"
    CONFIGURE = "configure"
    READ_AUDIT = "read_audit"


class DataClass(str, Enum):
    PUBLIC_POLICY = "public_policy"
    INTERNAL_GUIDANCE = "internal_guidance"
    TICKET_CONTENT = "ticket_content"
    PERSONAL_INFORMATION = "personal_information"
    SENSITIVE_INFORMATION = "sensitive_information"


class AccessScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    region_code: ScopeCode
    business_line: ScopeCode
    department_id: ScopeCode


class AccessGrant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: Role
    scope: AccessScope
    data_classes: frozenset[DataClass] = Field(min_length=1)


_ROLE_ACTIONS = {
    Role.OPERATOR: frozenset({Action.READ, Action.EDIT_DRAFT}),
    Role.TEAM_LEAD: frozenset({Action.READ, Action.EDIT_DRAFT, Action.REVIEW_DRAFT}),
    Role.DEPARTMENT_HANDLER: frozenset({Action.READ, Action.HANDLE_TICKET}),
    Role.ADMINISTRATOR: frozenset({Action.CONFIGURE}),
    Role.AUDITOR: frozenset({Action.READ_AUDIT}),
}


def allows(
    grants: Iterable[AccessGrant],
    action: Action,
    scope: AccessScope,
    data_classes: frozenset[DataClass],
) -> bool:
    """只接受来自可信身份和资源元数据的授权输入。"""
    return bool(data_classes) and any(
        grant.scope == scope
        and data_classes <= grant.data_classes
        and action in _ROLE_ACTIONS[grant.role]
        for grant in grants
    )
