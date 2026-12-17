"""Run the frozen blind questions through the live pi service and isolated BGE index."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from app.gov12345 import grounded_pi, harness, policy_retrieval
from app.gov12345.harness import GovHarness
from app.gov12345.policy_facts import PolicyFactPlane
from app.gov12345.policy_search import PolicyQA
from app.integrations.pi_runtime import PiAgentRuntimeClient
from app.storage.store import build_store
from scripts.hotline120_data import ROOT, dump, jsonl, read_rows, require, sha, verify
from scripts.hotline120_db import check_fixture, corpus, fixture, local_settings, scope
from scripts.hotline120_live_bge import LiveBGE
from scripts.hotline120_run import ObservedRetriever, write_json


def now():
    return datetime.now(timezone.utc).isoformat()


class ObservedPi(PiAgentRuntimeClient):
    """One client per question. Never persist credentials, system prompts or raw model text."""

    def __init__(self, settings, qid):
        super().__init__(settings)
        self.qid = qid
        self.calls = []

    def _output(self, data):
        self.calls[-1].update(model=data.get("model"), usage=data.get("usage"), pi_ms=data.get("latencyMs"))
        return super()._output(data)

    async def run_json(self, agent_type, system_prompt, prompt, **kwargs):
        if not self.enabled or kwargs.get("allowed_tools") != []:
            raise RuntimeError("expected tool-free live pi")
        for attempt in (1, 2):
            record = {"stage": agent_type, "attempt": attempt, "ok": False, "prompt_sha256": sha(prompt)}
            self.calls.append(record)
            start = time.perf_counter()
            try:
                output = await super().run_json(agent_type, system_prompt, prompt,
                                                trace_id=f"hl120-{self.qid}-{agent_type}-{attempt}", **kwargs)
            finally:
                record["latency_ms"] = round(1000 * (time.perf_counter() - start), 2)
            if isinstance(output, dict) and record.get("model"):
                record["ok"] = True
                record["response_sha256"] = sha(dump(output))
                return output
            if attempt == 1:
                await asyncio.sleep(0.8)
        raise RuntimeError("live pi model failed")


async def measure(item, settings, facts, index, encoder, query, dataset_id):
    pi = ObservedPi(settings, item["id"])
    qa = PolicyQA(facts, index, embeddings=encoder)
    retriever = ObservedRetriever(facts, index, encoder)
    qa.retriever = retriever
    pipeline = GovHarness(qa, timeout=settings.gov12345_harness_timeout, pi_runtime=pi,
                          pi_step_timeout=settings.gov12345_pi_step_timeout, strict_model=True)
    start = time.perf_counter()
    try:
        result = await pipeline.run(item["question"], query, limit=5)
    finally:
        await pi.close()
    elapsed_ms = round(1000 * (time.perf_counter() - start), 2)
    standalone = retriever.observed is None
    if standalone:
        # Early routing is never credited with the evidence found by this diagnostic.
        await retriever.retrieve(item["question"], query, 5)
    ranked = [e.reference.clause_id for e in retriever.observed.evidence]
    prediction = {"top5": ranked[:5], "retrieval_only": standalone, "harness_ms": elapsed_ms,
                  "candidate_ids": ranked, **result.model_dump(mode="json")}
    return {"id": item["id"], "dataset_id": dataset_id, "hybrid": prediction, "llm": {"calls": pi.calls}}


async def run(args):
    settings = local_settings()
    require(settings.gov12345_strict_model and settings.pi_agent_enabled and settings.internal_api_token
            and settings.pi_agent_url == "http://pi-agent:8100", "strict pi service required")
    frozen = verify(ROOT, ["corpus.jsonl", "questions.jsonl"])
    questions = read_rows(ROOT / "questions.jsonl")
    require(len(questions) == len({q["id"] for q in questions}) == 120
            and all(set(q) == {"question", "id"} for q in questions), "blind input only")
    db, index, embeddings = fixture(frozen, bge=True)
    encoder = LiveBGE(embeddings, args.model_dir)
    require(re.fullmatch(r"llm(?:-[a-zA-Z0-9_-]{1,60})?", args.run_name), "invalid model run name")
    output = ROOT / "results" / args.run_name
    output.mkdir(exist_ok=True)
    protocol = {Path(module.__file__).name: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
                for module in (grounded_pi, harness, policy_retrieval)}
    try:
        await db.connect()
        proof = await check_fixture(db, index, corpus(ROOT))
        facts = PolicyFactPlane(build_store(db))
        query = scope()
        metadata = {"dataset_id": frozen["dataset_id"], "as_of": frozen["as_of"], "pi_enabled": True,
                    "strict_model": True, "model": settings.deepseek_model, "protocol": protocol,
                    "candidate_depth": 16, "citation_limit": 5, "embedding_provider": encoder.provider,
                    "dimension": encoder.dim, "vectors_sha256": encoder.digest, "started_at": now(), **proof}
        path, journal = output / "environment.json", output / "progress.jsonl"
        if (output / "predictions.jsonl").exists():
            print("Run already complete. Use a new --run-name to start another billable run.")
            return
        if path.exists():
            previous = json.loads(path.read_text(encoding="utf-8"))
            require(all(previous.get(k) == v for k, v in metadata.items() if k != "started_at"),
                    "run protocol changed, preserve existing output before starting a new run")
            metadata["started_at"] = previous["started_at"]
        else:
            require(not journal.exists(), "journal without metadata")
            write_json(path, metadata)
        done = {row["id"]: row for row in read_rows(journal)} if journal.exists() else {}
        require(set(done) <= {q["id"] for q in questions}
                and all(x["dataset_id"] == frozen["dataset_id"] for x in done.values()), "mixed runs")
        throttle = asyncio.Semaphore(args.concurrency)
        with journal.open("a", encoding="utf-8", newline="\n") as log:
            async def handle(q):
                async with throttle:
                    row = await measure(q, settings, facts, index, encoder, query, frozen["dataset_id"])
                    done[q["id"]] = row
                    log.write(dump(row) + "\n")
                    log.flush()
                    if len(done) <= 3 or len(done) % 10 == 0:
                        print("completed", len(done), dict(Counter(x["hybrid"]["reason"] for x in done.values())),
                              "calls", sum(len(x["llm"]["calls"]) for x in done.values()), flush=True)

            pending = [q for q in questions if q["id"] not in done]
            if not done:
                await handle(pending.pop(0))
                require(any(c["ok"] for x in done.values() for c in x["llm"]["calls"]),
                        "no confirmed provider response, stopping before batch")
            await asyncio.gather(*(handle(q) for q in pending))
        rows = [done[q["id"]] for q in questions]
        calls = [c for r in rows for c in r["llm"]["calls"]]
        require(len(rows) == 120 and any(c["ok"] for c in calls), "missing calls")
        models = sorted({c["model"] for c in calls if c["ok"]})
        metadata.update(finished_at=now(), response_models=models, calls=len(calls),
                        measured_usage_calls=sum(bool(c.get("usage")) for c in calls),
                        measured_total_tokens=sum((c.get("usage") or {}).get("totalTokens", 0) for c in calls))
        (output / "predictions.jsonl").write_bytes(jsonl(rows).encode("utf-8"))
        write_json(path, metadata)
        print("provider", models, "tokens", metadata["measured_total_tokens"], "completed", len(rows))
    finally:
        await db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-name", default="llm")
    parser.add_argument("--model-dir", type=Path, default=Path("/opt/bge-small"))
    parser.add_argument("--concurrency", type=int, choices=range(1, 9), default=5)
    asyncio.run(run(parser.parse_args()))
