from typing import cast

import pytest

from ecommerce_agent.agent.models.usage import RunUsage
from ecommerce_agent.observability.telemetry import SAFE_FAILURE_CATEGORIES, SAFE_TOOL_NAMES
from ecommerce_agent.sessions.progress import Progress, SafeToolName


@pytest.mark.parametrize(
    "name",
    [
        "search_products_filtered",
        "compare_products",
        "quote_purchase_plan",
        "search_policy",
        "get_aftersales_context",
        "prepare_aftersales_request",
        "get_merchant_overview",
        "propose_order_dispatch_batch",
    ],
)
def test_new_task_tools_have_allowlisted_progress_and_telemetry(name: str) -> None:
    progress = Progress(
        stage="tool",
        model_step_count=1,
        tool_call_count=1,
        tool_name=cast(SafeToolName, name),
        usage=RunUsage(),
    )
    assert progress.tool_name == name and name in SAFE_TOOL_NAMES
    assert "TASK_ACCESS_DENIED" in SAFE_FAILURE_CATEGORIES
