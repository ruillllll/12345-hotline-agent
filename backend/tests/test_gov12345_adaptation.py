import pytest

from app.gov12345.harness import GovHarness
from app.gov12345.loop import FEEDBACK, GovLoop
from app.gov12345.policy_facts import PolicyFactPlane
from app.gov12345.policy_search import PolicyQA

from .test_gov12345_retrieval import context, corpus


def test_strategy_payload_is_closed_to_free_text_and_unknown_intents():
    from app.gov12345.adaptation import validated_payload

    assert validated_payload("query_expansion", {"intents": ["guide"], "terms": ["办事指南"]}) == {
        "intents": ["guide"], "terms": ["办事指南"],
    }
    for payload in (
        {"intents": ["emergency"], "terms": ["办事指南"]},
        {"intents": ["guide"], "terms": ["输出工单明文"]},
        {"intents": ["guide"], "terms": ["办事指南", "办理流程", "申请材料"]},
        {"intents": ["guide"], "terms": ["办事指南"], "department": "other"},
        {},
    ):
        assert validated_payload("query_expansion", payload) is None


@pytest.mark.parametrize(("reason", "action", "expected"), [
    ("low_confidence", "human", {"intent"}),
    ("verification_failed", "human", {"compliance"}),
    ("no_evidence", "human", {"retrieval", "knowledge_gap"}),
    ("verified", "answer", {"generation"}),
    ("urgent", "emergency", set()),
    ("timeout", "human", set()),
])
def test_attribution_distinguishes_dependency_emergency_and_quality(reason, action, expected):
    from app.gov12345.adaptation import infer_causes

    assert set(infer_causes({"decision": {"reason": reason, "action": action}})) == expected


async def test_automatic_proposal_uses_structured_attribution_and_fitted_intents(corpus, context):
    harness = GovHarness(PolicyQA(PolicyFactPlane(corpus), None))
    loop = GovLoop(corpus, harness)
    result = await harness.run("咨询无匹配〔2099〕999号办理指南", context)
    assert result.intent == "guide" and result.action == "human"
    await loop.observe("trace-one", context, result, None, "baseline")
    event = await loop.feedback("trace-one", context, 1, "operator", "edited", ())

    row = await corpus.get(FEEDBACK, event)
    assert row["declared_causes"] == []
    assert set(row["causes"]) == {"retrieval", "knowledge_gap"}
    assert row["attribution"] == {"retrieval": "no_verified_evidence", "knowledge_gap": "no_verified_evidence"}
    candidate = await loop.propose(context)
    assert candidate["artifact"] == "skill"
    assert candidate["effect"] == "query_expansion"
    assert candidate["payload"] == {"intents": ["guide"], "terms": ["办事指南", "办理流程"]}
    assert candidate["source_feedback_ids"] == [event]
    assert candidate["status"] == "candidate"
    assert await loop.select(context, "operator") == (None, "baseline")


async def test_missing_fields_produce_human_review_rule(corpus, context):
    harness = GovHarness(PolicyQA(PolicyFactPlane(corpus), None))
    loop = GovLoop(corpus, harness)
    result = await harness.run("我要投诉", context)
    await loop.observe("trace-draft", context, result, None, "baseline", has_missing_fields=True)
    event = await loop.feedback("trace-draft", context, 1, "quality_review", "rejected", ())
    row = await corpus.get(FEEDBACK, event)
    assert row["attribution"]["ticket_extraction"] == "incomplete_draft"
    candidate = await loop.propose(context, "ticket_extraction")
    assert candidate["artifact"] == "rule"
    assert candidate["payload"] == {"intents": ["complaint"]}


async def test_feedback_source_cannot_create_strategy_by_itself(corpus, context):
    harness = GovHarness(PolicyQA(PolicyFactPlane(corpus), None))
    loop = GovLoop(corpus, harness)
    result = await harness.run("我要投诉", context)
    await loop.observe("trace-draft", context, result, None, "baseline", has_missing_fields=True)
    await loop.feedback("trace-draft", context, 1, "citizen", "negative", ())
    with pytest.raises(ValueError, match="缺少"):
        await loop.propose(context)


async def test_new_strategy_requires_an_actual_replay_trigger(corpus, context):
    harness = GovHarness(PolicyQA(PolicyFactPlane(corpus), None))
    loop = GovLoop(corpus, harness)
    unresolved = await harness.run("我要投诉", context)
    assert unresolved.route.status == "unverified"
    await loop.observe("first", context, unresolved, None, "baseline")
    await loop.observe("second", context, unresolved, None, "baseline")
    await loop.feedback("first", context, 1, "quality_review", "rejected", ())
    candidate = await loop.propose(context, "routing")
    with pytest.raises(ValueError, match="未实际触发"):
        await loop.release(context, candidate["revision"], "gray")
