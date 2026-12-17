"""Local 12345 intake and fully isolated MongoDB/Milvus evaluation fixtures."""
import json
import sys
from datetime import date, datetime, timezone
from urllib.parse import urlsplit

from app.auth import AuthService
from app.config import get_settings
from app.gov12345.access import AccessGrant, AccessScope, DataClass, Role
from app.gov12345.policy_facts import CLAUSES, POLICIES, VERSIONS, PolicyFactPlane, PolicyQuery
from app.gov12345.policy_ingest import DRAFTS, PolicyIngest, PolicyManifest
from app.gov12345.policy_search import MilvusPolicyCandidates
from app.llm.embeddings import EmbeddingClient
from app.storage.mongodb import MongoDB
from app.storage.store import build_store
from scripts.hotline120_data import AS_OF, read_rows, require, sha

ARCHIVE = "gov12345_policy_source_archive"
DATASET = "hotline120_v1"
ADMIN = "policy_admin"


def local_settings():
    s = get_settings()
    require(s.gov12345_mode and s.storage_mode == "mongo" and s.mongodb_db == "gov12345"
            and urlsplit(s.mongodb_uri).hostname == "mongodb"
            and urlsplit(s.gov12345_milvus_uri).hostname == "milvus", "local 12345 Compose only")
    return s


def corpus(root):
    items = [PolicyManifest.model_validate(row) for row in read_rows(root / "corpus.jsonl")]
    require(len(items) == len({x.policy.id for x in items}) == 30, "30 unique policies required")
    require(all(x.policy.id.startswith("hl120-") and x.assignment_id == "wuhu-policy"
                and x.version.source_url.host.endswith(".gov.cn") for x in items), "invalid intake scope")
    return items


async def stage(root, frozen):
    settings = local_settings()
    items = corpus(root)
    db = MongoDB(settings)
    try:
        await db.connect()
        store = build_store(db)
        auth = await AuthService(store, settings).authenticate(ADMIN, sys.stdin.readline().rstrip("\r\n"))
        require(auth and auth["id"] == ADMIN, "policy admin authentication required")
        intake = PolicyIngest(store, None, None)
        await intake.authorize_preview(ADMIN, "wuhu-policy")
        before = {c: await store.count(c, {}) for c in (ARCHIVE, DRAFTS, POLICIES)}
        previous = await store.find(ARCHIVE, {})
        for m in items:
            for a in previous:
                same = a.get("source_url") == str(m.version.source_url) or a.get("title") == m.policy.title
                if a["_id"] == m.policy.id:
                    require(a["source_sha256"] == m.version.source_sha256 and a["source_url"] == str(m.version.source_url)
                            and a["dataset"] == DATASET, f"archive conflict {m.policy.id}")
                else:
                    require(not same, f"duplicate of existing archive {m.policy.id} {a['_id']}")
            draft = await store.get(DRAFTS, m.version.id)
            require(not draft or PolicyManifest.model_validate(draft["manifest"]) == m, "intake conflict")
        for m in items:
            archive = {
                "_id": m.policy.id, "dataset": DATASET, "source_id": m.policy.id.split("-")[-1].upper(),
                "assignment_id": m.assignment_id, "source_url": str(m.version.source_url), "title": m.policy.title,
                "source_text": m.source_text, "source_sha256": m.version.source_sha256, "imported_by": ADMIN,
                "imported_at": datetime.now(timezone.utc).isoformat(),
                "verification_status": "pending_independent_review",
                "metadata": {"policy": m.policy.model_dump(mode="json"), "version": m.version.model_dump(mode="json")},
            }
            await store.insert_once(ARCHIVE, archive)
            if not await store.get(DRAFTS, m.version.id):
                await intake.stage(ADMIN, m)
        receipts = []
        for m in items:
            doc = await store.get(ARCHIVE, m.policy.id)
            draft = await store.get(DRAFTS, m.version.id)
            require(sha(doc["source_text"]) == m.version.source_sha256 and
                    PolicyManifest.model_validate(draft["manifest"]) == m, f"readback failed {m.policy.id}")
            receipts.append({"version": m.version.id, "title": m.policy.title, "clauses": len(m.clauses),
                             "source_sha256": m.version.source_sha256, "archive_id": doc["_id"]})
        after = {c: await store.count(c, {}) for c in before}
        result = {"database": db.db.name, "dataset": DATASET, "corpus_sha256": frozen["sha256"]["corpus.jsonl"],
                  "before": before, "after": after, "verified": receipts}
        print(json.dumps({"before": before, "after": after, "verified": len(receipts)}), flush=True)
        return result
    finally:
        await db.close()


def scope():
    access = AccessScope(region_code="wuhu", business_line="policy-consultation", department_id="hotline-center")
    return PolicyQuery(scope=access, matter_code="general-policy", allowed_levels={"national"},
                       grants=(AccessGrant(role=Role.OPERATOR, scope=access,
                                           data_classes={DataClass.PUBLIC_POLICY, DataClass.TICKET_CONTENT}),),
                       as_of=date.fromisoformat(AS_OF))


def fixture(frozen, *, bge=False):
    s = local_settings()
    name = "gov12345_eval_hl120_" + frozen["sha256"]["corpus.jsonl"][:12]
    if bge:
        from scripts.hotline120_bge import CachedBGE
        embeddings = CachedBGE(frozen)
        name += "_bge_" + embeddings.digest[:8]
    else:
        embeddings = EmbeddingClient(s.model_copy(update={
            "embedding_provider": "hash", "embedding_model": "hash", "embedding_dim": 3072,
        }))
    require(name != s.mongodb_db and name != s.gov12345_milvus_collection, "isolation failure")
    db = MongoDB(s.model_copy(update={"mongodb_db": name}))
    index = MilvusPolicyCandidates(s.gov12345_milvus_uri, name, s.gov12345_milvus_token)
    return db, index, embeddings


async def prepare(db, index, embeddings, items):
    """Simulate visible documents only in an isolated benchmark namespace. No review events."""
    require(db.db.name.startswith("gov12345_eval_hl120_") and db.db.name == index.collection, "unsafe fixture")
    store = build_store(db)
    ingest = PolicyIngest(store, index, embeddings)
    await store.upsert("benchmark_metadata", {"_id": DATASET, "fixture_only": True,
                                              "approval_simulated": True, "as_of": AS_OF})
    for m in items:
        version = m.version.model_copy(update={"review_status": "approved", "status": "active"})
        policy = m.policy.model_copy(update={"current_version_id": version.id})
        await ingest._insert_record(VERSIONS, version)
        for clause in m.clauses:
            await ingest._insert_record(CLAUSES, clause)
        await ingest._index(m)
        await ingest._insert_record(POLICIES, policy)
        print("indexed", policy.id, len(m.clauses), flush=True)
    return await check_fixture(db, index, items)


async def check_fixture(db, index, items):
    from pymilvus import MilvusClient

    facts = PolicyFactPlane(build_store(db))
    expected = {c.id: c for m in items for c in m.clauses}
    found = await facts.searchable_clauses(scope())
    require({k: e.clause for k, e in found.items()} == expected, "MongoDB clause mismatch")
    require(not await facts.searchable_guides(scope(), found), "unexpected guides")
    client = MilvusClient(uri=index.uri, token=index.token, timeout=10.0)
    try:
        actual = client.query(collection_name=index.collection, filter="", output_fields=["id"],
                              limit=len(expected) + 1, consistency_level="Strong")
        require({row["id"] for row in actual} == set(expected), "Milvus ID mismatch")
    finally:
        client.close()
    proof = {"mongo_database": db.db.name, "milvus_collection": index.collection,
             "policies": await facts.store.count(POLICIES, {}), "versions": await facts.store.count(VERSIONS, {}),
             "visible_clauses": len(found), "vector_ids": len(actual), "approval_simulated": True}
    print(json.dumps(proof), flush=True)
    return proof
