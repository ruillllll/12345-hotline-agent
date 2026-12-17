import hashlib
import json
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.api.deps import require_user
from app.api.routes.gov12345_policy import router
from app.gov12345.policy_ingest import PolicyManifest

from .test_gov12345_policy_ingest import make_ingress, source


@pytest.fixture
async def policy_client():
    store, index, ingress = await make_ingress()
    api = FastAPI()
    api.include_router(router, prefix="/api/v1")
    api.state.container = SimpleNamespace(gov12345=SimpleNamespace(policy_ingest=ingress))
    api.state.actor = "editor"
    api.dependency_overrides[require_user] = lambda: {"id": api.state.actor, "role": "admin"}
    async with AsyncClient(transport=ASGITransport(app=api), base_url="http://test") as client:
        yield api, client, store, ingress


BASE = "/api/v1/gov12345/policies"


async def test_management_capabilities_come_from_scoped_backend_grants(policy_client):
    api, client, _, ingress = policy_client
    response = await client.get(BASE + "/manage/assignments")
    assert response.status_code == 200
    payload = response.json()
    assert payload["index_configured"] is True
    assert payload["assignments"] == [{
        "id": "matter-a", "scope": {"region_code": "region-a", "business_line": "line-a", "department_id": "unit-a"},
        "matter_code": "matter-a", "allowed_levels": ["city"], "can_submit": True, "can_review": False,
    }]
    api.state.actor = "reviewer"
    assert (await client.get(BASE + "/manage/assignments")).json()["assignments"][0]["can_review"] is True
    api.state.actor = "citizen"
    assert (await client.get(BASE + "/manage/assignments")).json()["assignments"] == []
    ingress.index = None
    assert (await client.get(BASE + "/manage/assignments")).json()["index_configured"] is False


async def test_preview_preserves_literal_text_hash_and_writes_no_records(policy_client):
    _, client, store, _ = policy_client
    before = {key: await store.count(key) for key in ("gov12345_policy_intake", "gov12345_audit")}
    text = "第一条 示例政策正文。\n第二条 示例办理流程。"
    response = await client.post(
        BASE + "/preview", data={"assignment_id": "matter-a"},
        files={"file": ("政策.txt", text.encode("utf-8"), "text/plain")},
    )
    assert response.status_code == 200, response.text
    preview = response.json()
    assert preview["filename"] == "政策.txt" and preview["title"] == "政策"
    assert preview["source_text"] == text
    assert preview["source_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert preview["clauses"] and all(item["text"] in text for item in preview["clauses"])
    assert before == {key: await store.count(key) for key in before}


async def test_preview_rejects_wrong_scope_role_format_and_oversize(policy_client):
    api, client, _, _ = policy_client
    for actor, assignment, filename, content, expected in (
        ("citizen", "matter-a", "source.txt", b"test", 403),
        ("reviewer", "matter-a", "source.txt", b"test", 403),
        ("editor", "foreign", "source.txt", b"test", 403),
        ("editor", "matter-a", "source.exe", b"test", 415),
        ("editor", "matter-a", "source.txt", b"x" * (5 * 1024 * 1024 + 1), 413),
        ("editor", "matter-a", "source.txt", b"\xff\xfe", 422),
        ("editor", "matter-a", "source.txt", b"x" * 1_000_001, 413),
    ):
        api.state.actor = actor
        response = await client.post(
            BASE + "/preview", data={"assignment_id": assignment},
            files={"file": (filename, content)},
        )
        assert response.status_code == expected, response.text


async def test_list_and_inspect_allow_admin_or_reviewer_only_in_exact_scope(policy_client):
    api, client, store, ingress = policy_client
    await ingress.stage("editor", PolicyManifest.model_validate(source()))
    foreign = source(suffix="foreign")
    foreign["policy"]["applicable_region_codes"] = ["foreign"]
    foreign["policy"]["jurisdiction_code"] = "foreign"
    await store.insert_once("gov12345_policy_intake", {
        "_id": "v1foreign", "submitted_by": "someone", "submitted_at": "2026-01-01",
        "manifest": foreign,
    })
    url = BASE + "/intake?assignment_id=matter-a"
    response = await client.get(url)
    assert response.status_code == 200, response.text
    assert [(row["version_id"], row["status"]) for row in response.json()] == [("v1", "in_review")]
    assert (await client.get(BASE + "/intake/v1?assignment_id=matter-a")).status_code == 200
    assert (await client.get(BASE + "/intake/v1foreign?assignment_id=matter-a")).status_code in (403, 404)
    api.state.actor = "reviewer"
    assert (await client.get(url)).status_code == 200
    await ingress.review("reviewer", "v1", "matter-a", approve=True, verified_official_source=True)
    assert (await client.get(url)).json()[0]["status"] == "approved"
    await ingress.publish("editor", "v1", "matter-a")
    assert (await client.get(url)).json()[0]["status"] == "published"
    api.state.actor = "citizen"
    assert (await client.get(url)).status_code == 403
    assert (await client.get(BASE + "/intake/v1?assignment_id=matter-a")).status_code == 403
    assert (await client.post(BASE + "/intake/v1/publish", json={"assignment_id": "matter-a"})).status_code == 403


async def test_intake_status_distinguishes_rejected_and_failed_publication(policy_client):
    _, client, _, ingress = policy_client
    await ingress.stage("editor", PolicyManifest.model_validate(source()))
    await ingress.review("reviewer", "v1", "matter-a", approve=True, verified_official_source=True)
    ingress.index.fail = True
    response = await client.post(BASE + "/intake/v1/publish", json={"assignment_id": "matter-a"})
    assert response.status_code == 503
    url = BASE + "/intake?assignment_id=matter-a"
    assert (await client.get(url)).json()[0]["status"] == "approved"
    payload = source(suffix="rejected")
    await ingress.stage("editor", PolicyManifest.model_validate(payload))
    await ingress.review("reviewer", "v1rejected", "matter-a", approve=False)
    rows = (await client.get(url)).json()
    assert {row["version_id"]: row["status"] for row in rows} == {"v1": "approved", "v1rejected": "rejected"}


async def test_preview_bounds_expanded_docx_and_paragraph_count(policy_client):
    _, client, _, _ = policy_client
    package = BytesIO()
    with ZipFile(package, "w", compression=ZIP_DEFLATED) as document:
        document.writestr("word/document.xml", b"x" * (20 * 1024 * 1024 + 1))
    response = await client.post(
        BASE + "/preview", data={"assignment_id": "matter-a"},
        files={"file": ("large.docx", package.getvalue())},
    )
    assert response.status_code == 413
    response = await client.post(
        BASE + "/preview", data={"assignment_id": "matter-a"},
        files={"file": ("paragraphs.txt", ("text\n" * 301).encode())},
    )
    assert response.status_code == 413


async def test_management_requires_login_and_flag_enabled(policy_client):
    api, client, _, _ = policy_client
    api.dependency_overrides.clear()
    assert (await client.get(BASE + "/manage/assignments")).status_code == 401
    api.dependency_overrides[require_user] = lambda: {"id": "editor"}
    api.state.container.gov12345 = None
    assert (await client.get(BASE + "/manage/assignments")).status_code == 404


def test_preview_extracts_only_explicit_labels_and_valid_calendar_dates():
    from app.gov12345.policy_upload import preview_document

    text = (
        "【发布机构】\n示例发布机关\n【发文字号】\n示规〔2026〕1号\n"
        "【发布日期】\n2026-02-28\n【生效日期】\n2026-03-01\n"
        "正文曾提及2025年1月1日，不能作为日期字段。"
    )
    metadata = preview_document("document.txt", text.encode())["suggested_metadata"]
    assert metadata == {
        "issuing_authority": "示例发布机关", "document_number": "示规〔2026〕1号",
        "published_on": "2026-02-28", "effective_from": "2026-03-01",
    }
    metadata = preview_document(
        "document.txt", "发布日期：2026-02-30\n正文提到2026-03-01。".encode(),
    )["suggested_metadata"]
    assert "published_on" not in metadata and "effective_from" not in metadata


async def test_preview_catalog_matches_raw_bytes_and_validates_suggestions(policy_client, tmp_path):
    from app.config import Settings

    api, client, _, _ = policy_client
    content = "发布机关：正文中的机关\n正文内容。\r\n".encode()
    catalog = tmp_path / "catalog.json"
    catalog.write_text(json.dumps({hashlib.sha256(content).hexdigest(): {
        "title": "人工核对的标题", "issuing_authority": "目录中的机关",
        "source_url": "https://example.invalid/source", "published_on": "2026-11-01",
        "effective_from": "2026-02-30", "kind": "law", "level": "national",
        "jurisdiction_code": "region-a", "matched_source_id": "M19", "unknown_key": "ignored",
    }}, ensure_ascii=False), encoding="utf-8")
    api.state.container.settings = Settings(_env_file=None, gov12345_policy_upload_catalog=str(catalog))
    response = await client.post(
        BASE + "/preview", data={"assignment_id": "matter-a"},
        files={"file": ("document.txt", content)},
    )
    assert response.status_code == 200, response.text
    metadata = response.json()["suggested_metadata"]
    assert metadata == {
        "title": "人工核对的标题", "issuing_authority": "目录中的机关",
        "source_url": "https://example.invalid/source", "published_on": "2026-11-01",
        "kind": "law", "level": "national", "jurisdiction_code": "region-a", "matched_source_id": "M19",
    }
    # Same extracted text can have different raw newline bytes. Never match by extracted-text hash.
    response = await client.post(
        BASE + "/preview", data={"assignment_id": "matter-a"},
        files={"file": ("document.txt", content.replace(b"\r\n", b"\n"))},
    )
    assert response.json()["suggested_metadata"] == {"issuing_authority": "正文中的机关"}


def test_catalog_failure_and_unsafe_values_fall_back(tmp_path):
    from app.gov12345.policy_upload import preview_document

    content = "发布机关：示例机构\n发布日期：2026年11月2日\n正文有2027年1月1日。".encode()
    catalog = tmp_path / "catalog.json"
    catalog.write_text("invalid json", encoding="utf-8")
    metadata = preview_document("document.txt", content, str(catalog))["suggested_metadata"]
    assert metadata == {"issuing_authority": "示例机构", "published_on": "2026-11-02"}
    catalog.write_text(json.dumps({hashlib.sha256(content).hexdigest(): {
        "source_url": "javascript:alert(1)", "published_on": "tomorrow", "kind": "anything", "level": "moon",
    }}), encoding="utf-8")
    assert preview_document("document.txt", content, str(catalog))["suggested_metadata"] == metadata
