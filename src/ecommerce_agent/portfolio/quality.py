"""Server-owned controls for the isolated Agent evaluation profile."""

import logging
import os
import re
from typing import Literal, cast

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from ecommerce_agent.tools.contracts import ToolDefinition

type QualityStrategy = Literal["A", "B", "C"]

QUALITY_POLICY_VERSION = "quality-v1"
QUALITY_SHOPPING_TOOLS = frozenset({
    "search_products", "search_products_filtered", "get_product_detail", "compare_products",
    "quote_purchase_plan", "get_cart",
})
_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
_CONTROL_POSTS = frozenset({
    "/agent/requests", "/auth/logout", "/commerce/agent/policies/search",
    "/demo/login/customer", "/demo/login/merchant",
})
_CANCEL_PATH = re.compile(r"/agent/requests/[0-9a-fA-F-]{36}/cancel\Z")
_logger = logging.getLogger(__name__)


def quality_profile_from_environment() -> tuple[bool, QualityStrategy]:
    profile = os.environ.get("PORTFOLIO_QUALITY_PROFILE", "false").strip().lower()
    strategy = os.environ.get("PORTFOLIO_QUALITY_STRATEGY", "A").strip()
    if profile not in {"true", "false"} or strategy not in {"A", "B", "C"}:
        raise ValueError("Invalid portfolio quality configuration.")
    enabled = profile == "true"
    if not enabled and strategy != "A":
        raise ValueError("Portfolio quality strategy requires the isolated profile.")
    return enabled, cast(QualityStrategy, strategy)


def evaluation_tool_allowed(definition: ToolDefinition) -> bool:
    return definition.read_only or definition.name == "prepare_aftersales_request"


class QualityProfileMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in _READ_METHODS or (
            scope["method"] == "POST"
            and (scope["path"] in _CONTROL_POSTS or _CANCEL_PATH.fullmatch(scope["path"]))
        ):
            await self.app(scope, receive, send)
            return
        _logger.warning("agent_policy_denied", extra={
            "policy_version": QUALITY_POLICY_VERSION,
            "reason_code": "QUALITY_PROFILE_MUTATION_DISABLED",
            "http_method": scope["method"],
        })
        response = JSONResponse(
            status_code=403,
            content={"error": {"code": "QUALITY_PROFILE_MUTATION_DISABLED"}},
            headers={"Cache-Control": "no-store"},
        )
        await response(scope, receive, send)
