"""政务 BM25 / Milvus 召回、RRF 融合及本地重排。"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Optional, Protocol, Union

from app.retrieval.bm25 import BM25Index
from app.retrieval.hybrid import RRF_K

from .policy_facts import GuideEvidence, PolicyEvidence, PolicyFactPlane, PolicyQuery
from .query_rewriter import GLOSSARY, RewrittenQuery, exact_tokens, gov_tokens, normalize, rewrite_query


class ClauseCandidates(Protocol):
    async def search(self, vector: list[float], limit: int) -> Sequence[str]: ...


class QueryEmbeddings(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


Evidence = Union[PolicyEvidence, GuideEvidence]
_AUTHORITY = {"street": 1, "county": 2, "city": 3, "province": 4, "national": 5}
_MIN_COSINE = 0.55


def guide_text(evidence: GuideEvidence) -> str:
    guide = evidence.guide
    sections = [guide.title]
    for label, value in (
        ("适用对象", "、".join(guide.applicable_audiences)),
        ("材料", "、".join(guide.required_materials)),
        ("时限", guide.processing_deadline),
        ("地点", guide.location),
        ("电话", guide.phone),
        ("流程", "；".join(guide.process_steps)),
        ("常见问题", "\n".join(f"{item.question} {item.answer}" for item in guide.faqs)),
    ):
        if value:
            sections.append(f"{label} {value}")
    return "\n".join(sections)


@dataclass(frozen=True)
class Candidate:
    evidence: Evidence
    text: str


@dataclass(frozen=True)
class RetrievalResult:
    evidence: tuple[Evidence, ...]
    superseded: bool = False
    notices: tuple[str, ...] = ()


class PolicyReranker:
    def rank(self, rewritten: RewrittenQuery, candidates: dict[str, Candidate], scores: dict[str, float]) -> list[str]:
        query = rewritten.context
        terms = set(gov_tokens(" ".join(rewritten.queries)))
        entities = rewritten.entities
        wants_guide = bool(entities.fields) or "指南" in rewritten.queries[0]
        ranked = []
        for key, score in scores.items():
            candidate = candidates[key]
            if not rewritten.exact <= exact_tokens(candidate.text):
                continue
            item = candidate.evidence
            is_guide = isinstance(item, GuideEvidence)
            policy = item.support[0].policy if is_guide else item.policy
            start = item.guide.effective_from if is_guide else item.version.effective_from
            age = max(0, (query.as_of - start).days)
            overlap = len(terms & set(gov_tokens(candidate.text))) / max(1, len(terms))
            locality = policy.jurisdiction_code == query.scope.region_code
            specificity = 1 / len(policy.matter_codes)
            entity_match = any(term in normalize(candidate.text) for term in entities.matter)
            rank_score = (
                score * 15 + overlap * 0.45 + 0.02 * _AUTHORITY[policy.level]
                + 0.06 / (1 + age / 365) + 0.08 * locality + 0.06 * specificity
                + 0.1 * entity_match + 0.3 * (is_guide and wants_guide)
                + 0.15 * (not is_guide and bool(entities.policy_type) and not wants_guide)
            )
            ranked.append((key, rank_score))
        return [key for key, _ in sorted(ranked, key=lambda item: (-item[1], item[0]))]


class PolicyRetriever:
    def __init__(
        self, facts: PolicyFactPlane, vector: Optional[ClauseCandidates], embeddings: Optional[QueryEmbeddings],
    ) -> None:
        self.facts = facts
        self.vector = vector
        self.embeddings = embeddings
        self.reranker = PolicyReranker()

    async def prepare(self, text: str, query: PolicyQuery) -> RewrittenQuery:
        if not text.strip() or len(text) > 2000:
            raise ValueError("查询须为 1 至 2000 字符")
        glossary = await self.facts.store.find(GLOSSARY, {
            **query.scope.model_dump(), "matter_code": query.matter_code,
        }, limit=50)
        return rewrite_query(text, query, tuple(glossary))

    async def retrieve(
        self, text: str, query: PolicyQuery, limit: int, *, rewritten: Optional[RewrittenQuery] = None,
    ) -> RetrievalResult:
        if not 1 <= limit <= 100:
            raise ValueError("结果条数须在 1 到 100 之间")
        rewritten = rewritten or await self.prepare(text, query)
        if rewritten.context is not query or rewritten.queries[0] != text:
            raise ValueError("改写必须使用原始查询与可信范围")
        clauses = await self.facts.searchable_clauses(query)
        guides = await self.facts.searchable_guides(query, clauses)
        candidates = {
            f"clause:{id_}": Candidate(item, "\n".join(filter(None, (
                item.policy.title, item.policy.document_number, item.clause.locator,
                f"第{item.clause.article_number}条" if item.clause.article_number else None,
                *item.clause.section_path, item.clause.text,
            )))) for id_, item in clauses.items()
        }
        candidates.update({f"guide:{item.guide.id}": Candidate(item, guide_text(item)) for item in guides})

        index = BM25Index(tokenizer=gov_tokens)
        index.index([
            {"_id": key, "content": item.text} for key, item in candidates.items()
            if not rewritten.exact or rewritten.exact <= exact_tokens(item.text)
        ])
        window = max(20, limit * 2)
        bm25: dict[str, int] = {}
        for variant in rewritten.queries:
            self._keep_best(bm25, [hit["id"] for hit in index.search(variant, top_k=window)])

        vector: dict[str, int] = {}
        checked: dict[str, Optional[str]] = {}
        superseded = False
        notices: list[str] = []
        if rewritten.entities.region or rewritten.entities.business_line:
            notices.append(f"本次仅核验授权地域 {query.scope.region_code}、部门 {query.scope.department_id} 的资料。")
        if self.vector is not None and self.embeddings is not None:
            search_scored = getattr(self.vector, "search_scored", None)
            for embedding in await self.embeddings.embed(list(rewritten.queries)):
                valid: list[str] = []
                hits = await search_scored(embedding, window) if search_scored else [
                    (id_, None) for id_ in await self.vector.search(embedding, window)
                ]
                for id_, similarity in hits:
                    if id_ not in checked:
                        check = await self.facts.resolve_candidate(id_, rewritten.context)
                        superseded |= check.status == "superseded"
                        checked[id_] = f"clause:{id_}" if check.evidence and check.evidence == clauses.get(id_) else None
                    key = checked[id_]
                    if key is not None and key not in valid and (
                        key in bm25 or (isinstance(similarity, (int, float)) and _MIN_COSINE <= similarity <= 1)
                    ):
                        valid.append(key)
                self._keep_best(vector, valid)
        else:
            notices.append("未配置语义候选库，当前仅使用词法检索。")

        fused: dict[str, float] = {}
        for lane in (bm25, vector):
            for key, rank in lane.items():
                fused[key] = fused.get(key, 0.0) + 1 / (RRF_K + rank + 1)
        ranked = self.reranker.rank(rewritten, candidates, fused)
        # 先保留可回填的政策证据，再校验指南原记录及其全部关联条款。
        supporting = {
            item.reference.clause_id: item
            for key in ranked for item in self._support(candidates[key].evidence)
        }
        confirmed = {
            item.reference.clause_id: item for item in await self.facts.confirm_evidence(list(supporting.values()))
        }
        current_guides = (
            {item.guide.id: item for item in await self.facts.searchable_guides(query, confirmed)}
            if any(isinstance(candidates[key].evidence, GuideEvidence) for key in ranked) else {}
        )
        results: list[Evidence] = []
        for key in ranked:
            item = candidates[key].evidence
            if not all(ref.reference.clause_id in confirmed for ref in self._support(item)):
                continue
            if isinstance(item, GuideEvidence) and current_guides.get(item.guide.id) != item:
                continue
            results.append(item)
            if len(results) == limit:
                break
        return RetrievalResult(tuple(results), superseded, tuple(notices))

    @staticmethod
    def _support(item: Evidence) -> tuple[PolicyEvidence, ...]:
        return item.support if isinstance(item, GuideEvidence) else (item,)

    @staticmethod
    def _keep_best(ranks: dict[str, int], ids: list[str]) -> None:
        for rank, id_ in enumerate(ids):
            ranks[id_] = min(rank, ranks.get(id_, rank))
