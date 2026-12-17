"""Checks for the 120-question snapshot, not part of the production retrieval pipeline."""
import json
from collections import Counter

import pytest

from app.gov12345.memory import GovMemory, MemoryContextBuilder
from app.gov12345.policy_facts import PolicyFactPlane, PolicyReference
from app.gov12345.policy_ingest import PolicyManifest
from app.storage.redis_store import MemorySessionStore
from scripts.hotline120_data import ROOT, build, examples, manifest, read_rows, verify
from scripts.hotline120_score import score, summary

from .test_gov12345_retrieval import context, corpus


def test_frozen_against_source_and_blind_inputs(tmp_path):
    import shutil
    shutil.copytree(ROOT / "source", tmp_path / "source")
    frozen = verify(ROOT)
    assert build(tmp_path) == frozen
    docs = [PolicyManifest.model_validate(row) for row in read_rows(ROOT / "corpus.jsonl")]
    assert len(docs) == 30 and sum(len(d.clauses) for d in docs) == frozen["clauses"]
    assert all(d.version.status == "draft" and not d.policy.current_version_id for d in docs)
    questions = read_rows(ROOT / "questions.jsonl")
    labels = read_rows(ROOT / "gold.jsonl")
    assert len(questions) == len(labels) == 120
    assert all(set(q) == {"id", "question"} for q in questions)
    assert [q["id"] for q in questions] == [g["id"] for g in labels]
    assert Counter(len(g["gold_clause_ids"]) for g in labels) == {0: 18, 1: 90, 2: 12}
    assert all(q["question"] not in d.source_text for d in docs for q in questions)
    (tmp_path / "questions.jsonl").write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="frozen"):
        verify(tmp_path)


def test_invalid_gold_is_rejected():
    doc = json.loads((ROOT / "source/H01.json").read_text(encoding="utf-8-sig"))
    doc["questions"][0]["keys"] = ["不存在的短语"]
    with pytest.raises(ValueError, match="keys"):
        list(examples(doc, manifest(doc)))


def test_metrics_separate_eligibility_relevance_and_refusals():
    lookup = {key: {"version": "v1", "policy": "p", "text": key, "url": "https://gov.cn"}
              for key in ["甲条", "乙条", "丙条"]}
    pred = {"top5": ["丙条", "甲条"], "citations": [
        {"policy_id": "p", "version_id": "v1", "clause_id": key} for key in ("丙条", "甲条")],
        "message": "甲条 丙条 https://gov.cn", "action": "answer", "verifier_passed": True,
        "reason": "verified", "needs_human": False, "retrieval_only": False}
    label = {"id": "q", "type": "multi", "topic": "test", "keys": ["甲条", "乙条"], "gold_clause_ids": ["甲条", "乙条"]}
    row = score(pred, label, lookup)
    assert row["recall5"] == row["mrr5"] == 0.5 and row["hit5"] == 1 and not row["passed"]
    assert row["source_matches"] == 2 and row["citation_hits"] == 1
    single = score(pred, {**label, "gold_clause_ids": ["甲条"], "keys": ["甲条"]}, lookup)
    assert single["passed"]
    unsupported = {**label, "type": "unsupported", "gold_clause_ids": [], "keys": []}
    human = {**pred, "action": "human", "verifier_passed": False, "citations": [], "needs_human": True,
             "message": "请核实", "reason": "no_evidence"}
    abstain = score(human, unsupported, lookup)
    assert abstain["passed"] and abstain["recall5"] is None
    for reason in ("timeout", "dependency_failure"):
        assert not score({**human, "reason": reason}, unsupported, lookup)["passed"]
    assert not score(pred, unsupported, lookup)["passed"]
    stats = summary([single, row, abstain])
    assert stats["explicit_abstention"] == 1
    clarify = score({**human, "reason": "low_confidence"}, unsupported, lookup)
    assert summary([clarify])["negative_pass"] == 1 and summary([clarify])["explicit_abstention"] == 0
    assert stats["recall5"] == 0.75 and stats["overall"] == 2 / 3
    assert stats["source_validity"] == 1 and stats["citation_precision"] == 0.5


async def test_hotline_context_builder_rechecks_organization_and_limits_hints(corpus, context):
    memory = GovMemory(PolicyFactPlane(corpus), MemorySessionStore())
    ref = PolicyReference(policy_id="target", version_id="target-v1", clause_id="target-clause")
    await memory.save_hint("agent", context, "semantic", "concise")
    await memory.save_hint("agent", context, "procedure", "verify_source")
    await memory.remember("agent", "s", context, "policy", (ref,), assignment_id="repair")
    assert isinstance(memory.context_builder, MemoryContextBuilder)
    small = await memory.build("agent", "s", context, token_budget=9)
    assert small.hints == ("concise",) and not small.references
    full = await memory.build("agent", "s", context, 500, assignment_id="repair", load_followup=True)
    assert {"concise", "verify_source", "policy"} <= set(full.hints)
    assert full.references == full.followup_refs == (ref,)
    assert not (await memory.build("someone_else", "s", context, 500)).references
    restricted = context.model_copy(update={"allowed_levels": frozenset({"city"})})
    assert not (await memory.build("agent", "s", restricted, 500)).references


def test_both_runs_reproduce_from_the_frozen_predictions():
    from scripts.hotline120_view import render

    runs = [ROOT / "results", ROOT / "results/bge"]
    controls = []
    for folder in runs:
        html = render(ROOT, bge=folder.name == "bge")
        assert html.count('<details class="case"') == 120
        env = json.loads((folder / "environment.json").read_text(encoding="utf-8"))
        assert env["policies"] == env["versions"] == 30
        assert env["visible_clauses"] == env["vector_ids"] == verify(ROOT)["clauses"]
        assert env["approval_simulated"] and env["mongo_database"].startswith("gov12345_eval_hl120_")
        controls.append({r["id"]: r["bm25"]["top5"] for r in read_rows(folder / "predictions.jsonl")})
    assert controls[0] == controls[1]
