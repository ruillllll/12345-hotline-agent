"""测试 BM25 检索。"""
from __future__ import annotations

from app.retrieval.bm25 import BM25Index, tokenize


def test_tokenize_chinese():
    tokens = tokenize("居民申报管理办法")
    assert "申报" in tokens or "居民" in tokens or len(tokens) > 0


def test_bm25_search():
    idx = BM25Index()
    docs = [
        {"_id": "c1", "dept_id": "dept_jwc", "content": "居民申报时间安排在每年指定时间完成申报。"},
        {"_id": "c2", "dept_id": "dept_jwc", "content": "补办申请应当在受理后两周内提交。"},
        {"_id": "c3", "dept_id": "dept_cwc", "content": "费用缴纳截止时间为每年指定日期前。"},
    ]
    idx.index(docs)
    hits = idx.search("申报时间", top_k=2)
    assert hits, "应返回检索结果"
    assert hits[0]["id"] == "c1"


def test_bm25_dept_filter():
    idx = BM25Index()
    docs = [
        {"_id": "c1", "dept_id": "dept_jwc", "content": "申报相关条款。"},
        {"_id": "c2", "dept_id": "dept_cwc", "content": "申报缴费相关条款。"},
    ]
    idx.index(docs)
    hits = idx.search("申报", top_k=5, dept_id="dept_jwc")
    assert all(h["dept_id"] == "dept_jwc" for h in hits)


def test_bm25_filters_before_topk():
    idx = BM25Index()
    docs = [
        {"_id": f"other-{i}", "dept_id": "dept_other", "content": "申报 申报 申报"}
        for i in range(25)
    ]
    docs.append({"_id": "target", "dept_id": "dept_jwc", "content": "申报"})
    idx.index(docs)
    hits = idx.search("申报", top_k=5, dept_id="dept_jwc")
    assert [h["id"] for h in hits] == ["target"]
