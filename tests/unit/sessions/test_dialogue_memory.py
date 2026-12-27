from uuid import uuid4

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.presentation.models import Presentation, ProductDetailBlock, ProductDetailData
from ecommerce_agent.presentation.task_models import TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references


def test_recommendation_and_viewing_are_not_explicit_product_selection() -> None:
    id_ = uuid4()
    detail = ProductDetailBlock(
        data=ProductDetailData(
            product_id=id_,
            name="键盘",
            sku="KEY",
            description="公开介绍",
            price_minor=39900,
            currency="CNY",
        )
    )
    task = TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping",
            outcome="unknown",
            intent="recommend",
            recommended_product_id=id_,
            next_question="use_case",
        )
    )
    result = project_references(SessionReferences(), Presentation(blocks=(detail, task)))
    assert result.selected_product_id is None
    assert result.recommended_product_id == id_ and result.pending_question == "use_case"


def test_grounded_full_constraint_snapshot_replaces_stale_headphone_facets() -> None:
    task = TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode="shopping",
            outcome="unknown",
            intent="recommend",
            answer_origin="grounded",
            constraints={"product_type": "keyboard", "max_price_minor": 50000, "currency": "CNY"},
        )
    )
    result = project_references(
        SessionReferences(
            selected_task="shopping", selected_constraints={"wearing_style": "in_ear"}
        ),
        Presentation(blocks=(task,)),
    )
    assert result.selected_constraints == {
        "product_type": "keyboard",
        "max_price_minor": 50000,
        "currency": "CNY",
    }


def test_latest_detail_keeps_a_distinct_focus_from_an_older_explicit_selection() -> None:
    older, latest = uuid4(), uuid4()
    detail = ProductDetailBlock(data=ProductDetailData(
        product_id=latest, name="充电支架", sku="CHARGER", description="详情",
        price_minor=13900, currency="CNY",
    ))
    task = TaskOutcomeBlock(data=TaskOutcome(
        task_mode="shopping", outcome="unknown", intent="product_detail",
    ))
    result = project_references(
        SessionReferences(product_ids=(older,), selected_product_id=older),
        Presentation(blocks=(detail, task)),
    )
    assert result.focused_product_id == latest
    assert result.selected_product_id == older


def test_new_candidate_browsing_clears_the_previous_detail_focus() -> None:
    from ecommerce_agent.presentation.models import ProductSearchBlock, ProductSearchData

    earlier = uuid4()
    result = project_references(
        SessionReferences(product_ids=(earlier,), focused_product_id=earlier),
        Presentation(blocks=(ProductSearchBlock(data=ProductSearchData(
            items=(), has_more=False, next_offset=None,
        )),)),
    )
    assert result.focused_product_id is None


def test_truncated_detail_card_never_infers_a_purchase_focus_or_selection() -> None:
    detail = ProductDetailBlock(data=ProductDetailData(
        product_id=uuid4(), name="商品", sku="KNOWN", description="截断后仅剩这张卡片",
        price_minor=100, currency="CNY",
    ))
    refs = project_references(SessionReferences(), Presentation(blocks=(detail,), truncated=True))
    assert refs.focused_product_id is None
    assert refs.selected_product_id is None
