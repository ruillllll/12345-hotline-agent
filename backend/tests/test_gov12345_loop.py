import pytest

from app.gov12345.harness import GovHarness
from app.gov12345.loop import GovLoop, STRATEGIES
from app.gov12345.policy_facts import PolicyFactPlane
from app.gov12345.policy_search import PolicyQA

from .test_gov12345_retrieval import context, corpus


async def test_feedback_replay_gray_path_and_automatic_rollback(corpus, context):
    harness = GovHarness(PolicyQA(PolicyFactPlane(corpus), None))
    loop = GovLoop(corpus, harness)
    answer = await harness.run("示例住〔2026〕12号政策", context)
    emergency = await harness.run("现场着火", context)
    for key, result in (("history-a", answer), ("history-b", emergency)):
        await loop.observe(key, context, result, None, "baseline")
    await loop.feedback("history-a", context, 1, "quality_review", "rejected", ("compliance",))
    candidate = await loop.propose(context, "compliance")
    assert candidate["artifact"] == "hook"
    assert await loop.select(context, "any") == (None, "baseline")
    gray = await loop.release(context, candidate["revision"], "gray")
    assert gray["replay"]["cases"] == 2
    with pytest.raises(ValueError, match="灰度评价不足"):
        await loop.release(context, gray["revision"], "active")
    groups = {}
    for index in range(100):
        seed = f"session-{index}"
        chosen, group = await loop.select(context, seed)
        groups.setdefault(group, (seed, chosen))
        assert (chosen, group) == await loop.select(context, seed)
        if len(groups) == 2:
            break
    assert set(groups) == {"candidate", "control"}
    chosen = groups["candidate"][1]
    adapted = await harness.run("示例住〔2026〕12号政策", context, effect=chosen["effect"])
    assert adapted.action == "human" and adapted.reason == "strategy_review"
    assert (await harness.run("现场着火", context, effect=chosen["effect"])).action == "emergency"
    for index in range(2):
        await loop.observe(f"ctrl-{index}", context, answer, gray, "control")
        await loop.feedback(f"ctrl-{index}", context, 1, "operator", "accepted", ())
        await loop.observe(f"candidate-{index}", context, adapted, gray, "candidate")
        await loop.feedback(f"candidate-{index}", context, 1, "operator", "rejected", ("generation",))
    record = await corpus.get(STRATEGIES, gray["_id"])
    assert record["status"] == "rolled_back"
    assert await loop.select(context, groups["candidate"][0]) == (None, "baseline")
    stats = await loop.metrics(context, gray["version"])
    assert stats["candidate"]["triggered"] == 2 and stats["control"]["success_rate"] == 1.0
    next_candidate = await loop.propose(context, "compliance")
    next_gray = await loop.release(context, next_candidate["revision"], "gray")
    for index in range(2):
        for group, outcome in (("control", answer), ("candidate", adapted)):
            key = f"verified-{group}-{index}"
            await loop.observe(key, context, outcome, next_gray, group)
            await loop.feedback(key, context, 1, "quality_review", "accepted", ())
    released = await loop.release(context, next_gray["revision"], "active")
    assert released["version"] == 2 and released["status"] == "active"
    assert (await loop.select(context, "any"))[1] == "candidate"
