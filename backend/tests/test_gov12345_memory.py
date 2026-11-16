from datetime import datetime, timedelta, timezone

from app.gov12345.access import AccessGrant, DataClass, Role
from app.gov12345.memory import AUDIT, MEMORY, AuditTrail, GovMemory
from app.gov12345.policy_facts import PolicyFactPlane, PolicyReference
from app.gov12345.privacy import redact
from app.storage.redis_store import MemorySessionStore

from .test_gov12345_retrieval import context, corpus


def test_contact_and_location_redaction():
    text = "联系人：某甲；电话：１３８００００００００；身份证号：00000020000101000X；地址：测试市示例路12号。"
    safe = redact(text)
    assert all(value not in safe for value in ("某甲", "13800000000", "00000020000101000X", "示例路12号"))
    assert "【已脱敏】" in safe


def test_unpunctuated_contact_and_chinese_building_details_are_redacted():
    safe = redact("联系人 合成甲，发生地点：虚构花园三栋。")
    assert "合成甲" not in safe and "虚构花园三栋" not in safe


async def test_memory_only_passes_typed_authorized_hints(corpus, context):
    redis = MemorySessionStore()
    memory = GovMemory(PolicyFactPlane(corpus), redis)
    await memory.remember("actor", "session", context, "policy")
    await memory.save_hint("actor", context, "semantic", "concise")
    await memory.save_hint("actor", context, "procedure", "verify_source")
    await corpus.upsert(MEMORY, {
        "_id": "legacy", "owner": "actor", **context.scope.model_dump(), "kind": "semantic",
        "value": "姓名某甲 手机13800000000", "authority": "model", "data_classes": ["public_policy"],
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    })
    visible = await memory.build("actor", "session", context, token_budget=32)
    assert visible.hints[0] == "concise" and "verify_source" in visible.hints
    assert "13800000000" not in str(visible)
    assert not (await memory.build("another", "session", context)).hints
    assert not (await memory.build("actor", "session", context.model_copy(update={"grants": ()}))).hints
    assert (await memory.build("actor", "session", context, token_budget=0)).hints == ()


async def test_audit_append_and_reader_role(corpus, context):
    audit = AuditTrail(corpus)
    event = await audit.record("actor", context.scope, "query", "interaction", "case-a", "req-a")
    row = await corpus.get(AUDIT, event)
    assert not await corpus.insert_once(AUDIT, {**row, "operation": "forged"})
    assert not await audit.list_verified(context.scope, context.grants)
    grant = AccessGrant(role=Role.AUDITOR, scope=context.scope, data_classes={DataClass.TICKET_CONTENT})
    assert [item.operation for item in await audit.list_verified(context.scope, (grant,))] == ["query"]


async def test_working_references_expire_even_when_store_does_not_enforce_ttl(corpus, context):
    sessions = MemorySessionStore()
    memory = GovMemory(PolicyFactPlane(corpus), sessions, ttl=60)
    reference = PolicyReference(policy_id="target", version_id="target-v1", clause_id="target-clause")
    await memory.remember("actor", "session", context, "policy", (reference,), assignment_id="repair")
    first = await memory.build("actor", "session", context, assignment_id="repair", load_followup=True)
    assert first.followup_refs == (reference,)
    changed = context.model_copy(update={"allowed_levels": frozenset({"city", "county", "province"})})
    assert changed.allowed_levels != context.allowed_levels
    changed_state = await memory.build("actor", "session", changed, assignment_id="repair", load_followup=True)
    assert changed_state.followup_refs == ()
    state = next(iter(sessions._sessions.values()))
    assert len(state["references"]) == 1
    assert "合成" not in str(state) and "session" not in str(state)
    state["expires_at"] = datetime.now(timezone.utc).timestamp() - 1
    expired = await memory.build("actor", "session", context, assignment_id="repair", load_followup=True)
    assert expired.followup_refs == ()
