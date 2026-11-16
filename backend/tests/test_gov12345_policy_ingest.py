import hashlib
import sys
from datetime import date
from types import SimpleNamespace

import pytest

from app.gov12345.access import AccessScope
from app.gov12345.policy_facts import PolicyFactPlane, PolicyQuery, PolicyReference
from app.storage.store import MemoryStore


SCOPE = AccessScope(region_code="region-a", business_line="line-a", department_id="unit-a")
TEXT = "用于测试的示例办事说明。"


class Index:
    ids = ()
    fail = False

    async def upsert_clauses(self, rows):
        self.ids = tuple(id_ for id_, _ in rows)
        if self.fail:
            raise RuntimeError("index unavailable")


class Embeddings:
    async def embed(self, texts):
        return [[0.5, 0.5] for _ in texts]


async def make_ingress():
    from app.gov12345.policy_ingest import PolicyIngest

    store = MemoryStore()
    for id_, role in (("editor", "administrator"), ("reviewer", "team_lead"), ("citizen", "operator")):
        await store.insert_once("gov12345_principals", {
            "_id": id_, "assignments": {"matter-a": {
                "scope": SCOPE.model_dump(), "matter_code": "matter-a", "allowed_levels": ["city"],
                "grants": [{"scope": SCOPE.model_dump(), "role": role, "data_classes": ["public_policy"]}],
            }},
        })
    index = Index()
    return store, index, PolicyIngest(store, index, Embeddings())


def source(seq=1, *, suffix="", quote=TEXT):
    raw = TEXT + suffix
    return {
        "assignment_id": "matter-a", "source_text": raw,
        "policy": {
            "id": "policy-a", "title": "测试办事说明", "kind": "policy", "issuing_authority": "测试机构",
            "level": "city", "jurisdiction_code": "region-a", "applicable_region_codes": ["region-a"],
            "business_line": "line-a", "department_id": "unit-a", "matter_codes": ["matter-a"],
            "data_classes": ["public_policy"],
        },
        "version": {
            "id": f"v{seq}{suffix}", "policy_id": "policy-a", "version": seq,
            "source_url": "https://example.invalid/document",
            "source_sha256": hashlib.sha256(raw.encode()).hexdigest(),
            "published_on": "2024-01-01", "effective_from": "2024-01-01",
            **({"supersedes_version_id": "v1"} if seq > 1 else {}),
        },
        "clauses": [{
            "id": f"clause{seq}{suffix}", "policy_version_id": f"v{seq}{suffix}", "locator": "第一条", "text": quote,
        }],
    }


def read_context():
    return PolicyQuery(
        scope=SCOPE, matter_code="matter-a", allowed_levels={"city"}, as_of=date(2025, 1, 1),
        grants=[{"scope": SCOPE, "role": "operator", "data_classes": ["public_policy"]}],
    )


async def test_staged_and_approved_clauses_are_invisible_until_index_is_written():
    from app.gov12345.policy_ingest import IngestError, PolicyManifest

    store, index, ingress = await make_ingress()
    facts = PolicyFactPlane(store)
    await ingress.stage("editor", PolicyManifest.model_validate(source()))
    await ingress.review("reviewer", "v1", "matter-a", approve=True, verified_official_source=True)
    assert not await facts.searchable_clauses(read_context())

    index.fail = True
    with pytest.raises(IngestError) as raised:
        await ingress.publish("editor", "v1", "matter-a")
    assert raised.value.status == 503
    assert not await facts.searchable_clauses(read_context())
    assert (await facts.resolve_candidate("clause1", read_context())).status == "unavailable"

    index.fail = False
    await ingress.publish("editor", "v1", "matter-a")
    await ingress.publish("editor", "v1", "matter-a")
    assert index.ids == ("clause1",)
    evidence = (await facts.verify_citation(
        PolicyReference(policy_id="policy-a", version_id="v1", clause_id="clause1"), read_context(),
    )).evidence
    assert evidence.clause.text == TEXT
    assert evidence.version.source_sha256 == source()["version"]["source_sha256"]


async def test_unauthorized_review_wrong_scope_and_nonliteral_source_are_rejected():
    from app.gov12345.policy_ingest import IngestError, PolicyManifest
    from pydantic import ValidationError

    _, _, ingress = await make_ingress()
    with pytest.raises(ValidationError):
        PolicyManifest.model_validate(source(quote="模型改写的句子。"))
    raw = source()
    raw["policy"]["applicable_region_codes"] = ["region-a", "foreign-region"]
    with pytest.raises(IngestError) as raised:
        await ingress.stage("editor", PolicyManifest.model_validate(raw))
    assert raised.value.status == 403
    await ingress.stage("editor", PolicyManifest.model_validate(source()))
    with pytest.raises(IngestError) as raised:
        await ingress.review("citizen", "v1", "matter-a", approve=True)
    assert raised.value.status == 403
    with pytest.raises(IngestError) as raised:
        await ingress.review("reviewer", "v1", "matter-a", approve=True)
    assert raised.value.status == 422
    with pytest.raises(IngestError) as raised:
        await ingress.publish("editor", "v1", "matter-a")
    assert raised.value.status == 409


def test_local_preparer_hashes_the_source_snapshot(tmp_path):
    from scripts.prepare_gov12345_policy import prepare_manifest

    document = tmp_path / "test-package.txt"
    document.write_text(TEXT, encoding="utf-8")
    metadata = source()
    metadata.pop("source_text")
    metadata["version"].pop("source_sha256")
    manifest = prepare_manifest(document, metadata)
    assert manifest.source_text == TEXT
    assert manifest.version.source_sha256 == hashlib.sha256(TEXT.encode()).hexdigest()


async def test_milvus_writer_uses_only_clause_ids_and_vectors(monkeypatch):
    from app.gov12345.policy_search import MilvusPolicyCandidates

    written = []

    class Client:
        def __init__(self, **_):
            pass

        def has_collection(self, **_):
            return True

        def describe_collection(self, **_):
            return {
                "auto_id": False, "enable_dynamic_field": False,
                "fields": [
                    {"name": "id", "is_primary": True, "type": 21, "params": {"max_length": 256}},
                    {"name": "vector", "type": 101, "params": {"dim": 2}},
                ],
            }

        def list_indexes(self, **_):
            return ["vector"]

        def describe_index(self, **_):
            return {"metric_type": "COSINE"}

        def load_collection(self, **_):
            pass

        def upsert(self, *, data, **_):
            written.extend(data)
            return {"upsert_count": len(data)}

        def close(self):
            pass

    pymilvus = SimpleNamespace(MilvusClient=Client, DataType=SimpleNamespace(VARCHAR=21, FLOAT_VECTOR=101))
    monkeypatch.setitem(sys.modules, "pymilvus", pymilvus)
    writer = MilvusPolicyCandidates("http://test.invalid", "gov12345_policy_candidates")
    await writer.upsert_clauses([("clause-a", [0.1, 0.9])])
    assert written == [{"id": "clause-a", "vector": [0.1, 0.9]}]
    with pytest.raises(ValueError):
        await writer.upsert_clauses([("bad-dimension", [0.1, 0.2, 0.3])])
    assert len(written) == 1


async def test_failed_replacement_leaves_previous_version_citable_and_stale_branch_cannot_publish():
    from app.gov12345.policy_ingest import IngestError, PolicyManifest

    store, index, ingress = await make_ingress()
    facts = PolicyFactPlane(store)
    for payload in (source(), source(2), source(2, suffix="甲")):
        manifest = PolicyManifest.model_validate(payload)
        await ingress.stage("editor", manifest)
        await ingress.review(
            "reviewer", manifest.version.id, "matter-a", approve=True, verified_official_source=True,
        )
    await ingress.publish("editor", "v1", "matter-a")
    index.fail = True
    with pytest.raises(IngestError):
        await ingress.publish("editor", "v2", "matter-a")
    assert set(await facts.searchable_clauses(read_context())) == {"clause1"}

    index.fail = False
    await ingress.publish("editor", "v2", "matter-a")
    assert (await facts.resolve_candidate("clause1", read_context())).status == "superseded"
    assert (await store.get("gov12345_policy_versions", "v1"))["status"] == "superseded"
    assert set(await facts.searchable_clauses(read_context())) == {"clause2"}
    with pytest.raises(IngestError) as raised:
        await ingress.publish("editor", "v2甲", "matter-a")
    assert raised.value.status == 409
