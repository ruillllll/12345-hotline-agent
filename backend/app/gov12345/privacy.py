"""面向坐席的保守脱敏。长期记忆另外限制为枚举和事实引用。"""

import re
import unicodedata

MASK = "【已脱敏】"
_LABELS = r"联系人|联络人|姓名|名字|户籍地址|现住址|住址|地址|身份证(?:号码|号)?|手机号|手机|联系(?:电话|方式|号码)"
_LABELLED = re.compile(rf"({_LABELS})(?:[ \t]*[:：为是][ \t]*|[ \t]+)[^，,；;。！？!?\n]+")
_ID = re.compile(r"(?<!\d)(?:\d[ -]?){17}[0-9Xx](?!\d)")
_MOBILE = re.compile(r"(?<!\d)(?:\+?86[ -]?)?1[3-9](?:[ -]?\d){9}(?!\d)")
_LANDLINE = re.compile(r"(?<!\d)0\d{2,3}[- ]?\d{7,8}(?!\d)")
_NAME = re.compile(r"(我叫|本人叫|联系人叫|找)[\u4e00-\u9fff]{2,4}(?=[，,；;。\s]|$)")
_ADDRESS = re.compile(r"[\u4e00-\u9fff]{2,16}(?:路|街|巷|弄|小区)\s*\d{1,8}(?:号|栋|幢|单元|室)(?:\d+(?:栋|幢|单元|室))*")
_DETAIL = re.compile(r"[零一二两三四五六七八九十百千0-9]+(?:号|栋|幢|单元|室|楼)")
_PLACE = re.compile(r"(发生地点|事发地点)\s*[:：]\s*([^，,；;。！？!?\n]+)")


def redact_location(text: str) -> str:
    return MASK if _DETAIL.search(unicodedata.normalize("NFKC", text)) else redact(text)


def contains_personal_text(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text)
    return bool(_LABELLED.search(normalized) or _ID.search(normalized) or _MOBILE.search(normalized) or _NAME.search(normalized))


def contains_contact(text: str) -> bool:
    normalized = unicodedata.normalize("NFKC", text)
    return bool(re.search(r"联系人|联络人|联系电话|联系号码|联系方式|手机号|联系我", normalized)
                or _MOBILE.search(normalized) or _LANDLINE.search(normalized))


def redact(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _LABELLED.sub(lambda match: f"{match[1]}{MASK}", text)
    text = _ID.sub(MASK, text)
    text = _MOBILE.sub(MASK, text)
    text = _LANDLINE.sub(MASK, text)
    text = _NAME.sub(lambda match: f"{match[1]}{MASK}", text)
    text = _PLACE.sub(lambda match: f"{match[1]}:{MASK}" if _DETAIL.search(match[2]) else match[0], text)
    return _ADDRESS.sub(MASK, text)
