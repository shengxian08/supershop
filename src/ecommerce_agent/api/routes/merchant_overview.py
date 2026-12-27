from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ecommerce_agent.api.dependencies import get_merchant_overview
from ecommerce_agent.api.routes.image_assets import Resolver, _actor
from ecommerce_agent.api.routes.purchasing import _ERRORS
from ecommerce_agent.commerce.merchant_overview import MerchantOverview, MerchantOverviewReader
from ecommerce_agent.commerce.purchasing import PurchaseError, scope

router = APIRouter(prefix="/commerce/merchant/overview", tags=["Merchant overview"])


@router.get("", response_model=MerchantOverview)
async def overview(
    request: Request,
    resolver: Resolver,
    reader: Annotated[MerchantOverviewReader | None, Depends(get_merchant_overview)],
) -> JSONResponse:
    actor = await _actor(request, resolver)
    try:
        if reader is None:
            raise PurchaseError("PURCHASE_STORAGE_UNAVAILABLE")
        result = await reader.read(scope(actor))
    except PurchaseError as error:
        return JSONResponse(
            status_code=_ERRORS[error.code],
            content={
                "error": {
                    "code": error.code,
                    "message": "Overview could not be read.",
                }
            },
            headers={"Cache-Control": "no-store"},
        )
    return JSONResponse(result.model_dump(mode="json"), headers={"Cache-Control": "no-store"})
