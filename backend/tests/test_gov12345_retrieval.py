"""受控政务检索评测，所有正文、电话、地域和文号均为合成测试值。"""

from datetime import date

import pytest

from app.gov12345.access import AccessGrant, AccessScope, DataClass, Role
from app.gov12345.policy_facts import CLAUSES, GUIDES, POLICIES, VERSIONS, PolicyFactPlane, PolicyQuery
from app.gov12345.policy_search import PolicyQA
from app.storage.store import MemoryStore


class VectorLane:
    def __init__(self):
        self.calls = []

    async def search(self, vector, limit):
        self.calls.append(vector)
        return ["foreign-clause", "other-dept-clause", "expired-clause", "noise-clause"][:limit]

    async def search_scored(self, vector, limit):
        return [(id_, 0.1 if vector == [0.0] else 0.8) for id_ in await self.search(vector, limit)]


class Embedder:
    async def embed(self, texts):
        return [[0.0 if text == "xyz-unrelated" else float(i + 1)] for i, text in enumerate(texts)]


@pytest.fixture
def context():
    scope = AccessScope(region_code="demo-county", business_line="housing", department_id="housing-unit")
    return PolicyQuery(
        scope=scope, matter_code="repair", allowed_levels={"city", "county"},
        grants=(AccessGrant(role=Role.OPERATOR, scope=scope, data_classes={DataClass.PUBLIC_POLICY}),),
        as_of=date(2026, 11, 3),
    )


@pytest.fixture
async def corpus(context):
    store = MemoryStore()
    clauses = [
        ("target", "示例住〔2026〕12号", "第十二条", "合成物业维修政策规定公共部位可申请维修。", {}),
        ("noise", "示例住〔2026〕13号", "第十三条", "合成停车说明用于检索排序测试。", {}),
        ("foreign", "异地〔2026〕9号", "第九条", "异地独有材料和电话。", {"applicable_region_codes": ["other-county"]}),
        ("other-dept", "异部〔2026〕8号", "第八条", "异部独有材料。", {"department_id": "other-unit"}),
        ("expired", "到期〔2025〕7号", "第七条", "历史时限为9个工作日。", {}),
        ("higher", "超层〔2026〕6号", "第六条", "不在授权层级。", {"level": "national"}),
    ]
    for key, number, article, text, override in clauses:
        await store.upsert(POLICIES, {
            "_id": key, "title": "合成物业维修" if key == "target" else f"合成{key}",
            "kind": "policy", "issuing_authority": "测试发布机构",
            "jurisdiction_code": "demo-county", "level": "county", "document_number": number,
            "applicable_region_codes": ["demo-county"], "business_line": "housing", "department_id": "housing-unit",
            "matter_codes": ["repair"], "data_classes": ["public_policy"], "current_version_id": f"{key}-v1",
            **override,
        })
        await store.upsert(VERSIONS, {
            "_id": f"{key}-v1", "policy_id": key, "version": 1, "source_url": "https://example.invalid/policy",
            "source_sha256": "a" * 64, "effective_from": "2025-01-01",
            "effective_to": "2026-11-03" if key == "expired" else None,
            "status": "active", "review_status": "approved",
        })
        await store.upsert(CLAUSES, {
            "_id": f"{key}-clause", "policy_version_id": f"{key}-v1", "locator": article, "text": text,
        })
    guide = {
        "_id": "guide-a", "title": "合成维修办理指南", "matter_code": "repair",
        "jurisdiction_code": "demo-county", "business_line": "housing", "department_id": "housing-unit",
        "data_classes": ["public_policy"], "version": 1, "source_url": "https://example.invalid/guide",
        "source_sha256": "b" * 64, "review_status": "approved", "effective_from": "2026-01-01",
        "policy_clause_ids": ["target-clause"], "phone": "0000-0000001", "processing_deadline": "3个工作日",
        "required_materials": ["合成现场照片"], "applicable_audiences": ["居民"],
        "process_steps": ["填写合成维修申请"],
    }
    await store.upsert(GUIDES, guide)
    await store.upsert(GUIDES, {**guide, "_id": "foreign-guide", "jurisdiction_code": "other-county",
                               "phone": "0000-0000002"})
    await store.upsert("gov12345_glossary", {
        "_id": "demo-repair", "region_code": "demo-county", "business_line": "housing",
        "department_id": "housing-unit", "matter_code": "repair",
        "canonical": "物业维修", "aliases": ["小区修缮"],
    })
    return store


@pytest.mark.parametrize("text, expected", [
    pytest.param("小区修缮有什么政策", "target-clause", id="policy-glossary"),
    pytest.param("维修办理指南", "guide-a", id="guide"),
    pytest.param("示例住[２０２６]１２号", "target-clause", id="document-number"),
    pytest.param("第12条", "target-clause", id="article-number"),
    pytest.param("咨询电话 ００００ ００００００１", "guide-a", id="phone"),
    pytest.param("是不是 3 工作日", "guide-a", id="deadline"),
    pytest.param("是不是三个工作日", "guide-a", id="deadline-chinese"),
    pytest.param("要交哪些资料，合成现场照片", "guide-a", id="materials"),
    pytest.param("异地[2026]9号", None, id="cross-region"),
    pytest.param("异部[2026]8号", None, id="cross-department"),
    pytest.param("到期[2025]7号", None, id="expired"),
    pytest.param("超层[2026]6号", None, id="policy-level"),
    pytest.param("0000-0000002", None, id="cross-region-guide"),
    pytest.param("示例住[2026]99号", None, id="unknown-identifier"),
    pytest.param("xyz-semantic", "noise-clause", id="vector-only"),
    pytest.param("xyz-unrelated", None, id="low-similarity"),
])
async def test_frozen_retrieval_cases(corpus, context, text, expected):
    vectors = VectorLane()
    qa = PolicyQA(PolicyFactPlane(corpus), vectors, embeddings=Embedder())
    result = await qa.answer_query(text, context, limit=1)
    ids = [row.guide.id for row in result.guides] or [row.reference.clause_id for row in result.citations]
    assert ids == ([expected] if expected else [])
    assert vectors.calls
    assert {item.reference.clause_id for item in result.citations} <= {"target-clause", "noise-clause"}
    for guide in result.guides:
        assert guide.support[0].reference.clause_id == "target-clause"


def test_rewriter_entities_do_not_change_trusted_query(context):
    from app.gov12345.query_rewriter import rewrite_query

    text = "示例县住建条线，居民2026年物业维修办理，示例住〔2026〕12号政策解读"
    rewritten = rewrite_query(text, context)
    assert rewritten.context is context
    assert rewritten.queries[0] == text
    entities = rewritten.entities
    assert entities.region and entities.business_line and entities.matter
    assert entities.audience and entities.time and entities.policy_type and entities.document_number
    assert entities.scenario


def test_exact_normalization_distinguishes_dates_and_short_service_numbers():
    from app.gov12345.query_rewriter import exact_tokens

    assert exact_tokens("2026年11月3日的政策") == frozenset()
    assert exact_tokens("联系电话12345") == {"phone:12345"}
    assert exact_tokens("是否三个工作日") == {"deadline:3工作日"}
    assert exact_tokens("示例住〔2026〕12345号") == {"doc:示例住[2026]12345号"}


@pytest.mark.parametrize("changes", [
    {"level": "city"},
    {"jurisdiction_code": "demo-county"},
    {"effective_from": date(2026, 1, 1)},
    {"matter_codes": frozenset({"repair"})},
])
async def test_reranking_uses_governance_signals(corpus, context, changes):
    from app.gov12345.policy_retrieval import Candidate, PolicyReranker
    from app.gov12345.query_rewriter import rewrite_query

    item = (await PolicyFactPlane(corpus).searchable_clauses(context))["target-clause"]
    baseline = item.model_copy(update={"policy": item.policy.model_copy(update={
        "jurisdiction_code": "demo-city", "matter_codes": frozenset({"repair", "other"}),
    })})
    if "effective_from" in changes:
        preferred = baseline.model_copy(update={"version": baseline.version.model_copy(update=changes)})
    else:
        preferred = baseline.model_copy(update={"policy": baseline.policy.model_copy(update=changes)})
    candidates = {"a-baseline": Candidate(baseline, "公共维修"), "z-preferred": Candidate(preferred, "公共维修")}
    scores = dict.fromkeys(candidates, 0.02)
    assert PolicyReranker().rank(rewrite_query("维修", context), candidates, scores)[0] == "z-preferred"


async def test_overlapping_guide_versions_do_not_return_old_phone(corpus, context):
    old = await corpus.get(GUIDES, "guide-a")
    await corpus.upsert(GUIDES, {
        **old, "_id": "guide-b", "version": 2, "phone": "0000-0000003",
    })
    qa = PolicyQA(PolicyFactPlane(corpus), None)
    assert not (await qa.answer_query("0000-0000001", context)).guides
    current = await qa.answer_query("0000-0000003", context)
    assert [item.guide.id for item in current.guides] == ["guide-b"]


async def test_clause_deleted_during_vector_lookup_is_not_returned(corpus, context):
    class DeletesClause(VectorLane):
        async def search(self, vector, limit):
            await corpus.delete(CLAUSES, "target-clause")
            return await super().search(vector, limit)

    qa = PolicyQA(PolicyFactPlane(corpus), DeletesClause(), embeddings=Embedder())
    result = await qa.answer_query("示例住〔2026〕12号", context)
    assert not result.citations


async def test_natural_language_scope_is_disclosed_without_expanding_grants(corpus, context):
    qa = PolicyQA(PolicyFactPlane(corpus), VectorLane(), embeddings=Embedder())
    result = await qa.answer_query("其他市物业维修的政策", context)
    assert any(context.scope.region_code in notice for notice in result.notices)
    assert all(item.policy.department_id == context.scope.department_id for item in result.citations)


async def test_glossary_expansion_uses_only_trusted_scope(corpus, context):
    from app.gov12345.query_rewriter import GLOSSARY

    allowed = await corpus.get(GLOSSARY, "demo-repair")
    await corpus.upsert(GLOSSARY, {
        **allowed, "_id": "foreign-term", "region_code": "other-county", "canonical": "外地专用表达",
    })
    await corpus.upsert(GLOSSARY, {
        **allowed, "_id": "other-unit-term", "department_id": "other-unit", "canonical": "异部专用表达",
    })

    class CapturesQueries(Embedder):
        async def embed(self, texts):
            self.texts = texts
            return await super().embed(texts)

    embedder = CapturesQueries()
    qa = PolicyQA(PolicyFactPlane(corpus), VectorLane(), embeddings=embedder)
    await qa.answer_query("小区修缮", context)
    assert embedder.texts[0] == "小区修缮"
    assert any("物业维修" in text for text in embedder.texts[1:])
    assert all("专用表达" not in text for text in embedder.texts)


async def test_milvus_scored_search_requests_cosine_and_ignores_payload(monkeypatch):
    import sys
    from types import SimpleNamespace
    from app.gov12345.policy_search import MilvusPolicyCandidates

    class Client:
        def __init__(self, **kwargs):
            pass

        def search(self, **kwargs):
            assert kwargs["search_params"]["metric_type"] == "COSINE"
            assert kwargs["output_fields"] == []
            return [[{"id": "target-clause", "distance": 0.8, "entity": {"text": "untrusted"}}]]

        def close(self):
            pass

    monkeypatch.setitem(sys.modules, "pymilvus", SimpleNamespace(MilvusClient=Client))
    candidates = MilvusPolicyCandidates("http://example.invalid", "policy_candidates")
    assert await candidates.search_scored([0.1], 10) == [("target-clause", 0.8)]
