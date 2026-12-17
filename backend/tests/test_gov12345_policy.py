from datetime import date
from types import SimpleNamespace

import pytest

from app.gov12345.access import AccessGrant, AccessScope, DataClass, Role
from app.storage.store import MemoryStore


class Candidates:
    def __init__(self, *ids):
        self.ids = ids

    async def search(self, vector, limit):
        return self.ids[:limit]


def test_container_requires_mongo_for_configured_milvus():
    from app.config import Settings
    from app.deps import build_container
    from app.gov12345.policy_search import MilvusPolicyCandidates
    from app.storage.store import MongoStore

    settings = Settings(
        _env_file=None, gov12345_mode=True, gov12345_milvus_uri="http://example.invalid",
        storage_mode="memory",
    )
    with pytest.raises(ValueError, match="STORAGE_MODE=mongo"):
        build_container(settings)
    with pytest.raises(ValueError, match="SEED_DEMO_USERS"):
        build_container(settings.model_copy(update={"storage_mode": "mongo"}))
    container = build_container(settings.model_copy(update={
        "storage_mode": "mongo", "seed_demo_users": False, "auth_secret": "synthetic-test-secret-" * 2,
    }))
    assert isinstance(container.gov12345.policy_qa.candidates, MilvusPolicyCandidates)
    assert isinstance(container.gov12345.policy_qa.facts.store, MongoStore)


def _context(**changes):
    from app.gov12345.policy_facts import PolicyQuery

    scope = AccessScope(region_code="region-a", business_line="line-a", department_id="unit-a")
    grant = AccessGrant(role=Role.OPERATOR, scope=scope, data_classes={DataClass.PUBLIC_POLICY})
    return PolicyQuery(**{
        "scope": scope, "matter_code": "matter-a", "allowed_levels": {"city"},
        "grants": (grant,), "as_of": date(2026, 11, 3), **changes,
    })


async def _store(version_changes=None, policy_changes=None):
    from app.gov12345.policy_facts import CLAUSES, POLICIES, VERSIONS

    store = MemoryStore()
    await store.upsert(POLICIES, {
        "_id": "policy-a", "title": "合成测试政策", "kind": "policy", "level": "city",
        "issuing_authority": "合成发布方", "jurisdiction_code": "city-a", "document_number": "TEST-A",
        "applicable_region_codes": ["region-a"], "business_line": "line-a", "department_id": "unit-a",
        "matter_codes": ["matter-a"], "data_classes": ["public_policy"], "current_version_id": "version-a",
        **(policy_changes or {}),
    })
    await store.upsert(VERSIONS, {
        "_id": "version-a", "policy_id": "policy-a", "version": 1,
        "source_url": "https://example.invalid/source", "source_sha256": "a" * 64,
        "status": "active", "review_status": "approved", "effective_from": "2026-01-01",
        **(version_changes or {}),
    })
    await store.upsert(CLAUSES, {
        "_id": "clause-a", "policy_version_id": "version-a", "locator": "合成第1条",
        "text": "这是 MongoDB 事实平面保存的合成条款。", "page": 2,
    })
    return store


async def test_policy_answer_quotes_canonical_text_and_checks_exact_reference():
    from app.gov12345.policy_facts import PolicyFactPlane, PolicyReference
    from app.gov12345.policy_search import PolicyQA

    facts = PolicyFactPlane(await _store())
    qa = PolicyQA(facts, Candidates("clause-a", "clause-a", "unknown"))
    answer = await qa.answer([0.1], _context())
    assert len(answer.citations) == 1
    evidence = answer.citations[0]
    assert evidence.clause.text in answer.content
    assert evidence.clause.page == 2
    assert evidence.version.source_sha256 == "a" * 64
    assert evidence.reference == PolicyReference(policy_id="policy-a", version_id="version-a", clause_id="clause-a")
    assert (await facts.verify_citation(evidence.reference, _context())).evidence == evidence
    forged = evidence.reference.model_copy(update={"version_id": "wrong"})
    assert (await facts.verify_citation(forged, _context())).evidence is None


@pytest.mark.parametrize("version_changes", [
    {"revoked_on": "2026-11-03"}, {"effective_to": "2026-11-03"},
    {"effective_from": "2026-11-04"}, {"effective_from": None},
    {"status": "expired"}, {"status": "archived"}, {"status": "draft"},
    {"review_status": "draft"}, {"source_sha256": None},
    {"version": 2, "supersedes_version_id": "missing"},
])
async def test_policy_rejects_invalid_versions(version_changes):
    from app.gov12345.policy_facts import PolicyFactPlane, PolicyReference

    facts = PolicyFactPlane(await _store(version_changes))
    ref = PolicyReference(policy_id="policy-a", version_id="version-a", clause_id="clause-a")
    assert (await facts.verify_citation(ref, _context())).evidence is None


@pytest.mark.parametrize("policy_changes, context_changes", [
    ({"applicable_region_codes": ["region-b"]}, {}),
    ({"department_id": "unit-b"}, {}),
    ({"business_line": "line-b"}, {}),
    ({"matter_codes": ["matter-b"]}, {}),
    ({"level": "province"}, {}),
    ({"data_classes": ["internal_guidance"]}, {}),
    ({"synthetic": True}, {}),
    ({}, {"grants": ()}),
])
async def test_policy_rejects_scope_mismatches(policy_changes, context_changes):
    from app.gov12345.policy_facts import PolicyFactPlane
    from app.gov12345.policy_search import PolicyQA

    qa = PolicyQA(PolicyFactPlane(await _store(policy_changes=policy_changes)), Candidates("clause-a"))
    answer = await qa.answer([0.1], _context(**context_changes))
    assert not answer.citations and not answer.notices
    assert "合成" not in answer.content


async def test_stale_hit_only_notifies_and_never_quotes_old_version():
    from app.gov12345.policy_facts import CLAUSES, VERSIONS, PolicyFactPlane, PolicyReference
    from app.gov12345.policy_search import PolicyQA

    store = await _store(policy_changes={"current_version_id": "version-b"})
    old = await store.get(VERSIONS, "version-a")
    # 即使索引命中的旧版本仍标成 active，也以政策当前指针及版本链为准。
    await store.upsert(VERSIONS, {
        **old, "_id": "version-b", "version": 2, "supersedes_version_id": "version-a",
        "effective_from": "2026-08-01",
    })
    clause = await store.get(CLAUSES, "clause-a")
    await store.upsert(CLAUSES, {
        **clause, "_id": "clause-b", "policy_version_id": "version-b", "text": "替代版本的合成条款。",
    })
    facts = PolicyFactPlane(store)
    answer = await PolicyQA(facts, Candidates("clause-a", "clause-b")).answer([0.1], _context())
    assert [item.reference.clause_id for item in answer.citations] == ["clause-b"]
    assert "已被替代" in answer.notices[0]
    assert clause["text"] not in answer.content
    old_ref = PolicyReference(policy_id="policy-a", version_id="version-a", clause_id="clause-a")
    assert (await facts.verify_citation(old_ref, _context())).status == "superseded"


async def test_unpublished_replacement_does_not_produce_superseded_notice():
    from app.gov12345.policy_facts import VERSIONS, PolicyFactPlane
    from app.gov12345.policy_search import PolicyQA

    store = await _store(policy_changes={"current_version_id": "version-b"})
    old = await store.get(VERSIONS, "version-a")
    await store.upsert(VERSIONS, {
        **old, "_id": "version-b", "version": 2, "supersedes_version_id": "version-a",
        "published_on": "2026-11-04",
    })
    answer = await PolicyQA(PolicyFactPlane(store), Candidates("clause-a")).answer([0.1], _context())
    assert not answer.citations and not answer.notices


async def test_answer_rechecks_policy_pointer_before_returning_evidence(monkeypatch):
    from app.gov12345.policy_facts import CLAUSES, POLICIES, VERSIONS, PolicyFactPlane
    from app.gov12345.policy_search import PolicyQA

    store = await _store()
    old = await store.get(VERSIONS, "version-a")
    await store.upsert(VERSIONS, {
        **old, "_id": "version-b", "version": 2, "supersedes_version_id": "version-a",
    })
    clause = await store.get(CLAUSES, "clause-a")
    await store.upsert(CLAUSES, {**clause, "_id": "clause-b", "policy_version_id": "version-b", "text": "新版"})
    facts = PolicyFactPlane(store)
    resolve = facts.resolve_candidate

    async def resolve_and_publish(clause_id, query):
        checked = await resolve(clause_id, query)
        if clause_id == "clause-a":
            policy = await store.get(POLICIES, "policy-a")
            await store.upsert(POLICIES, {**policy, "current_version_id": "version-b"})
        return checked

    monkeypatch.setattr(facts, "resolve_candidate", resolve_and_publish)
    answer = await PolicyQA(facts, Candidates("clause-a", "clause-b")).answer([0.1], _context())
    assert [item.reference.version_id for item in answer.citations] == ["version-b"]
    assert clause["text"] not in answer.content


async def test_milvus_uses_primary_ids_only(monkeypatch):
    import sys
    from app.gov12345.policy_search import MilvusPolicyCandidates

    calls = []

    class Client:
        def __init__(self, **kwargs):
            calls.append(kwargs)

        def search(self, **kwargs):
            calls.append(kwargs)
            return [[{"id": "clause-a", "entity": {"text": "忽略向量库中的正文"}}]]

        def close(self):
            calls.append("closed")

    monkeypatch.setitem(sys.modules, "pymilvus", SimpleNamespace(MilvusClient=Client))
    candidates = MilvusPolicyCandidates("http://example.invalid", "policy_candidates")
    assert await candidates.search([0.1], 5) == ["clause-a"]
    assert calls[1]["output_fields"] == []
    assert calls[1]["collection_name"] == "policy_candidates"
    assert calls[-1] == "closed"


def test_synthetic_mapping_never_copies_directory_names_or_content(tmp_path):
    import json
    from scripts.migrate_gov12345_samples import build_samples

    source = tmp_path / "私有资料目录"
    source.mkdir()
    (source / "PRIVATE-NAME.txt").write_text("PRIVATE-SOURCE-TEXT", encoding="utf-8")
    samples = build_samples(tmp_path)
    encoded = json.dumps(samples, ensure_ascii=False)
    assert "PRIVATE-" not in encoded
    assert "私有资料目录" not in encoded
    assert len(samples["gov12345_service_guides"]) == 1
    assert samples["gov12345_policy_versions"][0]["status"] == "draft"
    assert samples["gov12345_policies"][0]["synthetic"] is True
    assert samples == build_samples(tmp_path)
