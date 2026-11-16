"""仅召回条款 ID，使用事实平面生成可追溯的摘录答复。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Optional

from pydantic import BaseModel

from .policy_facts import GuideEvidence, PolicyEvidence, PolicyFactPlane, PolicyQuery
from .policy_retrieval import ClauseCandidates, PolicyRetriever, QueryEmbeddings, RetrievalResult, guide_text


class MilvusPolicyCandidates:
    def __init__(self, uri: str, collection: str, token: str = "") -> None:
        self.uri = uri
        self.collection = collection
        self.token = token

    async def search(self, vector: list[float], limit: int) -> list[str]:
        return [id_ for id_, _ in await asyncio.to_thread(self._search, vector, limit)]

    async def search_scored(self, vector: list[float], limit: int) -> list[tuple[str, Optional[float]]]:
        return await asyncio.to_thread(self._search, vector, limit, cosine=True)

    async def upsert_clauses(self, rows: Sequence[tuple[str, list[float]]]) -> None:
        await asyncio.to_thread(self._upsert_clauses, rows)

    def _upsert_clauses(self, rows: Sequence[tuple[str, list[float]]]) -> None:
        from pymilvus import DataType, MilvusClient

        if not rows or not self.collection.startswith("gov12345_"):
            raise ValueError("政务条款索引须使用独立的 gov12345_ 集合")
        dimension = len(rows[0][1])
        if dimension <= 1 or any(len(vector) != dimension for _, vector in rows):
            raise ValueError("政策向量维度不一致")

        client = MilvusClient(uri=self.uri, token=self.token, timeout=10.0)
        try:
            if not client.has_collection(collection_name=self.collection, timeout=5.0):
                try:
                    client.create_collection(
                        collection_name=self.collection, dimension=dimension, id_type="string",
                        max_length=256, auto_id=False, enable_dynamic_field=False,
                        metric_type="COSINE", consistency_level="Strong", timeout=30.0,
                    )
                except Exception:
                    # A concurrent publisher may have created the collection. Verify it below.
                    if not client.has_collection(collection_name=self.collection, timeout=5.0):
                        raise
            schema = client.describe_collection(collection_name=self.collection, timeout=5.0)
            fields = {field["name"]: field for field in schema["fields"]}
            identifier, embedding = fields.get("id", {}), fields.get("vector", {})
            if (
                set(fields) != {"id", "vector"} or schema["auto_id"] or schema["enable_dynamic_field"]
                or not identifier.get("is_primary") or identifier.get("type") != DataType.VARCHAR
                or int(identifier["params"]["max_length"]) < max(len(id_.encode("utf-8")) for id_, _ in rows)
                or embedding.get("type") != DataType.FLOAT_VECTOR
                or int(embedding["params"]["dim"]) != dimension
            ):
                raise ValueError("政务向量集合的主键或向量结构不兼容")
            self._ensure_cosine_index(client)
            client.load_collection(collection_name=self.collection, timeout=30.0)
            result = client.upsert(
                collection_name=self.collection,
                data=[{"id": id_, "vector": vector} for id_, vector in rows],
                timeout=10.0,
            )
            if result.get("upsert_count") != len(rows):
                raise RuntimeError("政务向量索引未确认全部条款")
        finally:
            client.close()

    def _ensure_cosine_index(self, client) -> None:
        indexes = client.list_indexes(collection_name=self.collection, field_name="vector", timeout=5.0)
        if not indexes:
            params = client.prepare_index_params()
            params.add_index(field_name="vector", metric_type="COSINE", index_type="AUTOINDEX")
            try:
                client.create_index(collection_name=self.collection, index_params=params, timeout=30.0)
            except Exception:
                if not client.list_indexes(collection_name=self.collection, field_name="vector", timeout=5.0):
                    raise
            indexes = client.list_indexes(collection_name=self.collection, field_name="vector", timeout=5.0)
        if not indexes or not all(
            client.describe_index(collection_name=self.collection, index_name=name, timeout=5.0).get("metric_type")
            == "COSINE" for name in indexes
        ):
            raise ValueError("政务向量集合须使用 COSINE 索引")

    def _search(self, vector: list[float], limit: int, *, cosine: bool = False) -> list[tuple[str, Optional[float]]]:
        from pymilvus import MilvusClient

        client = MilvusClient(uri=self.uri, token=self.token, timeout=5.0)
        try:
            hits = client.search(
                collection_name=self.collection, data=[vector], limit=limit,
                output_fields=[], timeout=5.0,
                **({"search_params": {"metric_type": "COSINE"}, "consistency_level": "Strong"} if cosine else {}),
            )
            return [
                (hit["id"], hit.get("distance")) for hit in hits[0] if isinstance(hit.get("id"), str)
            ] if hits else []
        finally:
            client.close()


class PolicyAnswer(BaseModel):
    content: str
    citations: tuple[PolicyEvidence, ...] = ()
    notices: tuple[str, ...] = ()
    guides: tuple[GuideEvidence, ...] = ()


class PolicyQA:
    def __init__(
        self, facts: PolicyFactPlane, candidates: Optional[ClauseCandidates],
        *, embeddings: Optional[QueryEmbeddings] = None,
    ) -> None:
        self.facts = facts
        self.candidates = candidates
        self.retriever = PolicyRetriever(facts, candidates, embeddings)

    async def answer_query(self, text: str, query: PolicyQuery, limit: int = 5) -> PolicyAnswer:
        return self.answer_retrieval(await self.retriever.retrieve(text, query, limit))

    def answer_retrieval(self, result: RetrievalResult) -> PolicyAnswer:
        guides = tuple(item for item in result.evidence if isinstance(item, GuideEvidence))
        citations: dict[str, PolicyEvidence] = {}
        for item in result.evidence:
            for citation in item.support if isinstance(item, GuideEvidence) else (item,):
                citations[citation.reference.clause_id] = citation
        notices = list(result.notices)
        if result.superseded:
            notices.append("命中的旧政策版本已被替代，请核对当前版本。")
        return self._format_answer(tuple(citations.values()), notices, guides)

    async def answer(self, vector: list[float], query: PolicyQuery, limit: int = 10) -> PolicyAnswer:
        if self.candidates is None:
            raise RuntimeError("政务政策候选库未配置")
        if not 1 <= limit <= 100:
            raise ValueError("候选条数必须在 1 到 100 之间")

        citations: list[PolicyEvidence] = []
        has_superseded = False
        for clause_id in dict.fromkeys(await self.candidates.search(vector, limit)):
            check = await self.facts.resolve_candidate(clause_id, query)
            if check.status == "superseded":
                has_superseded = True
            if check.evidence is not None:
                citations.append(check.evidence)

        confirmed = await self.facts.confirm_evidence(citations)
        notices: list[str] = []
        if has_superseded:
            notices.append("命中的旧政策版本已被替代，请核对当前版本。")
        if len(confirmed) != len(citations):
            notices.append("查询期间政策记录发生变更，已省略变更前的条款。")
        return self._format_answer(confirmed, notices)

    @staticmethod
    def _format_answer(
        citations: tuple[PolicyEvidence, ...], notices: list[str], guides: tuple[GuideEvidence, ...] = (),
    ) -> PolicyAnswer:
        excerpts = [
            f"办事指南（版本 {item.guide.version}）\n{guide_text(item)}\n来源：{item.guide.source_url}"
            for item in guides
        ]
        excerpts.extend(
            f"《{item.policy.title}》版本 {item.version.version} · {item.clause.locator}\n"
            f"{item.clause.text}\n来源：{item.version.source_url}"
            for item in citations
        )
        content = "\n\n".join(excerpts or ["未找到可核验的现行政策条款，请人工核实。"])
        if notices:
            content = "\n".join((*notices, content))
        return PolicyAnswer(content=content, citations=citations, notices=tuple(notices), guides=guides)
