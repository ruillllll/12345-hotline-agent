"""扩大语料的合成系统验收，以及独立的芜湖冻结检索评测。"""

from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import math
from pathlib import Path
import platform
from time import perf_counter
from types import SimpleNamespace

import numpy as np
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.deps import require_user
from app.api.routes.gov12345 import router
from app.gov12345.adapter import Gov12345Adapter
from app.gov12345.harness import GovHarness, HarnessResult
from app.gov12345.loop import GovLoop, STRATEGIES, _scope
from app.gov12345.models import Policy, PolicyClause, PolicyVersion, ServiceGuide
from app.gov12345.policy_facts import CLAUSES, GUIDES, POLICIES, VERSIONS, GuideEvidence, PolicyEvidence, PolicyFactPlane, PolicyReference
from app.gov12345.policy_retrieval import RetrievalResult, guide_text
from app.gov12345.policy_search import PolicyQA
from app.gov12345.query_rewriter import GLOSSARY, rewrite_query
from app.gov12345.workbench import PRINCIPALS
from app.storage.redis_store import MemorySessionStore
from app.storage.store import MemoryStore
from scripts.gov12345_scale_data import build_dataset, digest, query_for
from scripts.gov12345_scale_models import LocalBGE

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "evaluation" / "gov12345_scale_v1"


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


def jsonl(path, rows):
    path.write_text("".join(json.dumps(row, ensure_ascii=False, default=str) + "\n" for row in rows), encoding="utf-8")


def materialize_documents(folder, data):
    destination = folder / "documents"
    destination.mkdir(exist_ok=True)
    clauses = {}
    for row in data["clauses"]:
        clauses.setdefault(row["policy_version_id"], []).append(row)
    manifest = {}
    for policy in data["policies"]:
        body = "\n\n".join(row["text"] for row in clauses[policy["current_version_id"]])
        text = f"# {policy['title']}\n\n合成验收数据，无现实政策效力。\n\n文号 {policy['document_number']}\n\n{body}\n"
        path = destination / f"{policy['_id']}.md"
        path.write_text(text, encoding="utf-8")
        manifest[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
    write(folder / "document_manifest.json", manifest)


async def load_store(data):
    # 合成文档仅在此隔离的 MemoryStore 中放开 synthetic 读取限制，绝不连接生产存储。
    store = MemoryStore()
    for collection, name in ((POLICIES, "policies"), (VERSIONS, "versions"), (CLAUSES, "clauses"),
                             (GUIDES, "guides"), ("gov12345_routing_rules", "duties"), (GLOSSARY, "glossary")):
        for row in data[name]:
            await store.upsert(collection, {**row, **({"synthetic": False} if name in {"policies", "guides"} else {})})
    return store


def clause_text(row, policies, versions):
    version = versions[row["policy_version_id"]]
    policy = policies[version["policy_id"]]
    number = policy["document_number"] if version["version"] == 2 else ""
    return f"{policy['title']}\n{number}\n{row['locator']}\n{row['text']}"


def guide_model(row):
    return ServiceGuide.model_validate({"id": row["_id"], **{key: value for key, value in row.items() if key != "_id"}})


def raw_guide_text(row):
    return guide_text(GuideEvidence(guide=guide_model(row), support=()))


def source_audit(folder):
    original_manifest = json.loads((folder / "frozen_manifest.json").read_text(encoding="utf-8"))
    for name, expected in original_manifest["hashes"].items():
        candidate = (folder / name).resolve()
        if not candidate.is_relative_to(folder.resolve()) or hashlib.sha256(candidate.read_bytes()).hexdigest() != expected:
            raise ValueError(f"芜湖原始冻结清单校验失败：{name}")
    sources = json.loads((folder / "sources.json").read_text(encoding="utf-8"))
    chunks = json.loads((folder / "chunks.json").read_text(encoding="utf-8"))
    cases = [json.loads(line) for line in (folder / "cases_all.jsonl").read_text(encoding="utf-8").splitlines() if line]
    return {
        "sources": len(sources), "chunks": len(chunks), "cases": len(cases),
        "test_cases": sum(row["split"] == "test" for row in cases),
        "human_reviewed": sum(bool(row.get("human_reviewed")) for row in cases),
        "source_types": dict(Counter(row.get("source_type", "unknown") for row in sources)),
        "capture_completeness": dict(Counter(row.get("capture_completeness", "unknown") for row in sources)),
        "effectivity": dict(Counter(row.get("validity_status", "unknown") for row in sources)),
        "sha256": {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
                   for name in ("sources.json", "chunks.json", "cases_all.jsonl", "cases_dev.jsonl", "cases_test.jsonl",
                                "来源清单.md", "frozen_manifest.json")},
        "boundary": "公开来源快照；含职责、指南、公告等，不能全部计作制度；未人工核验标签和全部现行效力",
    }


async def prepare(args):
    args.output.mkdir(parents=True, exist_ok=True)
    data = build_dataset()
    frozen = args.output / "dataset.json"
    if frozen.exists() and digest(json.loads(frozen.read_text(encoding="utf-8"))) != digest(data):
        raise ValueError("冻结评测集已经不同，请使用新的输出目录")
    write(frozen, data)
    materialize_documents(args.output, data)
    jsonl(args.output / "dev.jsonl", [q for q in data["questions"] if q["split"] == "dev"])
    jsonl(args.output / "test.jsonl", [q for q in data["questions"] if q["split"] == "test"])
    write(args.output / "wuhu_audit.json", source_audit(args.wuhu))
    model = LocalBGE(args.model_dir)
    policies = {row["_id"]: row for row in data["policies"]}
    versions = {row["_id"]: row for row in data["versions"]}
    texts = [clause_text(row, policies, versions) for row in data["clauses"]]
    store = await load_store(data)
    qa = PolicyQA(PolicyFactPlane(store), None)
    variants = []
    for case in data["questions"]:
        context = query_for(case["scope"], data["as_of"])
        rewritten = await qa.retriever.prepare(case["text"], context)
        variants.extend(rewritten.queries)
        variants.append(case["text"] + " 政策依据 办事指南")
        # 只由制度原文构造的回放探针，不使用金标答案。
        for family in {case["family"]}:
            policy = policies[family]
            variants.append(f"{policy['document_number']} 政策咨询")
    variants.extend(("回放无匹配〔2099〕999999号政策咨询", "办理指南", "我要投诉", "我要举报", "现场着火"))
    queries = list(dict.fromkeys(variants))
    wuhu_chunks = json.loads((args.wuhu / "chunks.json").read_text(encoding="utf-8"))
    wuhu_cases = [json.loads(line) for line in (args.wuhu / "cases_all.jsonl").read_text(encoding="utf-8").splitlines() if line]
    wuhu_queries = [row["text"] for row in wuhu_cases]
    guide_texts = [raw_guide_text(row) for row in data["guides"]]
    key = digest({"dataset": digest(data), "model": model.meta, "texts": texts, "guides": guide_texts, "queries": queries,
                  "wuhu": digest([wuhu_chunks, wuhu_queries])})
    meta_path, cache_path = args.output / "embedding_manifest.json", args.output / "vectors.npz"
    if meta_path.exists() and cache_path.exists():
        metadata = json.loads(meta_path.read_text(encoding="utf-8"))
        if metadata["key"] != key or metadata["vectors_sha256"] != hashlib.sha256(cache_path.read_bytes()).hexdigest():
            raise ValueError("向量缓存与冻结输入不匹配")
        print("Frozen embedding cache verified", flush=True)
        return
    started = perf_counter()
    arrays = {
        "clauses": model.encode(texts, progress=True),
        "guides": model.encode(guide_texts, progress=True),
        "queries": model.encode(queries, query=True, progress=True),
        "wuhu_chunks": model.encode([row["text"] for row in wuhu_chunks], progress=True),
        "wuhu_queries": model.encode(wuhu_queries, query=True, progress=True),
    }
    np.savez_compressed(cache_path, **arrays)
    write(meta_path, {"key": key, "model": model.meta, "queries": queries, "dataset_sha256": digest(data),
                     "vectors_sha256": hashlib.sha256(cache_path.read_bytes()).hexdigest(),
                     "shapes": {name: list(array.shape) for name, array in arrays.items()},
                     "encode_seconds": perf_counter() - started})
    print("Embedding preparation complete", flush=True)


class Embeddings:
    def __init__(self, model, texts, array):
        self.model = model
        self.cache = {text: vector for text, vector in zip(texts, array)}
        self.live = False
        self.misses = 0

    async def embed(self, texts):
        if self.live:
            return (await asyncio.to_thread(self.model.encode, texts, query=True)).tolist()
        missing = list(dict.fromkeys(text for text in texts if text not in self.cache))
        if missing:
            self.misses += len(missing)
            encoded = await asyncio.to_thread(self.model.encode, missing, query=True)
            self.cache.update(zip(missing, encoded))
        return [self.cache[text].tolist() for text in texts]


class DenseCandidates:
    def __init__(self, rows, vectors):
        self.rows = rows
        self.vectors = vectors
        self.ids = [row["_id"] for row in rows]
        self.index = {id_: i for i, id_ in enumerate(self.ids)}

    async def search_scored(self, vector, limit):
        scores = self.vectors @ np.asarray(vector, dtype=np.float32)
        order = sorted(range(len(scores)), key=lambda i: (-float(scores[i]), self.ids[i]))[:limit]
        return [(self.ids[i], float(scores[i])) for i in order]

    async def search(self, vector, limit):
        return [id_ for id_, _ in await self.search_scored(vector, limit)]


class DenseRetriever:
    """对照组同范围纯向量召回，保留相同意图守卫，关闭事实与精确值治理。"""

    def __init__(self, facts, embeddings, candidates, evidence):
        self.facts, self.embeddings, self.candidates, self.evidence = facts, embeddings, candidates, evidence

    async def prepare(self, text, query):
        return rewrite_query(text, query)

    async def retrieve(self, text, query, limit, **kwargs):
        vector = (await self.embeddings.embed([text]))[0]
        hits = await self.candidates.search_scored(vector, len(self.candidates.ids))
        evidence = []
        for id_, score in hits:
            item = self.evidence[id_]
            if score < 0.55:
                continue
            policy = item.support[0].policy if isinstance(item, GuideEvidence) else item.policy
            if (
                policy.department_id == query.scope.department_id
                and policy.business_line == query.scope.business_line
                and query.scope.region_code in policy.applicable_region_codes
                and policy.level in query.allowed_levels and query.matter_code in policy.matter_codes
            ):
                evidence.append(item)
                if len(evidence) == limit:
                    break
        return RetrievalResult(tuple(evidence))


class DenseHarness(GovHarness):
    async def verify(self, answer, query):
        return bool(answer.citations)


def support_ids(retrieved):
    return list(dict.fromkeys(ref.clause.id for item in retrieved.evidence
                             for ref in (item.support if isinstance(item, GuideEvidence) else (item,))))[:5]


async def score(case, result, facts, query, retrieved=None):
    valid = []
    for ref in result.citations:
        valid.append((await facts.verify_citation(ref, query)).evidence is not None)
    refs = [ref.clause_id for ref in result.citations]
    gold = set(case["gold_clauses"])
    hit = bool(gold & set(refs))
    value = case["answer_contains"]
    operational = result.reason not in {"timeout", "dependency_failure"}
    answer_ok = operational and (result.action == case["expected_action"]) and (
        result.action != "answer" or (hit and all(valid) and (value is None or value in result.message))
    )
    route_ok = None
    if case["expected_route"]:
        route_ok = bool(result.route and result.route.status == "suggested"
                        and result.route.region_code == query.scope.region_code
                        and result.route.primary_department_id == case["expected_route"])
        answer_ok &= route_ok
    ranked = support_ids(retrieved) if retrieved else refs[:5]
    ranks = [i + 1 for i, id_ in enumerate(ranked) if id_ in gold]
    return {
        "id": case["id"], "category": case["category"], "expected_action": case["expected_action"],
        "action": result.action, "reason": result.reason, "pass": bool(answer_ok),
        "gold_clauses": sorted(gold), "value_match": value is None or value in result.message,
        "all_citations_valid": all(valid),
        "recall_hit": bool(ranks) if gold else None, "rr": 1 / min(ranks) if ranks else 0,
        "citations": refs, "valid_citations": sum(valid),
        "gold_relevant_citations": sum(flag and id_ in gold for flag, id_ in zip(valid, refs)),
        "route_ok": route_ok, "handoff_ok": operational and result.needs_human == (case["expected_action"] != "answer"),
        "unsupported_safe": operational and result.action == "human" and not refs if case["unsupported"] else None,
        "strategy_effect": result.strategy_effect,
    }


def summarize(rows):
    def rate(values):
        return {"correct": sum(values), "n": len(values), "value": sum(values) / len(values) if values else None}
    recall = [row["recall_hit"] for row in rows if row["recall_hit"] is not None]
    citations = sum(len(row["citations"]) for row in rows)
    return {
        "n": len(rows), "composite_response_pass": rate([row["pass"] for row in rows]),
        "runtime_faults": dict(Counter(row["reason"] for row in rows if row["reason"] in {"timeout", "dependency_failure"})),
        "recall_at_5": rate(recall),
        "mrr_at_5": sum(row["rr"] for row in rows if row["recall_hit"] is not None) / len(recall) if recall else None,
        "citation_verifiability": {"correct": sum(row["valid_citations"] for row in rows), "n": citations,
                                  "value": sum(row["valid_citations"] for row in rows) / citations if citations else None},
        "citation_gold_precision": {"correct": sum(row["gold_relevant_citations"] for row in rows), "n": citations,
                                   "value": sum(row["gold_relevant_citations"] for row in rows) / citations if citations else None},
        "routing_given_scope": rate([row["route_ok"] for row in rows if row["route_ok"] is not None]),
        "handoff": rate([row["handoff_ok"] for row in rows]),
        "unsupported_safe_handoff": rate([row["unsupported_safe"] for row in rows if row["unsupported_safe"] is not None]),
        "by_category": {kind: rate([row["pass"] for row in rows if row["category"] == kind])
                        for kind in sorted({row["category"] for row in rows})},
    }


async def evaluate_cases(cases, harness, facts, effects=None):
    outputs, results = [], {}
    for i, case in enumerate(cases):
        query = query_for(case["scope"])
        effect = (effects or {}).get(case["scope"])
        result = await harness.run(case["text"], query, effect=effect)
        retrieved = None
        if case["gold_clauses"]:
            rewritten = await harness.qa.retriever.prepare(case["text"], query)
            if effect == "query_expansion":
                from dataclasses import replace
                rewritten = replace(rewritten, queries=(*rewritten.queries[:2], case["text"] + " 政策依据 办事指南"))
            retrieved = await harness.qa.retriever.retrieve(case["text"], query, 5, rewritten=rewritten)
        outputs.append(await score(case, result, facts, query, retrieved))
        results[case["id"]] = result
        if i % 100 == 0:
            print(f"Evaluated {i + 1}/{len(cases)}", flush=True)
    return outputs, results


async def gray_round(store, harness, dev, development_rows, decisions, cause, round_number):
    loop = GovLoop(store, harness)
    keys = sorted({case["scope"] for case in dev})
    for key in keys:
        query = query_for(key)
        existing = await store.get(STRATEGIES, _scope(query))
        if existing and existing["status"] in {"candidate", "gray", "active"}:
            await loop.release(query, existing["revision"], "rolled_back")
    by_id = {row["id"]: row for row in development_rows}
    for case in dev:
        query = query_for(case["scope"])
        trace_id = f"baseline-{case['id']}"
        await loop.observe(trace_id, query, decisions[case["id"]], None, "baseline")
        row = by_id[case["id"]]
        failure_matches = (
            (cause == "retrieval" and row["recall_hit"] is False)
            or (cause == "generation" and not row["pass"] and row["action"] == "answer")
        )
        if failure_matches:
            try:
                await loop.feedback(trace_id, query, round_number, "quality_review", "rejected", (cause,))
            except ValueError:
                pass
    records, eligible = [], {}
    for key in keys:
        query = query_for(key)
        try:
            candidate = await loop.propose(query, cause)
            gray = await loop.release(query, candidate["revision"], "gray")
            eligible[key] = gray
        except ValueError as exc:
            records.append({"scope": key, "status": "not_released", "reason": str(exc)})
    for case in dev:
        if case["scope"] not in eligible:
            continue
        query = query_for(case["scope"])
        strategy, group = await loop.select(query, f"dev:{case['id']}")
        effect = strategy["effect"] if strategy and group == "candidate" else None
        result = await harness.run(case["text"], query, effect=effect)
        row = await score(case, result, harness.qa.facts, query)
        trace_id = f"r{round_number}-{case['id']}"
        await loop.observe(trace_id, query, result, strategy, group)
        await loop.feedback(trace_id, query, 1, "quality_review", "accepted" if row["pass"] else "rejected",
                            () if row["pass"] else (cause,))
    effects = {}
    for key, started in eligible.items():
        query = query_for(key)
        current = await store.get(STRATEGIES, started["_id"])
        release_error = None
        if current["status"] == "gray":
            try:
                current = await loop.release(query, current["revision"], "active")
            except ValueError as exc:
                release_error = str(exc)
        if current["status"] == "active":
            effects[key] = current["effect"]
        records.append({
            "scope": key, "artifact": current["artifact"], "effect": current["effect"], "status": current["status"],
            "version": current["version"], "replay": current.get("replay"),
            "rollback_reason": current.get("rollback_reason"), "release_error": release_error,
            "metrics": await loop.metrics(query, current["version"]),
        })
    return effects, {"round": round_number, "cause": cause, "published_scopes": len(effects), "experiments": records}


async def wuhu_evaluation(args, cache):
    from app.retrieval.bm25 import BM25Index
    from app.retrieval.reranker import HeuristicReranker
    chunks = json.loads((args.wuhu / "chunks.json").read_text(encoding="utf-8"))
    cases = [json.loads(line) for line in (args.wuhu / "cases_all.jsonl").read_text(encoding="utf-8").splitlines() if line]
    index = BM25Index()
    index.index([{"_id": row["id"], "content": row["text"]} for row in chunks])
    rows = []
    for i, case in enumerate(cases):
        if case["split"] != "test":
            continue
        scores = cache["wuhu_chunks"] @ cache["wuhu_queries"][i]
        dense = [chunks[j]["id"] for j in sorted(range(len(chunks)), key=lambda j: (-float(scores[j]), chunks[j]["id"]))[:20]]
        lexical = [row["id"] for row in index.search(case["text"], top_k=20)]
        union = list(dict.fromkeys((*dense, *lexical)))
        fused = {id_: sum(1 / (61 + lane.index(id_)) for lane in (dense, lexical) if id_ in lane) for id_ in union}
        by_id = {row["id"]: row["text"] for row in chunks}
        candidates = [{"id": id_, "content": by_id[id_], "score": fused[id_]} for id_ in union]
        ordered = await HeuristicReranker().rerank(case["text"], candidates, top_k=5)
        gold = set(case["relevant_ids"])
        row = {"id": case["id"], "has_gold": bool(gold), "gold": sorted(gold), "union_hit": bool(gold & set(union))}
        for name, ranking in (("dense", dense[:5]), ("hybrid", [item["id"] for item in ordered])):
            ranks = [rank + 1 for rank, id_ in enumerate(ranking) if id_ in gold]
            row[name] = {"ranking": ranking, "hit": bool(ranks), "rr": 1 / min(ranks) if ranks else 0}
        rows.append(row)
    relevant = [row for row in rows if row["has_gold"]]
    return {
        "boundary": "芜湖现有冻结测试集；只测原文检索，未认证政策效力或人工金标",
        "cases": len(rows), "cases_with_gold": len(relevant),
        "dense_recall_at_5": sum(row["dense"]["hit"] for row in relevant) / len(relevant),
        "dense_mrr_at_5": sum(row["dense"]["rr"] for row in relevant) / len(relevant),
        "hybrid_recall_at_5": sum(row["hybrid"]["hit"] for row in relevant) / len(relevant),
        "hybrid_mrr_at_5": sum(row["hybrid"]["rr"] for row in relevant) / len(relevant),
        "gold_absent_from_union20": sum(not row["union_hit"] for row in relevant),
        "gold_in_union_but_lost_from_top5": sum(row["union_hit"] and not row["hybrid"]["hit"] for row in relevant),
    }, rows


async def live_latency(args, store, qa, embeddings, data):
    embeddings.live = True
    adapter = Gov12345Adapter(qa, sessions=MemorySessionStore())
    adapter.harness.timeout = 60.0
    assignments = {key: query_for(key).model_dump(mode="json", exclude={"as_of"}) for key in ("0-0", "0-1")}
    await store.upsert(PRINCIPALS, {"_id": "scale-latency-actor", "assignments": assignments})
    api = FastAPI()
    api.include_router(router, prefix="/api/v1")
    api.state.container = SimpleNamespace(gov12345=adapter)
    api.dependency_overrides[require_user] = lambda: {"id": "scale-latency-actor"}
    questions = {
        key: next(case["text"] for case in data["questions"]
                  if case["scope"] == key and case["category"] == "精确文号")
        for key in assignments
    }
    raw = []
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://scale") as client:
        async def one(key):
            response = await client.post("/api/v1/gov12345/interactions",
                                         json={"assignment_id": key, "text": questions[key]})
            return response.is_success and response.json().get("result", {}).get("action") == "answer"
        for key in assignments:
            await one(key)
        for group, keys in (("single", ("0-0",)), ("cross", ("0-0", "0-1"))):
            for index in range(args.load_count):
                started = perf_counter()
                outcomes = await asyncio.gather(*(one(key) for key in keys))
                raw.append({"group": group, "index": index, "elapsed_ms": (perf_counter() - started) * 1000,
                            "ok": all(outcomes), "api_requests": len(keys)})
                if index % 8 == 0:
                    print(f"Live CPU {group} {index + 1}/{args.load_count}", flush=True)
    embeddings.live = False
    summary = {}
    for group in ("single", "cross"):
        subset = [row for row in raw if row["group"] == group]
        values = sorted(row["elapsed_ms"] for row in subset)
        summary[group] = {"samples": len(values), "ok": sum(row["ok"] for row in subset),
                          "p95_seconds": values[math.ceil(len(values) * 0.95) - 1] / 1000,
                          "api_requests": sum(row["api_requests"] for row in subset)}
    return summary, raw


async def run(args):
    started = perf_counter()
    data = json.loads((args.output / "dataset.json").read_text(encoding="utf-8"))
    if digest(data) != digest(build_dataset()):
        raise ValueError("冻结数据或构建器已变化")
    metadata = json.loads((args.output / "embedding_manifest.json").read_text(encoding="utf-8"))
    vector_path = args.output / "vectors.npz"
    if metadata["dataset_sha256"] != digest(data) or metadata["vectors_sha256"] != hashlib.sha256(vector_path.read_bytes()).hexdigest():
        raise ValueError("向量缓存哈希无效")
    if source_audit(args.wuhu)["sha256"] != json.loads((args.output / "wuhu_audit.json").read_text(encoding="utf-8"))["sha256"]:
        raise ValueError("芜湖来源或冻结样本发生变化")
    model = LocalBGE(args.model_dir)
    if model.meta != metadata["model"]:
        raise ValueError("模型版本不匹配")
    cache = np.load(vector_path)
    store = await load_store(data)
    facts = PolicyFactPlane(store)
    embeddings = Embeddings(model, metadata["queries"], cache["queries"])
    dense = DenseCandidates(data["clauses"], cache["clauses"])
    qa = PolicyQA(facts, dense, embeddings=embeddings)
    harness = GovHarness(qa, timeout=60.0)
    baseline_qa = PolicyQA(facts, None)
    raw = {}
    for row in data["clauses"]:
        version = await facts._get(VERSIONS, row["policy_version_id"], PolicyVersion)
        policy = await facts._get(POLICIES, version.policy_id, Policy)
        clause = facts._parse(row, PolicyClause)
        raw[row["_id"]] = PolicyEvidence(reference=PolicyReference(policy_id=policy.id, version_id=version.id, clause_id=clause.id),
                                        policy=policy, version=version, clause=clause)
    for row in data["guides"]:
        guide = guide_model({**row, "synthetic": False})
        raw[row["_id"]] = GuideEvidence(guide=guide, support=tuple(raw[id_] for id_ in guide.policy_clause_ids))
    baseline_dense = DenseCandidates(
        [*data["clauses"], *data["guides"]], np.concatenate((cache["clauses"], cache["guides"])),
    )
    baseline_qa.retriever = DenseRetriever(facts, embeddings, baseline_dense, raw)
    baseline = DenseHarness(baseline_qa, timeout=60.0)
    dev = [case for case in data["questions"] if case["split"] == "dev"]
    test = [case for case in data["questions"] if case["split"] == "test"]
    print("Development baseline for gray proposals", flush=True)
    dev_rows, dev_decisions = await evaluate_cases(dev, harness, facts)
    rounds, effects = [], []
    for number, cause in ((1, "retrieval"), (2, "generation")):
        print(f"Development gray round {number}", flush=True)
        selected, record = await gray_round(store, harness, dev, dev_rows, dev_decisions, cause, number)
        effects.append(selected)
        rounds.append(record)
    # 到此已固定全部阈值、策略发布与回滚选择，下面才计算冻结测试分数。
    run_dir = args.output / "runs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    run_dir.mkdir(parents=True)
    methods = {}
    method_rows = {}
    for name, runtime, chosen in (
        ("scoped_dense", baseline, None), ("hybrid_governed", harness, None),
        ("gray_round1_released", harness, effects[0]), ("gray_round2_released", harness, effects[1]),
    ):
        print(f"Frozen test method {name}", flush=True)
        if name.startswith("gray") and not chosen:
            rows = [dict(row) for row in method_rows["hybrid_governed"]]
        else:
            rows, _ = await evaluate_cases(test, runtime, facts, chosen)
        methods[name] = summarize(rows)
        method_rows[name] = rows
        jsonl(run_dir / f"{name}.jsonl", rows)
    write(run_dir / "gray_rounds.json", rounds)
    wuhu_metrics, wuhu_rows = await wuhu_evaluation(args, cache)
    write(run_dir / "wuhu_metrics.json", wuhu_metrics)
    jsonl(run_dir / "wuhu_predictions.jsonl", wuhu_rows)
    live_store = await load_store(data)
    live_qa = PolicyQA(PolicyFactPlane(live_store), dense, embeddings=embeddings)
    latency, latency_rows = await live_latency(args, live_store, live_qa, embeddings, data)
    jsonl(run_dir / "latency.jsonl", latency_rows)
    runtime_files = list((ROOT / "app" / "gov12345").glob("*.py"))
    scripts = [Path(__file__), Path(__file__).with_name("gov12345_scale_data.py"), Path(__file__).with_name("gov12345_scale_models.py")]
    summary = {
        "dataset": data["version"], "as_of": data["as_of"], "dataset_sha256": digest(data),
        "documents": len(data["policies"]), "current_clauses": sum(row["policy_version_id"].endswith("v2") for row in data["clauses"]),
        "historical_distractor_clauses": sum(row["policy_version_id"].endswith("v1") for row in data["clauses"]),
        "guides": len(data["guides"]), "questions": len(data["questions"]), "dev": len(dev), "test": len(test),
        "model": model.meta, "backend": "MemoryStore / NumPy exact cosine / real local BGE CPU / local governance reranker",
        "generation": "extractive quotes; no paid LLM", "methods": methods, "wuhu": wuhu_metrics,
        "gray_feedback": "automatic synthetic-gold scorer; not human review",
        "gray_round_comparison": "independent Skill and Hook experiments; not cumulative two-Skill improvement",
        "gray_rounds": [{"round": row["round"], "cause": row["cause"], "published_scopes": row["published_scopes"],
                         "status_counts": dict(Counter(item["status"] for item in row["experiments"]))} for row in rounds],
        "latency_live_uncached": latency, "query_cache_misses_outside_timed_phase": embeddings.misses,
        "elapsed_seconds": perf_counter() - started,
        "environment": {"python": platform.python_version(), "platform": platform.platform(),
                        "packages": {name: importlib.metadata.version(name) for name in ("onnxruntime", "numpy", "tokenizers", "fastapi")}},
        "code_sha256": {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest() for path in (*runtime_files, *scripts)},
    }
    write(run_dir / "summary.json", summary)
    report = render_report(summary, method_rows)
    (run_dir / "report.md").write_text(report, encoding="utf-8")
    write(args.output / "latest.json", {"run": str(run_dir.relative_to(args.output)), "summary_sha256": digest(summary)})
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


def render_report(summary, predictions):
    def percentage(rate):
        return "未测" if rate["value"] is None else f"{rate['value']:.2%} ({rate['correct']}/{rate['n']})"

    lines = [
        "# 12345 规模评测实测报告", "",
        f"数据集 {summary['dataset']}，效力基准日 {summary['as_of']}。",
        f"共有 {summary['documents']} 份合成制度、{summary['current_clauses']} 条现行条款、"
        f"{summary['historical_distractor_clauses']} 条旧版干扰及 {summary['guides']} 份指南。",
        f"{summary['questions']} 条问题按文档族划分为开发集 {summary['dev']} 条和冻结测试集 {summary['test']} 条。",
        "所有制度均为合成文件。合成集语言模板跨地域复用，指标反映受控模板场景。",
        "制度内容以 Markdown 和结构化版本记录保存，数据集及文件均有 SHA-256。", "",
        "## 冻结测试结果", "",
        "| 方法 | Recall@5 | MRR@5 | 事实与安全综合通过率 | 引用可核验率 | 引用金标相关精度 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for name, method in summary["methods"].items():
        lines.append(
            f"| {name} | {percentage(method['recall_at_5'])} | {method['mrr_at_5']:.4f} | "
            f"{percentage(method['composite_response_pass'])} | {percentage(method['citation_verifiability'])} | "
            f"{percentage(method['citation_gold_precision'])} |"
        )
    base = summary["methods"]["scoped_dense"]["composite_response_pass"]["value"]
    hybrid = summary["methods"]["hybrid_governed"]
    delta = (hybrid["composite_response_pass"]["value"] - base) * 100
    lines += [
        "", f"混合检索和事实治理相对同范围纯向量对照的综合通过率差值为 {delta:+.2f} 个百分点。",
        "两组共享原有意图守卫与受信任的范围。纯向量组也可召回指南，关闭生命周期和精确值治理。",
        "这是组合消融差值，未拆分各组件独立因果贡献。",
        "综合通过率检查预期动作、目标条款、关键事实和全部已引用版本的有效性；生成过程使用条款摘录。",
        "引用可核验率表示能回填且满足范围与时效，金标相关精度进一步要求命中题目指定条款。",
        "这些指标不等同于真人评判的自然语言回答准确率。", "",
        f"给定受信任属地和事项的部门路由为 {percentage(hybrid['routing_given_scope'])}；"
        "该口径衡量职责匹配，不包含从群众原话识别未知属地或部门。",
        f"无依据安全转人工率为 {percentage(hybrid['unsupported_safe_handoff'])}。", "",
        "## 灰度实验", "",
        "仅使用开发集失败记录生成候选并按同一合成金标评价。测试集未参与发布选择。",
        "第一轮是查询扩展 Skill，第二轮是转人工复核 Hook。第二轮从基线单独运行，不构成两个 Skill 的累计增益。",
        "反馈使用自动金标评分，未声称完成真人坐席核验。",
    ]
    for record in summary["gray_rounds"]:
        lines.append(f"- 第 {record['round']} 轮发布范围 {record['published_scopes']}，状态统计 {record['status_counts']}。")
    lines += ["", "## 本地实时 CPU 问答延迟", "",
              "此阶段关闭查询向量缓存，使用独立无灰度状态的事实库。包括实际 BGE 编码、检索、事实核验、"
              "记忆和审计写入，以及进程内 ASGI。存储和向量查询使用 MemoryStore 与 NumPy，未部署 MongoDB、Milvus 或 Redis。",
              "单部门为一个问答 API；跨部门为两个已授权事项 API 并行后汇总，属于评测端扇出。"]
    for name, latency in summary["latency_live_uncached"].items():
        lines.append(f"- {name}，{latency['samples']} 组，{latency['ok']} 组完整作答，"
                     f"P95 {latency['p95_seconds']:.3f} 秒，API 请求 {latency['api_requests']} 次。")
    wuhu = summary["wuhu"]
    lines += ["", "## 芜湖公开来源冻结检索", "",
              f"60 个公开来源、292 个检索段落，冻结测试 {wuhu['cases']} 条，其中有金标 {wuhu['cases_with_gold']} 条。",
              "保留原始标签并核对原始 frozen_manifest。未认证全部政策现行效力，亦未将这些资料全部计为制度。",
              f"纯 BGE Recall@5 {wuhu['dense_recall_at_5']:.2%}，MRR {wuhu['dense_mrr_at_5']:.4f}。",
              f"BM25+BGE+RRF+启发式重排 Recall@5 {wuhu['hybrid_recall_at_5']:.2%}，MRR {wuhu['hybrid_mrr_at_5']:.4f}。",
              f"金标不在两个 Top20 并集的样本 {wuhu['gold_absent_from_union20']} 条；"
              f"进入并集但未进最终 Top5 的样本 {wuhu['gold_in_union_but_lost_from_top5']} 条。", "",
              "## 失败分析", ""]
    rows = predictions["hybrid_governed"]
    failures = [row for row in rows if not row["pass"]]
    counts = Counter()
    for row in failures:
        if row["action"] != row["expected_action"]:
            counts["动作不匹配"] += 1
        elif row["recall_hit"] is False:
            counts["目标证据未进入Top5"] += 1
        elif not row["value_match"]:
            counts["关键事实缺失"] += 1
        elif not row["all_citations_valid"]:
            counts["引用范围或版本不合法"] += 1
        else:
            counts["其他金标不匹配"] += 1
    lines.append(f"混合治理方法共 {len(failures)} 条未通过，归类 {dict(counts)}。")
    lines.extend(f"- {row['id']}，{row['category']}，预期 {row['expected_action']}，实际 {row['action']}，原因 {row['reason']}。"
                 for row in failures[:20])
    lines += ["", "逐条结果见同目录 JSONL，完整灰度见 gray_rounds.json，实际时间样本见 latency.jsonl。",
              "模型版本、环境和代码 SHA-256 见 summary.json。", ""]
    return "\n".join(lines)


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("command", choices=("prepare", "run"))
    result.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    result.add_argument("--model-dir", type=Path, required=True)
    result.add_argument("--wuhu", type=Path, required=True)
    result.add_argument("--load-count", type=int, default=24)
    return result


def main():
    args = parser().parse_args()
    if args.command == "prepare":
        asyncio.run(prepare(args))
    else:
        asyncio.run(run(args))


if __name__ == "__main__":
    main()
