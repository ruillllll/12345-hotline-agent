"""Run a closed-corpus comparison. Evaluation labels are unavailable to retrieval."""
import argparse
import asyncio
import json
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from app.gov12345.harness import GovHarness
from app.gov12345.policy_facts import PolicyFactPlane
from app.gov12345.policy_retrieval import PolicyRetriever, RetrievalResult
from app.gov12345.policy_search import PolicyQA
from app.gov12345.query_rewriter import gov_tokens
from app.retrieval.bm25 import BM25Index
from app.storage.store import build_store
from scripts.hotline120_data import ROOT, dump, read_rows, require, verify
from scripts.hotline120_db import check_fixture, corpus, fixture, prepare, scope, stage


def write_json(path, value):
    path.write_bytes((json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode())


class ObservedRetriever(PolicyRetriever):
    """Record the actual first five hits before the harness formats an answer."""
    observed = None

    async def retrieve(self, *args, **kwargs):
        self.observed = await super().retrieve(*args, **kwargs)
        return self.observed


class Lexical(PolicyRetriever):
    """Control with a single BM25 query over the same authorized, immutable articles."""
    def __init__(self, facts, index, evidence):
        super().__init__(facts, None, None)
        self.index, self.evidence, self.observed = index, evidence, None

    async def retrieve(self, text, query, limit, *, rewritten=None):
        ranked = self.index.search(text, top_k=limit)
        rows = await self.facts.confirm_evidence([self.evidence[hit["id"]] for hit in ranked])
        self.observed = RetrievalResult(rows)
        return self.observed


async def measure(facts, retriever, question, query):
    qa = PolicyQA(facts, None)
    qa.retriever = retriever
    start = time.perf_counter()
    response = await GovHarness(qa).run(question, query, limit=5)
    elapsed = time.perf_counter() - start
    # Standalone retrieval is useful even if intent handling never called retrieval.
    # It must not be counted as evidence the assistant actually used.
    standalone = retriever.observed is None
    if standalone:
        await retriever.retrieve(question, query, 5)
    ids = [e.reference.clause_id for e in retriever.observed.evidence]
    return {"top5": ids, "retrieval_only": standalone, "harness_ms": round(elapsed * 1000, 2),
            **response.model_dump(mode="json")}


async def run(db, index, embeddings, root, output, frozen):
    proof = await check_fixture(db, index, corpus(root))
    query = scope()
    facts = PolicyFactPlane(build_store(db))
    evidence = await facts.searchable_clauses(query)
    questions = read_rows(root / "questions.jsonl")
    require(len(questions) == 120 and all(set(q) == {"id", "question"} for q in questions), "blind input required")
    bm25 = BM25Index(tokenizer=gov_tokens)
    bm25.index([{"_id": key, "content": "\n".join(filter(None, (
        e.policy.title, e.policy.document_number, e.clause.locator,
        f"第{e.clause.article_number}条" if e.clause.article_number else None,
        *e.clause.section_path, e.clause.text,
    )))} for key, e in evidence.items()])
    meta = {**proof, "dataset_id": frozen["dataset_id"], "as_of": frozen["as_of"],
            "started_at": datetime.now(timezone.utc).isoformat(),
            "embedding_provider": embeddings.provider, "dimension": embeddings.dim, "pi_enabled": False}
    if hasattr(embeddings, "meta"):
        meta.update(model=embeddings.meta, vectors_sha256=embeddings.digest, embeddings_precomputed=True)
    counts = Counter()
    with (output / "predictions.jsonl").open("w", encoding="utf-8", newline="\n") as sink:
        for i, q in enumerate(questions, 1):
            baseline = await measure(facts, Lexical(facts, bm25, evidence), q["question"], query)
            hybrid = await measure(facts, ObservedRetriever(facts, index, embeddings), q["question"], query)
            counts[hybrid["reason"]] += 1
            sink.write(dump({"id": q["id"], "dataset_id": frozen["dataset_id"],
                             "bm25": baseline, "hybrid": hybrid}) + "\n")
            sink.flush()
            if i == 1 or i % 10 == 0:
                print(i, dict(counts), "ms", hybrid["harness_ms"], flush=True)
    meta["finished_at"] = datetime.now(timezone.utc).isoformat()
    write_json(output / "environment.json", meta)


async def main(args):
    names = ["corpus.jsonl", "questions.jsonl"] if args.command == "run" else ["corpus.jsonl"]
    frozen = verify(args.root, names)
    output = args.root / "results"
    if args.bge:
        require(args.command != "stage", "intake is independent of the evaluation encoder")
        output = output / "bge"
    output.mkdir(exist_ok=True, parents=True)
    if args.command == "stage":
        result = await stage(args.root, frozen)
        write_json(output / "intake.json", result)
        return
    db, index, embeddings = fixture(frozen, bge=args.bge)
    try:
        await db.connect()
        if args.command == "prepare":
            proof = await prepare(db, index, embeddings, corpus(args.root))
            write_json(output / "fixture.json", proof)
        else:
            await run(db, index, embeddings, args.root, output, frozen)
    finally:
        await db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["stage", "prepare", "run"])
    parser.add_argument("--bge", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT)
    asyncio.run(main(parser.parse_args()))
