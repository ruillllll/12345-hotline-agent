"""将热线部门文档目录映射为合成草稿，只枚举文件，不读取原文。"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from pathlib import Path

from app.config import get_settings
from app.gov12345.models import Policy, PolicyClause, PolicyVersion, ServiceGuide
from app.gov12345.policy_facts import CLAUSES, GUIDES, POLICIES, VERSIONS
from scripts.ingest_department_files import SUFFIXES, resolve_dept

_TOPICS = {
    "dept_jwc": "模拟政务服务咨询",
    "dept_xsc": "模拟民政服务咨询",
    "dept_cwc": "模拟财政服务咨询",
    "dept_rsc": "模拟人社服务咨询",
    "dept_yjsy": "模拟住房保障咨询",
    "dept_zfxy": "模拟市场监管咨询",
    "dept_hqaq": "模拟城市管理咨询",
}


def build_samples(base: Path) -> dict[str, list[dict]]:
    if not base.is_dir():
        raise ValueError("热线样例目录不存在或不是目录")
    rows: dict[str, list[dict]] = {name: [] for name in (POLICIES, VERSIONS, CLAUSES, GUIDES)}
    documents = sorted(p for p in base.rglob("*") if p.suffix.lower() in SUFFIXES and p.is_file())
    for number, path in enumerate(documents, start=1):
        topic = _TOPICS.get(resolve_dept(path.relative_to(base).parent), "合成通用事项咨询")
        sample = f"synthetic-{number:04d}"
        source_url = f"https://example.invalid/gov12345/{sample}"
        policy_id = f"{sample}-policy"
        version_id = f"{sample}-v1"
        clause_id = f"{sample}-clause-1"
        text = f"【合成测试样例】{topic}仅用于验证目录映射和条款定位。"
        records = {
            POLICIES: Policy(
                id=policy_id, title=f"{topic}示例", kind="policy", level="city",
                issuing_authority="合成发布方", interpretation_authority="合成解释方",
                jurisdiction_code="synthetic-region", document_number=f"DEMO-{number:04d}",
                applicable_region_codes={"synthetic-region"}, business_line="synthetic-line",
                department_id="synthetic-department", matter_codes={sample},
                data_classes={"public_policy"}, synthetic=True,
            ),
            VERSIONS: PolicyVersion(
                id=version_id, policy_id=policy_id, version=1, source_url=source_url,
                source_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            ),
            CLAUSES: PolicyClause(
                id=clause_id, policy_version_id=version_id, locator="合成第1条",
                article_number="1", text=text,
            ),
            GUIDES: ServiceGuide(
                id=f"{sample}-guide", title=f"{topic}指南示例", matter_code=sample,
                jurisdiction_code="synthetic-region", version=1, source_url=source_url,
                policy_clause_ids=(clause_id,), applicable_audiences=("测试角色",),
                required_materials=("合成材料占位符",), processing_deadline="测试占位时限",
                location="合成地点", process_steps=("核对模拟材料", "记录模拟处理结果"),
                faqs=({"question": "样例用于什么？", "answer": "用于测试模型字段。"},),
                synthetic=True,
            ),
        }
        for collection, record in records.items():
            data = record.model_dump(mode="json")
            data["_id"] = data.pop("id")
            rows[collection].append(data)
    return rows


async def write_demo_database(name: str, rows: dict[str, list[dict]]) -> None:
    from motor.motor_asyncio import AsyncIOMotorClient

    settings = get_settings()
    if not settings.gov12345_mode or not re.fullmatch(r"gov12345_demo_[a-z0-9_]+", name):
        raise ValueError("写入须开启 GOV12345_MODE，且目标库名须以 gov12345_demo_ 开头")
    client = AsyncIOMotorClient(settings.mongodb_uri, serverSelectionTimeoutMS=5000)
    try:
        database = client[name]
        for collection, records in rows.items():
            for record in records:
                await database[collection].replace_one({"_id": record["_id"]}, record, upsert=True)
    finally:
        client.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, default=Path("../hotline_files"))
    parser.add_argument("--mongo-demo-db", help="显式指定 gov12345_demo_* 库写入，省略时仅输出 JSON")
    args = parser.parse_args()
    rows = build_samples(args.base)
    if args.mongo_demo_db:
        asyncio.run(write_demo_database(args.mongo_demo_db, rows))
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
