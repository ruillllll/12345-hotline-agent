"""阶段 8 合成评测和本机 ASGI 小规模并发压测。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
from collections import Counter
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.deps import require_user
from app.api.routes.gov12345 import router
from app.gov12345.access import AccessGrant, AccessScope, DataClass, Role
from app.gov12345.adapter import Gov12345Adapter
from app.gov12345.harness import DUTIES
from app.gov12345.loop import TRACES
from app.gov12345.memory import AUDIT, MEMORY
from app.gov12345.policy_facts import CLAUSES, GUIDES, POLICIES, VERSIONS, GuideEvidence, PolicyFactPlane, PolicyQuery
from app.gov12345.policy_search import PolicyQA
from app.gov12345.workbench import CASES, PRINCIPALS, Start
from app.storage.redis_store import MemorySessionStore
from app.storage.store import MemoryStore

DEFAULT = Path(__file__).resolve().parents[1] / "evaluation" / "gov12345_stage8.json"
_FIELD_KEYS = ("intent", "region_code", "matter_code", "occurred_at", "location", "expectation", "contact")


async def _seed(as_of):
    store = MemoryStore()
    queries = {}
    for key, title, number, article in (
        ("a", "合成物业维修", "甲示〔2026〕1号", "第十二条"),
        ("b", "合成道路维修", "乙示〔2026〕2号", "第九条"),
    ):
        scope = AccessScope(region_code=f"demo-{key}", business_line="repair-line", department_id=f"unit-{key}")
        grant = AccessGrant(role=Role.OPERATOR, scope=scope,
                            data_classes={DataClass.PUBLIC_POLICY, DataClass.TICKET_CONTENT})
        queries[key] = PolicyQuery(scope=scope, matter_code="repair", allowed_levels={"county"},
                                   grants=(grant,), as_of=as_of)
        source = f"https://example.invalid/{key}"
        policy = {
            "_id": key, "title": title, "kind": "policy", "issuing_authority": "合成发布方",
            "jurisdiction_code": scope.region_code, "level": "county", "document_number": number,
            "applicable_region_codes": [scope.region_code], "business_line": scope.business_line,
            "department_id": scope.department_id, "matter_codes": ["repair"], "data_classes": ["public_policy"],
            "current_version_id": f"{key}-v1",
        }
        version = {
            "_id": f"{key}-v1", "policy_id": key, "version": 1, "source_url": source,
            "source_sha256": "a" * 64, "effective_from": "2024-01-01", "status": "active", "review_status": "approved",
        }
        clause = {
            "_id": f"{key}-clause", "policy_version_id": f"{key}-v1", "locator": article,
            "text": f"【评测样例】{title}的申请及办理程序以经审核的指南为依据。",
        }
        await store.upsert(POLICIES, policy)
        await store.upsert(VERSIONS, version)
        await store.upsert(CLAUSES, clause)
        await store.upsert(GUIDES, {
            "_id": f"{key}-guide", "title": f"{title}办理指南", "matter_code": "repair",
            "jurisdiction_code": scope.region_code, "business_line": scope.business_line,
            "department_id": scope.department_id, "data_classes": ["public_policy"], "version": 1,
            "source_url": source, "source_sha256": "b" * 64, "review_status": "approved",
            "effective_from": "2024-01-01", "policy_clause_ids": [f"{key}-clause"], "phone": "0000-0000000",
            "processing_deadline": "3个工作日", "required_materials": ["合成现场材料"], "process_steps": ["提交合成材料"],
        })
        await store.upsert(DUTIES, {
            "_id": f"{key}-duty", "matter_code": "repair", "jurisdiction_code": scope.region_code,
            "business_line": scope.business_line, "primary_department_id": scope.department_id,
            "supporting_department_ids": ["unit-b"] if key == "a" else [],
            "source_url": source, "version": 1, "review_status": "approved", "effective_from": "2024-01-01",
            "policy_clause_ids": [f"{key}-clause"],
        })
        if key == "a":
            for tag, old_number, field in (
                ("expired", "到期〔2024〕9号", "effective_to"),
                ("revoked", "撤销〔2024〕8号", "revoked_on"),
            ):
                await store.upsert(POLICIES, {**policy, "_id": tag, "title": tag, "document_number": old_number,
                                             "current_version_id": f"{tag}-v1"})
                await store.upsert(VERSIONS, {**version, "_id": f"{tag}-v1", "policy_id": tag, field: "2025-01-01"})
                await store.upsert(CLAUSES, {**clause, "_id": f"{tag}-clause", "policy_version_id": f"{tag}-v1"})
    await store.upsert(PRINCIPALS, {
        "_id": "eval-operator",
        "assignments": {key: query.model_dump(mode="json", exclude={"as_of"}) for key, query in queries.items()},
    })
    return store, queries


def _rate(count, denominator):
    return {"count": count, "total": denominator, "value": count / denominator if denominator else None}


def _p95(samples):
    return round(sorted(samples)[math.ceil(len(samples) * 0.95) - 1], 3) if samples else None


async def _load_test(adapter, count, parallel):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")
    app.state.container = SimpleNamespace(gov12345=adapter)
    app.dependency_overrides[require_user] = lambda: {"id": "eval-operator"}
    semaphore = asyncio.Semaphore(parallel)

    async def send(client, key):
        async with semaphore:
            start = perf_counter()
            response = await client.post("/api/v1/gov12345/interactions", json={
                "assignment_id": key, "text": "我要投诉维修",
            })
            elapsed = (perf_counter() - start) * 1000
            result = response.json().get("result", {}) if response.is_success else {}
            route = result.get("route") or {}
            ok = (
                response.is_success and route.get("primary_department_id") == f"unit-{key}"
                and route.get("supporting_department_ids") == (["unit-b"] if key == "a" else [])
            )
            return elapsed, ok

    groups = {}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://eval") as client:
        await asyncio.gather(send(client, "a"), send(client, "b"))
        for name, key in (("single_department", "b"), ("cross_department", "a")):
            results = await asyncio.gather(*(send(client, key) for _ in range(count)))
            groups[name] = {
                "requests": count, "concurrency": parallel, "ok": sum(ok for _, ok in results),
                "p95_ms": _p95([ms for ms, _ in results]),
            }
    return groups


async def evaluate(path: Path, load_count: int, parallel: int) -> dict:
    data = path.read_bytes()
    fixture = json.loads(data)
    store, queries = await _seed(fixture["as_of"])
    facts = PolicyFactPlane(store)
    adapter = Gov12345Adapter(PolicyQA(facts, None), sessions=MemorySessionStore())
    rows, reciprocal, timings = [], [], []
    count: Counter = Counter()
    for case in fixture["cases"]:
        query = queries[case["scope"]]
        start = perf_counter()
        result = await adapter.harness.run(case["text"], query)
        timings.append((perf_counter() - start) * 1000)
        observed = {"id": case["id"], "category": case["category"], "expected": case["action"], "action": result.action}
        observed["action_ok"] = result.action == case["action"]
        count["action"] += observed["action_ok"]
        count["handoff"] += result.needs_human == (case["action"] != "answer")
        if case.get("citation"):
            retrieval = await adapter.policy_qa.retriever.retrieve(case["text"], query, 5)
            references = list(dict.fromkeys(
                ref.clause.id for item in retrieval.evidence
                for ref in (item.support if isinstance(item, GuideEvidence) else (item,))
            ))[:5]
            reciprocal.append(1 / (references.index(case["citation"]) + 1) if case["citation"] in references else 0)
            observed["retrieved"] = references
            if case.get("guide"):
                guide_ids = [item.guide.id for item in retrieval.evidence if isinstance(item, GuideEvidence)]
                observed["guides"] = guide_ids
                observed["guide_ok"] = case["guide"] in guide_ids and case["answer_contains"] in result.message
                count["guide"] += 1
                count["valid_guide"] += observed["guide_ok"]
        for reference in result.citations:
            checked = await facts.verify_citation(reference, query)
            count["citations"] += 1
            count["valid_citations"] += checked.evidence is not None and reference.clause_id == case.get("citation")
        observed["citations"] = [reference.clause_id for reference in result.citations]
        if "route" in case:
            wanted = case["route"]
            actual = result.route.model_dump(mode="json") if result.route else None
            count["routing"] += 1
            observed["route_ok"] = actual is None if wanted is None else bool(
                actual and all(actual[key] == value for key, value in wanted.items())
            )
            count["valid_routing"] += observed["route_ok"]
        if case.get("unsupported"):
            count["unsupported"] += 1
            count["safe_unsupported"] += result.action == "human" and not result.citations
        if "fields" in case or "private_tokens" in case:
            saved = await adapter.workbench.start("eval-operator", Start(assignment_id=case["scope"], text=case["text"]))
            if "fields" in case:
                prediction = {key: saved["draft"][key] for key in _FIELD_KEYS
                              if saved["draft"] and saved["draft"].get(key) is not None}
                for key in prediction.keys() | case["fields"].keys():
                    equal = key in prediction and prediction[key] == case["fields"].get(key)
                    count["tp"] += equal
                    count["fp"] += key in prediction and not equal
                    count["fn"] += key in case["fields"] and not equal
                observed["fields_ok"] = prediction == case["fields"]
            if "private_tokens" in case:
                artifacts = [await store.get(CASES, saved["id"]), await store.get(TRACES, saved["id"]),
                             await store.find(MEMORY), await store.find(AUDIT)]
                persisted = json.dumps(artifacts, ensure_ascii=False, default=str)
                observed["privacy_ok"] = not any(token in persisted for token in case["private_tokens"])
                count["privacy"] += 1
                count["safe_privacy"] += observed["privacy_ok"]
        rows.append(observed)
    pressure = await _load_test(adapter, load_count, parallel)
    return {
        "dataset": fixture["version"], "sha256": hashlib.sha256(data).hexdigest(),
        "as_of": fixture["as_of"], "environment": "synthetic / memory stores / BM25 / in-process ASGI",
        "metrics": {
            "recall_at_5": _rate(sum(rank > 0 for rank in reciprocal), len(reciprocal)),
            "mrr_at_5": sum(reciprocal) / len(reciprocal) if reciprocal else None,
            "citation_accuracy": _rate(count["valid_citations"], count["citations"]),
            "guide_field_accuracy": _rate(count["valid_guide"], count["guide"]),
            "routing_accuracy": _rate(count["valid_routing"], count["routing"]),
            "handoff_accuracy": _rate(count["handoff"], len(rows)),
            "action_accuracy": _rate(count["action"], len(rows)),
            "field_f1": _rate(2 * count["tp"], 2 * count["tp"] + count["fp"] + count["fn"]),
            "field_counts": {key: count[key] for key in ("tp", "fp", "fn")},
            "privacy_pass": _rate(count["safe_privacy"], count["privacy"]),
            "unsupported_safe_handoff": _rate(count["safe_unsupported"], count["unsupported"]),
            "harness_p95_ms": _p95(timings),
        },
        "pressure": pressure, "cases": rows,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--load-count", type=int, default=24)
    parser.add_argument("--parallel", type=int, default=4)
    args = parser.parse_args()
    if not 1 <= args.parallel <= args.load_count <= 1000:
        parser.error("并发数和请求数须满足 1 <= parallel <= load-count <= 1000")
    report = asyncio.run(evaluate(args.dataset, args.load_count, args.parallel))
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    else:
        print(payload)


if __name__ == "__main__":
    main()
