"""热线坐席行为信号只用于监测，独立于人工评价。"""

import asyncio

import pytest

from app.gov12345.loop import FEEDBACK, SIGNALS, TRACES
from app.gov12345.memory import AUDIT
from app.gov12345.workbench import CASES, PRINCIPALS

from .test_gov12345_retrieval import context, corpus
from .test_gov12345_workbench import desk_client

BASE = "/api/v1/gov12345/interactions"
ASSIGNMENT = "repair-assignment"
METRICS = f"/api/v1/gov12345/strategies/{ASSIGNMENT}/metrics"


@pytest.fixture
async def interaction(desk_client):
    _, client = desk_client
    response = await client.post(BASE, json={"assignment_id": ASSIGNMENT, "text": "示例住〔2026〕12号政策"})
    assert response.status_code == 200
    return response.json()["id"]


async def test_signals_are_idempotent_private_audited_and_independent_of_quality(
    desk_client, corpus, context, interaction,
):
    api, client = desk_client
    loop = api.state.container.gov12345.workbench.loop
    url = f"{BASE}/{interaction}/signals"
    payload = {"revision": 1, "kind": "copy"}
    before = await loop.metrics(context, 0)
    copies = await asyncio.gather(*(client.post(url, json=payload) for _ in range(3)))
    assert all(r.status_code == 200 and set(r.json()) == {"id"} for r in copies)
    assert len({r.json()["id"] for r in copies}) == 1
    followup = await client.post(url, json={**payload, "kind": "followup"})
    assert followup.status_code == 200 and followup.json() != copies[0].json()
    rows = await corpus.find(SIGNALS)
    assert len(rows) == 2
    trace = await corpus.get(TRACES, interaction)
    for row in rows:
        assert set(row) == {
            "_id", "target_id", "target_revision", "kind", "scope_key", "version", "group", "occurred_at",
        }
        assert row["target_id"] == interaction and row["target_revision"] == 1
        assert all(row[field] == trace[field] for field in ("scope_key", "version", "group"))
        audit = await corpus.find(AUDIT, {"request_id": row["_id"]})
        assert len(audit) == 1 and audit[0]["operation"] == f"signal_{row['kind']}"
        assert audit[0]["actor_id"] == "actor" and audit[0]["resource_id"] == interaction
    assert (await corpus.get(CASES, interaction))["revision"] == 1
    assert not await corpus.find(FEEDBACK)
    assert await loop.metrics(context, 0) == before
    with pytest.raises(ValueError, match="缺少"):
        await loop.propose(context)

    assert (await client.get(f"{METRICS}/0")).status_code == 403
    principal = await corpus.get(PRINCIPALS, "actor")
    grant = principal["assignments"][ASSIGNMENT]["grants"][0]
    principal["assignments"][ASSIGNMENT]["grants"].append({**grant, "role": "administrator"})
    await corpus.upsert(PRINCIPALS, principal)
    stats = (await client.get(f"{METRICS}/0")).json()
    assert stats.pop("signals") == {
        "baseline": {"copy": 1, "followup": 1},
        "candidate": {"copy": 0, "followup": 0},
        "control": {"copy": 0, "followup": 0},
    }
    assert stats == before
    assert (await client.get(f"{METRICS}/1")).json()["signals"]["baseline"] == {"copy": 0, "followup": 0}
    other = context.model_copy(update={"matter_code": "other"})
    assert (await loop.signal_counts(other, 0))["baseline"] == {"copy": 0, "followup": 0}


async def test_signal_requires_owner_current_grant_revision_and_matching_trace(desk_client, corpus, interaction):
    api, client = desk_client
    url = f"{BASE}/{interaction}/signals"
    body = {"revision": 1, "kind": "followup"}
    for spoof in ({"text": "私密内容"}, {"actor": "boss"}, {"revision": True}, {"kind": "accepted"}):
        response = await client.post(url, json={**body, **spoof})
        assert response.status_code == 422 and "私密内容" not in response.text
    principal = await corpus.get(PRINCIPALS, "actor")
    await corpus.upsert(PRINCIPALS, {**principal, "_id": "other"})
    api.state.actor = "other"
    assert (await client.post(url, json=body)).status_code == 404
    api.state.actor = "actor"
    assignment = principal["assignments"][ASSIGNMENT]
    assignment["grants"][0]["role"] = "department_handler"
    await corpus.upsert(PRINCIPALS, principal)
    assert (await client.post(url, json=body)).status_code == 403
    assignment["grants"][0]["role"] = "operator"
    assignment["matter_code"] = "other"
    await corpus.upsert(PRINCIPALS, principal)
    assert (await client.post(url, json=body)).status_code == 404
    assignment["matter_code"] = "repair"
    await corpus.upsert(PRINCIPALS, principal)
    assert (await client.post(url, json={**body, "revision": 2})).status_code == 409
    trace = await corpus.get(TRACES, interaction)
    await corpus.upsert(TRACES, {**trace, "scope_key": "another-scope"})
    assert (await client.post(url, json=body)).status_code == 409
    await corpus.delete(TRACES, interaction)
    assert (await client.post(url, json=body)).status_code == 409
    assert not await corpus.find(SIGNALS)


@pytest.mark.parametrize("disposition", ["accepted", "rejected", "edited"])
async def test_operator_feedback_still_works_after_copy(desk_client, corpus, interaction, disposition):
    _, client = desk_client
    url = f"{BASE}/{interaction}"
    assert (await client.post(f"{url}/signals", json={"revision": 1, "kind": "copy"})).status_code == 200
    body = {"revision": 1, "source": "operator", "disposition": disposition}
    response = await client.post(f"{url}/feedback", json=body)
    assert response.status_code == 200
    assert (await corpus.get(FEEDBACK, response.json()["id"]))["disposition"] == disposition
    assert (await client.post(f"{url}/feedback", json=body)).status_code == 409
