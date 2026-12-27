from uuid import uuid4

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.presentation.models import (
    Presentation,
    ProductData,
    ProductDetailBlock,
    ProductDetailData,
    ProductSearchBlock,
    ProductSearchData,
)
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references


def test_display_order_and_focused_product_survive_a_followup() -> None:
    ids = (uuid4(), uuid4())
    products = tuple(
        ProductData(
            product_id=id_, sku=f"P-{index}", name=f"耳机{index}", price_minor=20000, currency="CNY"
        )
        for index, id_ in enumerate(ids)
    )
    shown = ProductSearchBlock(
        data=ProductSearchData(items=products, has_more=False, next_offset=None)
    )
    task = TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping",
            outcome="needs_input",
            constraints={
                "currency": "CNY",
                "max_price_minor": 40000,
                "product_type": "headphones",
                "excluded_wearing_styles": ["in_ear"],
                "max_weight_g": 250,
            },
        )
    )
    first = project_references(SessionReferences(), Presentation(blocks=(shown, task)))
    assert first.candidate_product_ids == ids
    detail = ProductDetailBlock(
        data=ProductDetailData(**products[1].model_dump(), description="已发布资料")
    )
    chosen = project_references(first, Presentation(blocks=(detail,)))
    assert chosen.selected_product_id == ids[1]
    assert chosen.candidate_product_ids == ids
    budget = TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping", outcome="needs_input", constraints={"max_price_minor": 25000}
        )
    )
    updated = project_references(chosen, Presentation(blocks=(budget,)))
    assert updated.selected_constraints is not None
    assert updated.selected_constraints["max_price_minor"] == 25000
    assert updated.selected_constraints["max_weight_g"] == 250
    assert updated.selected_constraints["excluded_wearing_styles"] == ("in_ear",)


def test_a_new_candidate_list_resets_selection_and_keeps_its_actual_order() -> None:
    before, first, second = uuid4(), uuid4(), uuid4()
    previous = SessionReferences(
        product_ids=(before,), candidate_product_ids=(before,), selected_product_id=before
    )
    items = tuple(
        ProductData(product_id=id_, sku=str(id_), name="耳机", price_minor=100, currency="CNY")
        for id_ in (second, first)
    )
    result = project_references(
        previous,
        Presentation(
            blocks=(
                ProductSearchBlock(
                    data=ProductSearchData(items=items, has_more=False, next_offset=None)
                ),
            )
        ),
    )
    assert result.candidate_product_ids == (second, first)
    assert result.selected_product_id is None


def test_reordered_comparison_and_multiple_detail_reads_keep_the_selected_product() -> None:
    first, chosen = uuid4(), uuid4()
    products = tuple(
        ProductData(product_id=id_, sku=str(id_), name="耳机", price_minor=100, currency="CNY")
        for id_ in (chosen, first)
    )
    previous = SessionReferences(
        product_ids=(chosen,), candidate_product_ids=(first, chosen), selected_product_id=chosen
    )
    details = tuple(
        ProductDetailBlock(data=ProductDetailData(**p.model_dump(), description="公开资料"))
        for p in reversed(products)
    )
    shown = ProductSearchBlock(
        data=ProductSearchData(items=products, has_more=False, next_offset=None)
    )
    updated = project_references(previous, Presentation(blocks=(*details, shown)))
    assert updated.candidate_product_ids == (chosen, first)
    assert updated.selected_product_id == chosen


def test_other_detail_reads_without_a_new_list_keep_an_explicit_single_product_choice() -> None:
    chosen, first, second = uuid4(), uuid4(), uuid4()
    previous = SessionReferences(product_ids=(chosen,), selected_product_id=chosen)
    details = tuple(ProductDetailBlock(data=ProductDetailData(
        product_id=id_, sku=str(id_), name="耳机", price_minor=100, currency="CNY",
        description="公开资料",
    )) for id_ in (first, second))
    updated = project_references(previous, Presentation(blocks=details))
    assert updated.selected_product_id == chosen
    assert chosen in updated.product_ids


def test_explicit_null_clears_only_the_named_condition() -> None:
    previous = SessionReferences(
        selected_task="shopping",
        selected_constraints={
            "max_price_minor": 30000,
            "max_weight_g": 250,
            "wearing_style": "over_ear",
        },
    )
    update = TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping", outcome="needs_input", constraints={"max_weight_g": None}
        )
    )
    changed = project_references(previous, Presentation(blocks=(update,)))
    assert changed.selected_constraints == {"max_price_minor": 30000, "wearing_style": "over_ear"}


def test_candidate_truncation_survives_a_focused_detail() -> None:
    ids = tuple(uuid4() for _ in range(10))
    shown = ProductSearchBlock(
        data=ProductSearchData(
            items=tuple(
                ProductData(
                    product_id=id_, sku=str(id_), name="耳机", price_minor=100, currency="CNY"
                )
                for id_ in ids
            ),
            has_more=False,
            next_offset=None,
        )
    )
    detail = ProductDetailBlock(
        data=ProductDetailData(
            product_id=ids[0],
            sku="a",
            name="耳机",
            price_minor=100,
            currency="CNY",
            description="已发布",
        )
    )
    result = project_references(SessionReferences(), Presentation(blocks=(shown, detail)))
    assert not result.candidates_truncated and result.candidate_product_ids == ids
    assert not result.products_truncated and result.selected_product_id == ids[0]
    later = project_references(result, Presentation(blocks=(detail,)))
    assert not later.candidates_truncated and later.candidate_product_ids == ids


def test_only_interpreted_constraints_are_carried_across_completed_turns() -> None:
    block = TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping",
            outcome="needs_input",
            constraints={
                "budget_minor": 600,
                "currency": "CNY",
                "tenant_id": "spoof",
                "price_minor": 10,
            },
        )
    )
    result = project_references(SessionReferences(), Presentation(blocks=(block,)))
    assert result.selected_task == "shopping"
    assert result.selected_constraints == {"budget_minor": 600, "currency": "CNY"}
    assert "selected_constraints" not in SessionReferences().model_dump()
    aftersale = TaskOutcomeBlock(data=TaskOutcome(task_mode="aftersales", outcome="needs_input"))
    replaced = project_references(result, Presentation(blocks=(aftersale,)))
    assert not replaced.selected_constraints and replaced.selected_task == "aftersales"
