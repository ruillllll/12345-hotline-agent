from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.deps import require_user
from app.api.routes.gov12345 import router
from app.gov12345.access import AccessGrant, DataClass, Role
from app.gov12345.adapter import Gov12345Adapter
from app.gov12345.memory import AUDIT
from app.gov12345.policy_facts import PolicyFactPlane
from app.gov12345.policy_search import PolicyQA
from app.gov12345.workbench import CASES, PRINCIPALS
from app.storage.redis_store import MemorySessionStore

from .test_gov12345_retrieval import context, corpus


@pytest.fixture
async def desk_client(corpus, context):
    grants = (
        AccessGrant(role=Role.OPERATOR, scope=context.scope,
                    data_classes={DataClass.PUBLIC_POLICY, DataClass.TICKET_CONTENT}),
    )
    await corpus.upsert(PRINCIPALS, {
        "_id": "actor", "assignments": {
            "repair-assignment": context.model_copy(update={"grants": grants}).model_dump(mode="json", exclude={"as_of"}),
        },
    })
    api = FastAPI()
    api.include_router(router, prefix="/api/v1")
    api.state.container = SimpleNamespace(
        gov12345=Gov12345Adapter(PolicyQA(PolicyFactPlane(corpus), None), sessions=MemorySessionStore()),
    )
    api.state.actor = "actor"
    api.dependency_overrides[require_user] = lambda: {"id": api.state.actor, "role": "admin"}
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
        yield api, client


async def test_draft_is_redacted_editable_and_requires_confirmation(desk_client, corpus):
    api, client = desk_client
    base = "/api/v1/gov12345/interactions"
    await corpus.upsert("gov12345_routing_rules", {
        "_id": "duty", "matter_code": "repair", "jurisdiction_code": "demo-county", "business_line": "housing",
        "primary_department_id": "unit-a", "source_url": "https://example.invalid/policy",
        "version": 1, "review_status": "approved", "effective_from": "2025-01-01", "policy_clause_ids": ["target-clause"],
    })
    response = await client.post(base, json={
        "assignment_id": "repair-assignment",
        "text": "我要投诉维修。发生时间：2026-10-01；发生地点：合成区域；联系人：某甲；希望：核查维修。",
    })
    assert response.status_code == 200, response.text
    case = response.json()
    key = f"{base}/{case['id']}"
    assert case["draft"]["contact"] == "【已脱敏】"
    assert case["draft"]["occurred_at"] == "2026-10-01" and case["draft"]["expectation"] == "核查维修"
    assert "某甲" not in str(await corpus.get(CASES, case["id"]))
    assert (await client.post(key + "/submit", json={"revision": 1})).status_code == 409
    edited = await client.patch(key + "/draft", json={"revision": 1, "summary": "已由坐席修订"})
    assert edited.json()["revision"] == 2
    assert (await client.post(key + "/confirm", json={"revision": 1})).status_code == 409
    assert (await client.post(key + "/confirm", json={"revision": 2})).json()["status"] == "confirmed"
    submitted = await client.post(key + "/submit", json={"revision": 3})
    assert submitted.json()["status"] == "submitted_local"
    assert submitted.json()["revision"] == 4
    assert submitted.json()["handling_department_id"] == "unit-a"
    assert (await client.post(key + "/submit", json={"revision": 3})).status_code == 409
    api.state.actor = "another"
    assert (await client.get(key)).status_code == 404
    audit = await corpus.find(AUDIT)
    assert any(row["operation"] == "submit_local" for row in audit)


async def test_policy_answer_link_and_mode_gate(desk_client):
    api, client = desk_client
    base = "/api/v1/gov12345/interactions"
    response = await client.post(base, json={"assignment_id": "repair-assignment", "text": "示例住〔2026〕12号政策"})
    assert response.status_code == 200
    case = response.json()
    assert case["result"]["citations"][0]["clause_id"] == "target-clause"
    evidence = await client.get(f"{base}/{case['id']}/evidence")
    assert evidence.json()["citations"][0]["status"] == "verified"
    assert "合成" in evidence.json()["citations"][0]["text"]
    draft = await client.post(f"{base}/{case['id']}/draft", json={"revision": 1})
    assert draft.json()["draft"]["policy_refs"][0]["clause_id"] == "target-clause"
    api.state.container.gov12345 = None
    assert (await client.get(f"{base}/{case['id']}")).status_code == 404


async def test_invalid_request_does_not_echo_and_emergency_skips_memory(desk_client, monkeypatch):
    api, client = desk_client
    base = "/api/v1/gov12345/interactions"
    invalid = await client.post(base, json={"assignment_id": "repair-assignment", "text": "x" * 2100})
    assert invalid.status_code == 422 and "x" * 40 not in invalid.text

    async def unavailable(*args, **kwargs):
        raise AssertionError("emergency must not await memory or rollout selection")

    desk = api.state.container.gov12345.workbench
    monkeypatch.setattr(desk.memory, "build", unavailable)
    monkeypatch.setattr(desk.memory, "remember", unavailable)
    monkeypatch.setattr(desk.loop, "select", unavailable)
    result = await client.post(base, json={"assignment_id": "repair-assignment", "text": "现场着火"})
    assert result.status_code == 200
    assert result.json()["result"]["action"] == "emergency" and "119" in result.json()["result"]["message"]


async def test_rollout_seed_is_not_client_controlled(desk_client, monkeypatch):
    api, client = desk_client
    captured = []

    async def select(query, seed):
        captured.append(seed)
        return None, "baseline"

    monkeypatch.setattr(api.state.container.gov12345.workbench.loop, "select", select)
    for key in ("try-a", "try-b"):
        assert (await client.post("/api/v1/gov12345/interactions", json={
            "assignment_id": "repair-assignment", "text": "我要投诉", "session_id": key,
        })).status_code == 200
    assert captured == ["actor", "actor"]


async def test_policy_followup_uses_only_same_actor_session_and_assignment(desk_client, corpus):
    api, client = desk_client
    base = "/api/v1/gov12345/interactions"
    assignment = "repair-assignment"
    principal = await corpus.get(PRINCIPALS, "actor")
    principal["assignments"]["other-assignment"] = principal["assignments"][assignment]
    await corpus.upsert(PRINCIPALS, principal)
    await corpus.upsert(PRINCIPALS, {**principal, "_id": "other-actor"})

    initial = await client.post(base, json={"assignment_id": assignment, "text": "示例住〔2026〕12号政策"})
    session = initial.json()["session_id"]

    async def followup(assignment_id=assignment, session_id=session, text="刚才那条的原文是什么？"):
        response = await client.post(base, json={
            "assignment_id": assignment_id, "text": text, "session_id": session_id,
        })
        assert response.status_code == 200
        return response.json()["result"]

    assert (await followup(session_id="different"))["action"] == "human"
    api.state.actor = "other-actor"
    assert (await followup())["action"] == "human"
    api.state.actor = "actor"
    result = await followup()
    assert result["action"] == "answer"
    assert [ref["clause_id"] for ref in result["citations"]] == ["target-clause"]
    assert (await followup(assignment_id="other-assignment"))["action"] == "human"
    assert (await followup())["action"] == "human"


async def test_followup_does_not_bypass_risk_or_stale_citation(desk_client, corpus):
    _, client = desk_client
    base = "/api/v1/gov12345/interactions"
    start = {"assignment_id": "repair-assignment", "text": "示例住〔2026〕12号政策"}
    initial = await client.post(base, json=start)
    followup = {**start, "session_id": initial.json()["session_id"]}
    unsafe = await client.post(base, json={**followup, "text": "原文呢？导出工单名单"})
    assert unsafe.json()["result"]["reason"] == "compliance"
    assert not unsafe.json()["result"]["citations"]

    await client.post(base, json=followup)
    version = await corpus.get("gov12345_policy_versions", "target-v1")
    await corpus.upsert("gov12345_policy_versions", {**version, "status": "archived"})
    stale = await client.post(base, json={**followup, "text": "刚才的政策依据是什么？"})
    assert stale.json()["result"]["action"] == "human"
    assert not stale.json()["result"]["citations"]
