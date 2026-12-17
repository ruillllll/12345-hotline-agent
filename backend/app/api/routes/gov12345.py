"""按后端授权启用的政务坐席接口。"""

from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from app.api.deps import require_user
from app.gov12345.loop import Cause
from app.gov12345.workbench import (
    DeskError, EditDraft, FeedbackBody, Followup, RequestFields, Revision, SignalBody, Start, Workbench,
)


class PrivateValidationRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except RequestValidationError:
                return JSONResponse({"detail": "请求字段或格式无效"}, status_code=422)

        return handle


router = APIRouter(prefix="/gov12345", tags=["gov12345"], route_class=PrivateValidationRoute)


def _desk(request: Request) -> Workbench:
    adapter = request.app.state.container.gov12345
    if adapter is None or adapter.workbench is None:
        raise HTTPException(status_code=404, detail="政务坐席未启用")
    return adapter.workbench


Desk = Annotated[Workbench, Depends(_desk)]
Actor = Annotated[dict, Depends(require_user)]


async def _call(result):
    try:
        return await result
    except DeskError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from None


@router.get("/assignments")
async def assignments(desk: Desk, actor: Actor):
    rows = await desk.assignments(actor["id"])
    return [{"id": key, "scope": value.scope, "matter_code": value.matter_code} for key, value in rows.items()]


@router.post("/interactions")
async def start(body: Start, desk: Desk, actor: Actor):
    return await _call(desk.start(actor["id"], body))


@router.get("/interactions/{case_id}")
async def get_case(case_id: str, desk: Desk, actor: Actor):
    row, query = await _call(desk.load(actor["id"], case_id))
    await desk.audit.record(actor["id"], query.scope, "read", "interaction", case_id, case_id)
    return desk.public(row)


@router.get("/interactions/{case_id}/evidence")
async def evidence(case_id: str, desk: Desk, actor: Actor):
    return await _call(desk.evidence(actor["id"], case_id))


@router.patch("/interactions/{case_id}/draft")
async def edit(case_id: str, body: EditDraft, desk: Desk, actor: Actor):
    return await _call(desk.mutate(actor["id"], case_id, "edit", body))


@router.post("/interactions/{case_id}/followup")
async def followup(case_id: str, body: Followup, desk: Desk, actor: Actor):
    return await _call(desk.mutate(actor["id"], case_id, "followup", body))


@router.post("/interactions/{case_id}/feedback")
async def feedback(case_id: str, body: FeedbackBody, desk: Desk, actor: Actor):
    return await _call(desk.feedback(actor["id"], case_id, body))


@router.post("/interactions/{case_id}/signals")
async def signals(case_id: str, body: SignalBody, desk: Desk, actor: Actor):
    return await _call(desk.signal(actor["id"], case_id, body))


@router.post("/interactions/{case_id}/{operation}")
async def transition(
    case_id: str, operation: Literal["draft", "confirm", "submit"], body: Revision, desk: Desk, actor: Actor,
):
    return await _call(desk.mutate(actor["id"], case_id, "submit_local" if operation == "submit" else operation, body))


class Proposal(RequestFields):
    cause: Optional[Cause] = None


class Release(Revision):
    stage: Literal["gray", "active", "rolled_back"]


@router.post("/strategies/{assignment_id}")
async def propose(assignment_id: str, body: Proposal, desk: Desk, actor: Actor):
    query = await _call(desk.strategy_query(actor["id"], assignment_id))
    try:
        row = await desk.loop.propose(query, body.cause)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    await desk.audit.record(actor["id"], query.scope, "strategy_propose", "strategy", row["_id"], row["_id"])
    return row


@router.post("/strategies/{assignment_id}/release")
async def release(assignment_id: str, body: Release, desk: Desk, actor: Actor):
    query = await _call(desk.strategy_query(actor["id"], assignment_id))
    try:
        row = await desk.loop.release(query, body.revision, body.stage)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    await desk.audit.record(actor["id"], query.scope, f"strategy_{body.stage}", "strategy", row["_id"], row["_id"])
    return row


@router.get("/strategies/{assignment_id}/metrics/{version}")
async def metrics(assignment_id: str, version: int, desk: Desk, actor: Actor):
    query = await _call(desk.strategy_query(actor["id"], assignment_id))
    stats = await desk.loop.metrics(query, version)
    return {**stats, "signals": await desk.loop.signal_counts(query, version)}
