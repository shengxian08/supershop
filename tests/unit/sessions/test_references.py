from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.presentation.models import (
    Presentation,
    ProductData,
    ProductDetailBlock,
    ProductDetailData,
    ProductSearchBlock,
    ProductSearchData,
)
from ecommerce_agent.sessions.reference_projection import project_references


def search(*ids: UUID, more: bool = False, truncated: bool = False) -> Presentation:
    return Presentation(
        blocks=(
            ProductSearchBlock(
                data=ProductSearchData(
                    items=tuple(
                        ProductData(
                            product_id=i,
                            sku="sku",
                            name="private name",
                            price_minor=99,
                            currency="CNY",
                        )
                        for i in ids
                    ),
                    has_more=more,
                    next_offset=None,
                )
            ),
        ),
        truncated=truncated,
    )


def test_reference_contract_forbids_memory_and_bounds() -> None:
    with pytest.raises(ValidationError):
        SessionReferences.model_validate({"price_minor": 99})
    with pytest.raises(ValidationError):
        SessionReferences(product_ids=tuple(uuid4() for _ in range(9)))
    with pytest.raises(ValidationError):
        SessionReferences(order_numbers=("x" * 65,))
    with pytest.raises(ValidationError):
        SessionReferences(order_numbers=("same", "same"))


def test_detail_wins_search_and_preserves_order() -> None:
    first, selected = uuid4(), uuid4()
    previous = SessionReferences(order_numbers=("ORDER-1",))
    presentation = search(first, selected)
    detail = ProductDetailBlock(
        data=ProductDetailData(
            product_id=selected,
            sku="sku",
            name="n",
            description="d",
            price_minor=100,
            currency="CNY",
        )
    )
    result = project_references(previous, Presentation(blocks=(*presentation.blocks, detail)))
    assert result.product_ids == (selected,)
    assert result.order_numbers == previous.order_numbers
    assert "price" not in result.model_dump_json()
    assert project_references(result, None) == result
    assert project_references(result, search()).product_ids == ()


def test_truncation_and_multiple_candidates_never_select() -> None:
    ids = tuple(uuid4() for _ in range(9))
    result = project_references(SessionReferences(), search(*ids))
    assert len(result.product_ids) == 8
    assert result.products_truncated
    for presentation in (search(ids[0], more=True), search(ids[0], truncated=True)):
        result = project_references(SessionReferences(), presentation)
        assert result.products_truncated
    previous = SessionReferences(product_ids=(ids[0],), order_numbers=("ORDER",))
    result = project_references(previous, Presentation(blocks=(), truncated=True))
    assert result.products_truncated and result.orders_truncated


def test_order_status_and_detail_collect_distinct_bounded_identifiers() -> None:
    from ecommerce_agent.presentation.models import OrderStatusBlock, OrderStatusData

    presentation = Presentation(blocks=tuple(
        OrderStatusBlock(data=OrderStatusData(order_no=f"ORDER-{i}", status="paid", shipment=None))
        for i in (*range(9), 0)
    ))
    previous = SessionReferences(product_ids=(uuid4(),))
    result = project_references(previous, presentation)
    assert result.order_numbers == tuple(f"ORDER-{i}" for i in range(8))
    assert result.orders_truncated
    assert result.product_ids == previous.product_ids
    assert not result.products_truncated
