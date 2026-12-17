"""Check a second turn and a simulated feedback cycle outside the scored dataset."""
import asyncio
import json
from uuid import uuid4

from app.gov12345.harness import GovHarness
from app.gov12345.memory import AuditTrail, GovMemory
from app.gov12345.policy_facts import PolicyFactPlane
from app.gov12345.policy_search import PolicyQA
from app.gov12345.workbench import PRINCIPALS, FeedbackBody, SignalBody, Start, Workbench
from app.storage.redis_store import RedisSessionStore
from app.storage.store import MemoryStore, build_store
from scripts.hotline120_data import ROOT, require, verify
from scripts.hotline120_db import fixture, local_settings, scope


async def smoke():
    db, index, embeddings = fixture(verify(ROOT, ["corpus.jsonl"]))
    sessions = RedisSessionStore(local_settings())
    actor = "smoke-" + uuid4().hex
    assignment = "wuhu-policy"
    try:
        await db.connect()
        await sessions.connect()
        require(db.db.name.startswith("gov12345_eval_hl120_"), "evaluation namespace required")
        facts = PolicyFactPlane(build_store(db))
        memory = GovMemory(facts, sessions, ttl=120)
        harness = GovHarness(PolicyQA(facts, index, embeddings=embeddings))
        # Keep all simulated actors, feedback, audit, rollout and traces ephemeral.
        events = MemoryStore()
        desk = Workbench(harness, memory, AuditTrail(events))
        await events.upsert(PRINCIPALS, {"_id": actor, "assignments": {assignment: scope().model_dump(mode="json")}})
        query = (await desk.assignments(actor))[assignment]
        await memory.save_hint(actor, query, "semantic", "concise")
        await memory.save_hint(actor, query, "procedure", "verify_source")
        first = await desk.start(actor, Start(assignment_id=assignment, text="住房租赁条例第七条规定的内容是什么？"))
        require(first["result"]["verifier_passed"] and first["result"]["citations"], "initial evidence missing")
        session = first["session_id"]
        state = await sessions.get_session(memory._session_key(actor, session))
        require(state and state["references"] == first["result"]["citations"], "Redis reference mismatch")
        full = await memory.build(actor, session, query, 640, assignment_id=assignment, load_followup=True)
        require({"concise", "policy", "verify_source"} <= set(full.hints) and full.references, "memory hints absent")
        followup = Start(assignment_id=assignment, session_id=session, text="刚才的依据是什么？")
        second = await desk.start(actor, followup)
        require(second["result"]["verifier_passed"] and second["result"]["citations"] == first["result"]["citations"],
                "follow-up citations changed")
        evidence = (await desk.evidence(actor, second["id"]))["citations"]
        require(all(r["status"] == "verified" for r in evidence), "citation verification failed")
        require(any(r["reference"]["clause_id"] == "hl120-h01-v1-c007" for r in evidence), "target not returned")
        for kind in ("copy", "followup"):
            await desk.signal(actor, first["id"], SignalBody(revision=1, kind=kind))
        await desk.feedback(actor, first["id"], FeedbackBody(revision=1, source="operator", disposition="edited",
                                                              causes=("retrieval",)))
        candidate = await desk.loop.propose(query, "retrieval")
        gray = await desk.loop.release(query, candidate["revision"], "gray")
        group = (await desk.loop.select(query, actor))[1]
        require((await desk.loop.select(query, actor))[1] == group, "unstable rollout")
        rollback = await desk.loop.release(query, gray["revision"], "rolled_back")
        require((await desk.loop.select(query, actor))[0] is None, "rollout did not revert")
        result = {"scored": False, "feedback_simulated": True, "pi_enabled": False,
                  "facts": db.db.name, "redis_reference_roundtrip": True,
                  "stored_policy_ids": [r["reference"]["clause_id"] for r in evidence],
                  "reverified_followup": True, "stages": first["result"]["stages"],
                  "memory_hints": full.hints, "ephemeral_trace_signals": await desk.loop.signal_counts(query, 0),
                  "artifact": candidate["artifact"], "replay": gray["replay"], "stable_assignment": True,
                  "final_status": rollback["status"]}
        (ROOT / "results" / "smoke.json").write_bytes((json.dumps(result, indent=2) + "\n").encode())
        print(json.dumps(result))
    finally:
        await sessions.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(smoke())
