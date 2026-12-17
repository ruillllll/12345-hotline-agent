"""Independently reviewed 12345 policy ingestion."""

from typing import Annotated

import asyncio

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, ConfigDict

from app.api.deps import require_user
from app.api.routes.gov12345 import PrivateValidationRoute
from app.gov12345.access import ScopeCode
from app.gov12345.policy_ingest import IngestError, PolicyIngest, PolicyManifest
from app.gov12345.policy_upload import MAX_UPLOAD_BYTES, preview_document

router = APIRouter(prefix="/gov12345/policies", tags=["gov12345"], route_class=PrivateValidationRoute)


def _ingress(request: Request) -> PolicyIngest:
    adapter = request.app.state.container.gov12345
    ingress = getattr(adapter, "policy_ingest", None)
    if ingress is None:
        raise HTTPException(status_code=404, detail="政务政策入库未启用")
    return ingress


Actor = Annotated[dict, Depends(require_user)]
Ingress = Annotated[PolicyIngest, Depends(_ingress)]


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignment_id: ScopeCode


class Review(Assignment):
    approve: bool
    verified_official_source: bool = False


async def _call(result):
    try:
        return await result
    except IngestError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None


@router.get("/manage/assignments")
async def management_assignments(actor: Actor, ingress: Ingress):
    return await _call(ingress.management_assignments(actor["id"]))


@router.post("/preview")
async def preview(
    request: Request, actor: Actor, ingress: Ingress,
    assignment_id: Annotated[ScopeCode, Form()], file: Annotated[UploadFile, File()],
):
    try:
        await ingress.authorize_preview(actor["id"], assignment_id)
        content = await file.read(MAX_UPLOAD_BYTES + 1)
        settings = getattr(request.app.state.container, "settings", None)
        catalog = getattr(settings, "gov12345_policy_upload_catalog", "")
        return await asyncio.to_thread(preview_document, file.filename or "", content, catalog)
    except IngestError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None
    finally:
        await file.close()


@router.get("/intake")
async def list_intake(assignment_id: ScopeCode, actor: Actor, ingress: Ingress):
    return await _call(ingress.list_intake(actor["id"], assignment_id))


@router.post("/intake", status_code=202)
async def stage(body: PolicyManifest, actor: Actor, ingress: Ingress):
    return await _call(ingress.stage(actor["id"], body))


@router.get("/intake/{version_id}")
async def inspect(version_id: ScopeCode, assignment_id: ScopeCode, actor: Actor, ingress: Ingress):
    return await _call(ingress.inspect(actor["id"], version_id, assignment_id))


@router.post("/intake/{version_id}/review")
async def review(version_id: ScopeCode, body: Review, actor: Actor, ingress: Ingress):
    return await _call(ingress.review(
        actor["id"], version_id, body.assignment_id, approve=body.approve,
        verified_official_source=body.verified_official_source,
    ))


@router.post("/intake/{version_id}/publish")
async def publish(version_id: ScopeCode, body: Assignment, actor: Actor, ingress: Ingress):
    return await _call(ingress.publish(actor["id"], version_id, body.assignment_id))
