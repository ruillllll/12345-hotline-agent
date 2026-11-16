"""Independently reviewed 12345 policy ingestion."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from app.api.deps import require_user
from app.api.routes.gov12345 import PrivateValidationRoute
from app.gov12345.access import ScopeCode
from app.gov12345.policy_ingest import IngestError, PolicyIngest, PolicyManifest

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
