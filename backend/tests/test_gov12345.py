from __future__ import annotations

from datetime import date

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError

from app.config import Settings
from app.main import app


@pytest.mark.parametrize("value, enabled", [(None, False), ("false", False), ("true", True)])
async def test_mode_preserves_general_api_and_controls_adapter(monkeypatch, value, enabled):
    if value is None:
        monkeypatch.delenv("GOV12345_MODE", raising=False)
    else:
        monkeypatch.setenv("GOV12345_MODE", value)
    settings = Settings(_env_file=None, seed_demo_users=True)
    assert settings.gov12345_mode is enabled
    monkeypatch.setattr("app.main.get_settings", lambda: settings)

    async with app.router.lifespan_context(app), AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test",
    ) as client:
        container = app.state.container
        if enabled:
            adapter = container.gov12345
            assert {model.__name__ for model in adapter.model_types} == {
                "Policy", "PolicyVersion", "PolicyClause", "ServiceGuide", "Jurisdiction",
                "Department", "RoutingRule", "Ticket", "TicketDraft", "AgentFeedback",
                "SkillCandidate", "ComplianceCheck", "AuditLog",
            }
            assert all(model.model_json_schema() for model in adapter.model_types)
        else:
            assert container.gov12345 is None

        login = await client.post("/api/v1/auth/login", json={"username": "student", "password": "student123"})
        assert login.status_code == 200
        headers = {"Authorization": "Bearer " + login.json()["data"]["token"]}
        assert (await client.get("/api/v1/auth/me", headers=headers)).json()["data"]["role"] == "student"
        assert (await client.get("/api/v1/admin/dashboard", headers=headers)).status_code == 403
        answer = await client.post("/api/v1/chat", headers=headers, json={"query": "政务办事咨询"})
        assert answer.status_code == 200
        assert "citations" in answer.json()["data"]
        assert (await client.get("/api/v1/gov12345")).status_code == 404


def test_access_requires_matching_role_action_scope_and_classifications():
    from app.gov12345.access import AccessGrant, AccessScope, Action, DataClass, Role
    from app.gov12345.adapter import Gov12345Adapter

    scope = AccessScope(region_code="region-a", business_line="line-a", department_id="unit-a")
    ticket = frozenset({DataClass.TICKET_CONTENT})
    personal_ticket = ticket | {DataClass.PERSONAL_INFORMATION}
    grant = AccessGrant(role=Role.OPERATOR, scope=scope, data_classes=ticket)
    adapter = Gov12345Adapter()

    assert adapter.allows([grant], Action.EDIT_DRAFT, scope, ticket)
    assert not adapter.allows([], Action.READ, scope, ticket)
    assert not adapter.allows([grant], Action.REVIEW_DRAFT, scope, ticket)
    assert not adapter.allows([grant], Action.READ, scope, frozenset())
    assert not adapter.allows([grant], Action.READ, scope, personal_ticket)
    for field in ("region_code", "business_line", "department_id"):
        other_scope = AccessScope(**{**scope.model_dump(), field: "out-of-scope"})
        assert not adapter.allows([grant], Action.READ, other_scope, ticket)

    personal_grant = AccessGrant(
        role=Role.OPERATOR, scope=scope, data_classes={DataClass.PERSONAL_INFORMATION},
    )
    assert not adapter.allows([grant, personal_grant], Action.READ, scope, personal_ticket)
    assert adapter.allows(
        [AccessGrant(role=Role.OPERATOR, scope=scope, data_classes=personal_ticket)],
        Action.READ, scope, personal_ticket,
    )


@pytest.mark.parametrize(
    "role, permitted, forbidden",
    [
        ("operator", "edit_draft", "review_draft"),
        ("team_lead", "review_draft", "configure"),
        ("department_handler", "handle_ticket", "review_draft"),
        ("administrator", "configure", "read_audit"),
        ("auditor", "read_audit", "edit_draft"),
    ],
)
def test_role_permissions(role, permitted, forbidden):
    from app.gov12345.access import AccessGrant, AccessScope, Action, DataClass
    from app.gov12345.adapter import Gov12345Adapter

    scope = AccessScope(region_code="region-a", business_line="line-a", department_id="unit-a")
    classes = frozenset({DataClass.TICKET_CONTENT})
    grant = AccessGrant(role=role, scope=scope, data_classes=classes)
    adapter = Gov12345Adapter()
    assert adapter.allows([grant], Action(permitted), scope, classes)
    assert not adapter.allows([grant], Action(forbidden), scope, classes)


def test_policy_version_keeps_review_status_separate_from_effective_dates():
    from app.gov12345.models import PolicyVersion

    fields = {
        "id": "synthetic-version",
        "policy_id": "synthetic-policy",
        "version": 1,
        "source_url": "https://example.invalid/synthetic",
        "effective_from": date(2026, 1, 1),
    }
    version = PolicyVersion(**fields)
    assert version.review_status == "draft"
    with pytest.raises(ValidationError, match="effective_to"):
        PolicyVersion(**fields, effective_to=date(2025, 12, 31))
