"""确定性的政务实体识别和受限查询扩展。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.retrieval.bm25 import tokenize

from .policy_facts import PolicyQuery

GLOSSARY = "gov12345_glossary"

_NUMBER_CHARS = r"零〇一二两三四五六七八九十百千\d"
_DOCUMENT = re.compile(r"([a-z\u4e00-\u9fff]{0,20})\s*[〔\[(]\s*(\d{4})\s*[〕\])]\s*(\d{1,12})\s*号")
_ARTICLE = re.compile(rf"第\s*([{_NUMBER_CHARS}]{{1,12}})\s*条")
_PHONE = re.compile(
    r"(?<!\d)(?:0\d{2,3}[-\s]?\d{7,8}|1[3-9]\d{9}|(?:400|800)[-\s]?\d{3}[-\s]?\d{4}|12\d{3})"
    r"(?!\d|\s*号)"
)
_DEADLINE = re.compile(rf"(?<![{_NUMBER_CHARS}月])([{_NUMBER_CHARS}]{{1,12}})\s*(?:个\s*)?(工作日|自然日|小时|日|天)")
_REGION = re.compile(r"[\u4e00-\u9fff]{2,8}?(?:街道|省|市|区|县)(?!民)")
_LINE = re.compile(r"[\u4e00-\u9fff]{2,8}?(?:条线|主管部门)")
_MATTER = re.compile(r"[\u4e00-\u9fff]{2,8}?(?:维修|登记|许可|补贴|缴费|备案|认定|申请|事项)")
_TIME = re.compile(r"\d{4}年(?:\d{1,2}月(?:\d{1,2}日)?)?|\d{4}-\d{1,2}-\d{1,2}|今天|目前|去年|今年|明年")
_AUDIENCE = ("居民", "老年人", "未成年人", "企业", "个体工商户", "申请人", "租户", "业主", "外地人员")
_TYPES = ("政策解读", "办法", "条例", "规定", "通知", "公告", "政策", "办事指南")
_SCENES = ("办理", "申请", "续办", "变更", "补办", "首次", "咨询", "受理", "网上", "线下")
_FIELDS = {
    "电话": ("电话", "热线", "联系方式", "号码"),
    "时限": ("时限", "多久", "几天", "工作日", "限时"),
    "材料": ("材料", "资料", "要交", "要带", "证件"),
    "流程": ("流程", "怎么走", "办理步骤", "如何办"),
}


@dataclass(frozen=True)
class QueryEntities:
    region: tuple[str, ...]
    business_line: tuple[str, ...]
    matter: tuple[str, ...]
    audience: tuple[str, ...]
    time: tuple[str, ...]
    policy_type: tuple[str, ...]
    document_number: tuple[str, ...]
    scenario: tuple[str, ...]
    fields: tuple[str, ...]


@dataclass(frozen=True)
class RewrittenQuery:
    queries: tuple[str, ...]
    entities: QueryEntities
    context: PolicyQuery
    exact: frozenset[str]


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).lower()


def _documents(text: str) -> tuple[str, ...]:
    return tuple(
        f"{re.split(r'查一下|请问|查询|查找|文号|依据|看看|查', prefix)[-1]}[{year}]{int(number)}号"
        for prefix, year, number in _DOCUMENT.findall(text)
    )


def _number(text: str) -> int:
    if text.isdecimal():
        return int(text)
    digits = dict(zip("零一二三四五六七八九", range(10)))
    digits.update({"〇": 0, "两": 2})
    units = {"十": 10, "百": 100, "千": 1000}
    total = current = 0
    for char in text:
        if char in units:
            total += (current or 1) * units[char]
            current = 0
        else:
            current = current * 10 + (digits[char] if char in digits else int(char))
    return total + current


def exact_tokens(text: str) -> frozenset[str]:
    normalized = normalize(text)
    return frozenset((
        *(f"doc:{key}" for key in _documents(normalized)),
        *(f"article:{_number(n)}" for n in _ARTICLE.findall(normalized)),
        *(f"phone:{''.join(char for char in phone if char.isdecimal())}" for phone in _PHONE.findall(normalized)),
        *(f"deadline:{_number(n)}{'日' if unit == '天' else unit}"
          for n, unit in _DEADLINE.findall(_TIME.sub(" ", normalized))),
    ))


def gov_tokens(text: str) -> list[str]:
    return tokenize(normalize(text)) + sorted(exact_tokens(text)) * 4


def rewrite_query(text: str, context: PolicyQuery, glossary: tuple[dict, ...] = ()) -> RewrittenQuery:
    normalized = normalize(text)
    canonical = tuple(dict.fromkeys(
        row["canonical"] for row in glossary
        if isinstance(row.get("canonical"), str) and row["canonical"].strip()
        and isinstance(row.get("aliases"), list)
        and any(isinstance(alias, str) and alias and normalize(alias) in normalized for alias in row["aliases"])
    ))[:8]
    fields = tuple(name for name, aliases in _FIELDS.items() if any(alias in normalized for alias in aliases))
    entities = QueryEntities(
        region=tuple(_REGION.findall(normalized)), business_line=tuple(_LINE.findall(normalized)),
        matter=tuple(dict.fromkeys((*canonical, *_MATTER.findall(normalized)))),
        audience=tuple(word for word in _AUDIENCE if word in normalized),
        time=tuple(_TIME.findall(normalized)),
        policy_type=tuple(word for word in _TYPES if word in normalized),
        document_number=_documents(normalized), scenario=tuple(word for word in _SCENES if word in normalized),
        fields=fields,
    )
    variants = [text]
    if canonical or fields:
        variants.append(" ".join((text, *canonical, *fields)))
    if canonical:
        variants.append(" ".join((
            *entities.region, *entities.business_line, *canonical, *entities.audience, *entities.time,
            *entities.policy_type, *entities.document_number, *entities.scenario, *fields,
        )))
    return RewrittenQuery(tuple(dict.fromkeys(variants)), entities, context, exact_tokens(text))
