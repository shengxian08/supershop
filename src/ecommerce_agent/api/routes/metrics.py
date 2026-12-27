from typing import Annotated

from fastapi import APIRouter, Depends, Response

from ecommerce_agent.api.dependencies import get_telemetry
from ecommerce_agent.observability.telemetry import Telemetry

router = APIRouter()


@router.get("/metrics", include_in_schema=False)
async def metrics(telemetry: Annotated[Telemetry | None, Depends(get_telemetry)]) -> Response:
    if telemetry is None:
        return Response(status_code=404)
    return Response(
        content=telemetry.render_metrics(),
        media_type="text/plain; version=0.0.4; charset=utf-8",
        headers={"Cache-Control": "no-store"},
    )
