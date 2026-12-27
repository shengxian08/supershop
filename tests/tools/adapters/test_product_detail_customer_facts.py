from datetime import UTC, datetime
from uuid import UUID

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.shopping import ProductSpecifications
from ecommerce_agent.modules.catalog.models import ProductDetailView
from ecommerce_agent.modules.catalog.queries import CatalogQueryService
from ecommerce_agent.presentation.projection import project_results
from ecommerce_agent.security.actor import ActorContext
from ecommerce_agent.tools.adapters.get_product_detail import GetProductDetailTool
from ecommerce_agent.tools.contracts import ToolContext, ToolSuccess
from ecommerce_agent.tools.schemas.catalog import GetProductDetailOutput
from tests.tools.adapters.test_catalog import RecordingCatalogRepository

TENANT = UUID(int=1001)
PRODUCT = UUID(int=2001)
OBSERVED_AT = datetime(2026, 10, 10, 9, tzinfo=UTC)


def legacy_view() -> ProductDetailView:
    return ProductDetailView(
        product_id=PRODUCT,
        sku="PUBLIC-1",
        name="公开耳机",
        description="公开说明",
        price_minor=29900,
        currency="CNY",
    )


class DetailRepository(RecordingCatalogRepository):
    def __init__(self, view: ProductDetailView) -> None:
        super().__init__()
        self.value = view

    async def get_product_detail(
        self, tenant_id: UUID, product_id: UUID
    ) -> ProductDetailView | None:
        self.detail_calls.append((tenant_id, product_id))
        return self.value


def context() -> ToolContext:
    return ToolContext(actor=ActorContext(TENANT, UUID(int=3001), "customer"))


def test_legacy_detail_view_defaults_to_unknown_public_facts() -> None:
    view = legacy_view()
    assert getattr(view, "specifications", None) == ProductSpecifications()
    assert view.available is None
    assert view.observed_at is None


@pytest.mark.asyncio
async def test_old_fake_view_still_invokes_and_serializes_explicit_unknown_facts() -> None:
    repository = DetailRepository(legacy_view())
    output = await GetProductDetailTool(CatalogQueryService(repository)).invoke(
        context=context(),
        arguments={"product_id": str(PRODUCT)},
    )
    serialized = output.model_dump(mode="json")
    assert serialized.get("specifications") == ProductSpecifications().model_dump(mode="json")
    assert "available" in serialized and serialized["available"] is None
    assert "observed_at" in serialized and serialized["observed_at"] is None
    assert repository.detail_calls == [(TENANT, PRODUCT)]


@pytest.mark.asyncio
async def test_real_detail_tool_carries_current_facts_into_product_detail_presentation() -> None:
    assert "specifications" in ProductDetailView.__dataclass_fields__
    specifications = ProductSpecifications(
        product_type="headphones",
        wearing_style="over_ear",
        weight_g=215,
        battery_hours=35,
        noise_cancelling=False,
        use_cases=("commute",),
        source="synthetic demo specifications",
    )
    view = ProductDetailView(
        product_id=PRODUCT,
        sku="PUBLIC-1",
        name="公开耳机",
        description="公开说明",
        price_minor=29900,
        currency="CNY",
        specifications=specifications,
        available=6,
        observed_at=OBSERVED_AT,
    )
    tool = GetProductDetailTool(CatalogQueryService(DetailRepository(view)))
    assert tool.definition.read_only
    output = await tool.invoke(context=context(), arguments={"product_id": str(PRODUCT)})
    assert output.specifications == specifications
    assert output.available == 6 and output.observed_at == OBSERVED_AT
    presentation = project_results(
        (
            ToolSuccess(
                tool_call_id="PRIVATE_CALL",
                tool_name="get_product_detail",
                output=output.model_dump(mode="json"),
            ),
        )
    )
    assert presentation is not None and presentation.blocks[0].kind == "product_detail"
    block = presentation.blocks[0]
    assert block.data.specifications == specifications
    assert block.data.available == 6 and block.data.observed_at == OBSERVED_AT
    serialized = presentation.model_dump_json()
    assert "PRIVATE_CALL" not in serialized
    for private_field in ("tenant_id", "customer_id", "actor_subject", "reserved", "on_hand"):
        assert private_field not in serialized


def test_output_supports_zero_stock_and_rejects_untyped_stock_or_naive_observation() -> None:
    assert "available" in GetProductDetailOutput.model_fields
    data = {
        **GetProductDetailOutput.from_view(legacy_view()).model_dump(),
        "specifications": ProductSpecifications(),
        "available": 0,
        "observed_at": OBSERVED_AT,
    }
    assert GetProductDetailOutput.model_validate(data).available == 0
    for fields in (
        {"available": -1},
        {"available": True},
        {"available": "6"},
        {"observed_at": OBSERVED_AT.replace(tzinfo=None)},
    ):
        with pytest.raises(ValidationError):
            GetProductDetailOutput.model_validate({**data, **fields})
