"""Make a reviewable policy intake manifest from a local source and hand-checked metadata."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from app.gov12345.policy_ingest import PolicyManifest
from app.pipeline.parser import DocumentParser


def prepare_manifest(source: Path, metadata: dict) -> PolicyManifest:
    parsed = DocumentParser().parse(source)
    snapshot = parsed.text
    version = {**metadata["version"], "source_sha256": hashlib.sha256(snapshot.encode("utf-8")).hexdigest()}
    return PolicyManifest.model_validate({**metadata, "source_text": snapshot, "version": version})


def main() -> None:
    parser = argparse.ArgumentParser(
        description="将本地政策原文及人工标注元数据组装成待审核 JSON，不连接外部服务。",
    )
    parser.add_argument("source", type=Path, help="原文文件：PDF、DOCX、HTML、Markdown 或 UTF-8 文本")
    parser.add_argument("metadata", type=Path, help="带 assignment_id、policy、version、clauses 的 JSON")
    parser.add_argument("output", type=Path, help="新建文件，供 POST /gov12345/policies/intake 使用")
    args = parser.parse_args()
    try:
        metadata = json.loads(args.metadata.read_text(encoding="utf-8"))
        manifest = prepare_manifest(args.source, metadata)
        with args.output.open("x", encoding="utf-8", newline="\n") as output:
            output.write(manifest.model_dump_json(indent=2) + "\n")
    except (OSError, TypeError, ValueError, KeyError):
        parser.exit(2, "原文、元数据或输出文件无效。请核对格式及逐字条款，并选择新输出路径。\n")


if __name__ == "__main__":
    main()
