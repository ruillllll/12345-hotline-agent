"""12345 热线模拟数据，包括服务部门、咨询术语、办理日历和默认规则。

用法：python -m scripts.seed_data
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from app.config import get_settings
from app.deps import build_container
from app.loop.default_skills import seed_default_skills

DEPARTMENTS = [
    {"_id": "dept_jwc", "name": "政务服务", "name_en": "Government Services", "category": "academic"},
    {"_id": "dept_xsc", "name": "民政服务", "name_en": "Civil Affairs", "category": "student"},
    {"_id": "dept_cwc", "name": "财政服务", "name_en": "Public Finance", "category": "finance"},
    {"_id": "dept_rsc", "name": "人力资源与社会保障", "name_en": "Human Resources and Social Security", "category": "admin"},
    {"_id": "dept_yjsy", "name": "住房保障", "name_en": "Housing Assistance", "category": "academic"},
    {"_id": "dept_zfxy", "name": "市场监管", "name_en": "Market Regulation", "category": "academic"},
    {"_id": "dept_hqaq", "name": "城市管理", "name_en": "Urban Management", "category": "logistics"},
]

GLOSSARY = [
    {"canonical": "办理时限", "synonyms": ["多久能办好", "办结时间", "办理周期"]},
    {"canonical": "申请材料", "synonyms": ["所需材料", "要带什么", "材料清单"]},
    {"canonical": "社会保障卡", "synonyms": ["社保卡", "社会保险卡"]},
    {"canonical": "公共租赁住房", "synonyms": ["公租房", "公共租赁房", "公共租住房"]},
    {"canonical": "设施报修", "synonyms": ["设施维修", "故障报修"]},
]

CALENDAR = {
    "current_semester": "模拟办理周期（仅供演示）",
    "semester_start": "2025-09-01",
    "semester_end": "2026-01-18",
    "week16_20": "模拟集中受理期",
}


async def main() -> None:
    settings = get_settings()
    container = build_container(settings)
    if container.mongo is not None:
        await container.mongo.connect()
    if hasattr(container.session_store, "connect"):
        try:
            await container.session_store.connect()
        except Exception:
            pass

    now = datetime.now(timezone.utc).isoformat()
    store = container.store

    for dept in DEPARTMENTS:
        d = dict(dept)
        d.setdefault("admin_users", [])
        d.setdefault("agent_config", {"model": "deepseek-v4-flash", "temperature": 0.1, "max_tokens": 2048})
        d.setdefault("loop_phase", "human_in_loop")
        d.setdefault("review_stats", {"total": 0, "correct": 0, "accuracy": 0.0})
        d.setdefault("created_at", now)
        d["updated_at"] = now
        await store.upsert_department(d)
        print(f"[dept] {d['_id']} {d['name']}")

    for i, g in enumerate(GLOSSARY):
        entry = {
            "_id": f"glossary_seed_{i}",
            "canonical": g["canonical"],
            "synonyms": g["synonyms"],
            "dept_id": "",
            "created_by": "seed",
            "created_at": now,
        }
        await store.upsert_glossary(entry)
    print(f"[glossary] {len(GLOSSARY)} 条")

    await container.global_memory.set_calendar(CALENDAR)
    print("[calendar] 模拟办理日历已写入全局记忆")

    await container.rule_engine.seed_defaults()
    await container.hook_engine.seed_defaults()
    print("[rules/hooks] 默认规则与钩子已种子化")
    created_skills = await seed_default_skills(store)
    print(f"[skills] 可执行基线 Skill 已就绪（本次新增 {created_skills}）")

    if container.mongo is not None:
        await container.mongo.close()


if __name__ == "__main__":
    asyncio.run(main())
