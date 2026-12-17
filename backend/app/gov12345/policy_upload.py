"""Bounded local document previews for independently reviewed policy intake."""

import hashlib
import json
import re
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from pydantic import HttpUrl, TypeAdapter, ValidationError

from app.pipeline.parser import DocumentParser

from .policy_ingest import IngestError

MAX_UPLOAD_BYTES = 5 * 1024 * 1024
MAX_SOURCE_CHARS = 1_000_000
SUPPORTED_SUFFIXES = {".pdf", ".docx", ".txt", ".md", ".markdown", ".html", ".htm"}
_LABELS = {
    "issuing_authority": ("发布机关", "发布机构", "发布部门", "发文机关", "制定机关"),
    "document_number": ("发文字号", "发布文号", "文号"),
    "published_on": ("发布日期", "发布时间", "公布日期", "发文日期"),
    "effective_from": ("生效日期", "实施日期", "施行日期"),
}
_TEXT_FIELDS = {"title", "issuing_authority", "document_number", "jurisdiction_code", "matched_source_id"}
_URL = TypeAdapter(HttpUrl)


def _metadata_values(values: dict) -> dict:
    result = {}
    for key, raw in values.items():
        if not isinstance(raw, str):
            continue
        value = raw.strip()
        if not value or len(value) > 2000:
            continue
        if key in _TEXT_FIELDS:
            result[key] = value
        elif key in {"published_on", "effective_from"}:
            match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value)
            if match:
                try:
                    result[key] = date.fromisoformat(value).isoformat()
                except ValueError:
                    pass
        elif key == "kind" and value in {"law", "regulation", "policy", "interpretation"}:
            result[key] = value
        elif key == "level" and value in {"national", "province", "city", "county", "street"}:
            result[key] = value
        elif key == "source_url":
            try:
                url = _URL.validate_python(value)
                if url.scheme == "https" and url.username is None and url.password is None:
                    result[key] = str(url)
            except ValidationError:
                pass
    return result


def _suggest_metadata(text: str, content: bytes, catalog_path: str) -> dict:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    candidates: dict[str, set[str]] = {}
    for key, aliases in _LABELS.items():
        labels = "|".join(aliases)
        for index, line in enumerate(lines):
            match = re.fullmatch(rf"(?:【(?:{labels})】\s*[:：]?|(?:{labels})\s*[:：])\s*(.*)", line)
            if match is None:
                continue
            value = match[1].strip()
            if not value and index + 1 < len(lines):
                value = lines[index + 1]
            if not value or value.startswith(("【", "[")) or len(value) > 500:
                continue
            if key in {"published_on", "effective_from"}:
                chinese = re.fullmatch(r"(\d{4})年(\d{1,2})月(\d{1,2})日", value)
                if chinese:
                    value = f"{chinese[1]}-{int(chinese[2]):02d}-{int(chinese[3]):02d}"
            candidates.setdefault(key, set()).add(value)
    extracted = _metadata_values({key: next(iter(values)) for key, values in candidates.items() if len(values) == 1})
    if not catalog_path:
        return extracted
    try:
        with Path(catalog_path).open("rb") as source:
            raw = source.read(10 * 1024 * 1024 + 1)
        if len(raw) > 10 * 1024 * 1024:
            return extracted
        catalog = json.loads(raw.decode("utf-8-sig"))
        matched = catalog.get(hashlib.sha256(content).hexdigest()) if isinstance(catalog, dict) else None
        if isinstance(matched, dict):
            extracted.update(_metadata_values(matched))
    except (OSError, UnicodeError, ValueError, RecursionError):
        pass
    return extracted


def preview_document(filename: str, content: bytes, catalog_path: str = "") -> dict:
    filename = re.split(r"[/\\]", filename)[-1]
    filename = "".join(character for character in filename if character.isprintable())[:200]
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise IngestError(415, "请上传 PDF、DOCX、HTML、Markdown 或 UTF-8 文本")
    if not content:
        raise IngestError(422, "文件内容为空")
    if len(content) > MAX_UPLOAD_BYTES:
        raise IngestError(413, "上传文件超过 5 MiB")
    try:
        with TemporaryDirectory(prefix="gov12345-preview-") as directory:
            path = Path(directory) / ("source" + suffix)
            path.write_bytes(content)
            if suffix in {".txt", ".md", ".markdown", ".html", ".htm"}:
                content.decode("utf-8", errors="strict")
            if suffix == ".docx":
                with ZipFile(path) as package:
                    if len(package.infolist()) > 2000 or sum(
                        item.file_size for item in package.infolist()
                    ) > 20 * 1024 * 1024:
                        raise IngestError(413, "DOCX 解压后的内容超过解析上限")
            if suffix == ".pdf":
                from pypdf import PdfReader

                reader = PdfReader(path)
                if reader.is_encrypted:
                    raise IngestError(422, "请上传未加密的 PDF")
                if len(reader.pages) > 100:
                    raise IngestError(413, "PDF 超过 100 页解析上限")
            parsed = DocumentParser().parse(path)
            text = parsed.text
    except IngestError:
        raise
    except Exception as exc:
        raise IngestError(422, "文档解析失败，请检查文件格式和编码") from exc
    if len(text) > MAX_SOURCE_CHARS:
        raise IngestError(413, "提取文本超过 100 万字符")
    if not text.strip():
        raise IngestError(422, "未提取到正文，请先人工核对或进行 OCR")
    clauses = []
    for paragraph in text.splitlines():
        paragraph = paragraph.strip()
        for start in range(0, len(paragraph), 8000):
            clauses.append({
                "locator": f"提取段落 {len(clauses) + 1}",
                "text": paragraph[start:start + 8000],
            })
            if len(clauses) > 300:
                raise IngestError(413, "提取段落超过 300 条，请拆分文件后提交")
    return {
        "filename": filename, "title": Path(filename).stem, "source_text": text,
        "source_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "clauses": clauses,
        "suggested_metadata": _suggest_metadata(text, content, catalog_path),
    }
