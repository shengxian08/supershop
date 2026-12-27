from typing import Annotated

from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse

from ecommerce_agent.api.dependencies import get_readiness_probe, get_telemetry
from ecommerce_agent.api.schemas.health import (
    HealthOkResponse,
    HealthUnavailableResponse,
)
from ecommerce_agent.core.readiness import ReadinessProbe
from ecommerce_agent.observability.telemetry import NoopTelemetry, SpanMetadata, SpanName, Telemetry

router = APIRouter()


@router.get("/health/live", response_model=HealthOkResponse)
async def liveness() -> HealthOkResponse:
    return HealthOkResponse()


@router.get(
    "/health/ready",
    response_model=HealthOkResponse,
    responses={503: {"model": HealthUnavailableResponse}},
)
async def readiness(
    probe: Annotated[ReadinessProbe, Depends(get_readiness_probe)],
    telemetry: Annotated[Telemetry | None, Depends(get_telemetry)],
) -> Response:
    port = telemetry if telemetry is not None else NoopTelemetry()
    with port.span(SpanName.READINESS_PROBE) as span:
        ready = await probe.check()
        if not ready:
            span.set_metadata(SpanMetadata(status="error", failure_category="NOT_READY"))
    if ready:
        return JSONResponse(
            status_code=200,
            content=HealthOkResponse().model_dump(mode="json"),
        )
    return JSONResponse(
        status_code=503,
        content=HealthUnavailableResponse().model_dump(mode="json"),
    )
