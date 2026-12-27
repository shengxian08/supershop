from collections.abc import Awaitable
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from ecommerce_agent.api.dependencies import get_agent_aftersales, get_agent_policies
from ecommerce_agent.api.middleware.request_context import request_telemetry
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.agent_aftersales import (
    AfterSaleAgentService,
    ConfirmAfterSale,
    PolicyAgentService,
    PolicyPublication,
    PolicySearch,
)
from ecommerce_agent.commerce.purchasing import PurchaseError

router = APIRouter(prefix="/commerce/agent", tags=["Task evidence and proposals"])
type Policies = Annotated[PolicyAgentService | None, Depends(get_agent_policies)]
type Aftersales = Annotated[AfterSaleAgentService | None, Depends(get_agent_aftersales)]


@router.post("/policies")
async def publish_policy(
    body: PolicyPublication, request: Request, resolver: Resolver, policies: Policies
) -> JSONResponse:
    actor = await _actor(request, resolver)
    if policies is None:
        return _unavailable()
    return await _result(policies.publish(actor, body), 201)


@router.post("/policies/search")
async def search_policy(
    body: PolicySearch, request: Request, resolver: Resolver, policies: Policies
) -> JSONResponse:
    actor = await _actor(request, resolver)
    if policies is None:
        return _unavailable()
    return await _result(policies.search(actor, body))


@router.get("/policies/{policy_id}")
async def policy_source(
    policy_id: UUID, request: Request, resolver: Resolver, policies: Policies
) -> JSONResponse:
    actor = await _actor(request, resolver)
    if policies is None:
        return _unavailable()
    return await _result(policies.get(actor, policy_id))


@router.get("/aftersale-proposals/{proposal_id}")
async def get_proposal(
    proposal_id: UUID, request: Request, resolver: Resolver, aftersales: Aftersales
) -> JSONResponse:
    actor = await _actor(request, resolver)
    if aftersales is None:
        return _unavailable()
    return await _result(aftersales.get(actor, proposal_id))


@router.post("/aftersale-proposals/{proposal_id}/confirm")
async def confirm_proposal(
    proposal_id: UUID,
    body: ConfirmAfterSale,
    request: Request,
    resolver: Resolver,
    aftersales: Aftersales,
) -> JSONResponse:
    actor = await _actor(request, resolver)
    if aftersales is None:
        return _unavailable()
    return await _result(
        aftersales.confirm(
            actor,
            proposal_id,
            body.digest,
            body.expected_version,
            request_telemetry(request).trace_id,
        )
    )


@router.post("/aftersale-proposals/{proposal_id}/reject")
async def reject_proposal(
    proposal_id: UUID, request: Request, resolver: Resolver, aftersales: Aftersales
) -> JSONResponse:
    actor = await _actor(request, resolver)
    if aftersales is None:
        return _unavailable()
    return await _result(aftersales.reject(actor, proposal_id))


def _unavailable() -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "code": "PURCHASE_STORAGE_UNAVAILABLE",
                "message": "Task service is unavailable.",
            }
        },
        status_code=503,
        headers={"Cache-Control": "no-store"},
    )


async def _result(operation: Awaitable[BaseModel], status: int = 200) -> JSONResponse:
    try:
        value = await operation
    except PurchaseError as error:
        return JSONResponse(
            {"error": {"code": error.code, "message": "Task operation could not be completed."}},
            status_code=_ERRORS[error.code],
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(
        value.model_dump(mode="json"), status_code=status, headers={"Cache-Control": "no-store"}
    )
