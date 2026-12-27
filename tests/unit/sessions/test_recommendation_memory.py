# ruff: noqa: RUF001
from uuid import uuid4

from ecommerce_agent.agent.models.dialogue import FactReference, Recommendation
from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.presentation.models import (
    Presentation,
    ProductData,
    ProductSearchBlock,
    ProductSearchData,
)
from ecommerce_agent.presentation.task_models import TaskFact, TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.sessions.reference_projection import project_references


def task_of(presentation: Presentation) -> TaskOutcome:
    block = presentation.blocks[-1]
    assert isinstance(block, TaskOutcomeBlock)
    return block.data


def products_of(presentation: Presentation) -> tuple[ProductData, ...]:
    block = presentation.blocks[0]
    assert isinstance(block, ProductSearchBlock)
    return block.data.items


def snapshot(*, legacy: bool = False) -> Presentation:
    items = tuple(
        ProductData(
            product_id=uuid4(), sku=str(i), name=f"耳机型号{i}", price_minor=100 + i, currency="CNY"
        )
        for i in range(10)
    )
    facts = tuple(
        TaskFact(
            tool_call_id="search",
            tool_name="search_products_filtered",
            path=f"items.{i}.price_minor",
            value=p.price_minor,
            subject=p.name,
            label="价格",
            display_value=f"{p.price_minor}分",
        )
        for i, p in enumerate(items)
    )
    recommendations = (
        ()
        if legacy
        else (
            Recommendation(
                product_id=items[2].product_id,
                reason="已核实价格",
                fact_refs=(FactReference(tool_call_id="search", path="items.2.price_minor"),),
            ),
        )
    )
    return Presentation(
        blocks=(
            ProductSearchBlock(data=ProductSearchData(items=items, has_more=True, next_offset=10)),
            TaskOutcomeBlock(
                data=TaskOutcome(
                    task_mode="shopping",
                    outcome="verified",
                    intent="recommend",
                    facts=facts,
                    recommendations=recommendations,
                )
            ),
        )
    )


def test_candidates_cover_visible_twenty_and_catalog_pagination_is_not_display_truncation() -> None:
    items = tuple(
        ProductData(product_id=uuid4(), sku=str(i), name=str(i), price_minor=100, currency="CNY")
        for i in range(20)
    )
    result = project_references(
        SessionReferences(),
        Presentation(
            blocks=(
                ProductSearchBlock(
                    data=ProductSearchData(items=items, has_more=True, next_offset=20)
                ),
            )
        ),
    )
    assert result.candidate_product_ids == tuple(p.product_id for p in items)
    assert not result.candidates_truncated
    assert result.products_truncated


def test_source_and_explicit_selection_survive_followup_list_reordering_and_removal() -> None:
    selected, other, source = uuid4(), uuid4(), uuid4()
    previous = SessionReferences(
        product_ids=(selected,),
        candidate_product_ids=(selected, other),
        selected_product_id=selected,
        recommended_product_id=selected,
        recommendation_source_run_id=source,
    )
    result = project_references(
        previous,
        Presentation(
            blocks=(
                ProductSearchBlock(
                    data=ProductSearchData(
                        items=(
                            ProductData(
                                product_id=other,
                                sku="other",
                                name="other",
                                price_minor=1,
                                currency="CNY",
                            ),
                        ),
                        has_more=False,
                        next_offset=None,
                    )
                ),
                TaskOutcomeBlock(
                    data=TaskOutcome(task_mode="shopping", outcome="verified", intent="compare")
                ),
            )
        ),
    )
    assert result.candidate_product_ids == (other,)
    assert result.selected_product_id == selected
    assert selected in result.product_ids
    assert result.recommended_product_id == selected
    assert result.recommendation_source_run_id == source


def test_legacy_recovery_uses_only_named_recommendations_and_their_product_facts() -> None:
    from ecommerce_agent.sessions.recommendation_memory import recover_recommendation

    saved, source = snapshot(legacy=True), uuid4()
    products = products_of(saved)
    recovered = recover_recommendation(
        saved, "推荐这三款：\n- 耳机型号2：适合\n- 耳机型号0：适合\n- 耳机型号4：适合", source
    )
    assert recovered is not None
    task = task_of(recovered)
    assert tuple(r.product_id for r in task.recommendations) == tuple(
        products[i].product_id for i in (2, 0, 4)
    )
    assert task.recommendation_source_run_id == source
    assert task.recommendations[0].fact_refs == (
        FactReference(tool_call_id="search", path="items.2.price_minor"),
    )
    assert products_of(recovered) == products_of(saved)


def test_legacy_recovery_does_not_guess_from_ten_search_cards_or_unnamed_choice_count() -> None:
    from ecommerce_agent.sessions.recommendation_memory import recover_recommendation

    assert (
        recover_recommendation(snapshot(legacy=True), "推荐这三款，选第二款吧。", uuid4()) is None
    )
    assert (
        recover_recommendation(snapshot(legacy=True), "不推荐耳机型号2，继续找。", uuid4()) is None
    )
    assert (
        recover_recommendation(snapshot(legacy=True), "- 耳机型号2：不推荐，超出需求。", uuid4())
        is None
    )


def test_legacy_recovery_rejects_name_without_fact_and_modern_snapshot_keeps_source() -> None:
    from ecommerce_agent.sessions.recommendation_memory import recover_recommendation

    saved, source = snapshot(), uuid4()
    recovered = recover_recommendation(saved, "原始回答", source)
    assert recovered is not None
    assert task_of(recovered).recommendation_source_run_id == source
    legacy = snapshot(legacy=True)
    task = task_of(legacy).model_copy(update={"facts": ()})
    empty = legacy.model_copy(update={"blocks": (*legacy.blocks[:-1], TaskOutcomeBlock(data=task))})
    assert recover_recommendation(empty, "- 耳机型号2：推荐", source) is None


def test_explanation_recovers_ordered_choices_without_search_and_keeps_soft_constraints() -> None:
    saved, source = snapshot(), uuid4()
    task = task_of(saved).model_copy(
        update={
            "intent": "explain_recommendation",
            "recommendation_source_run_id": source,
            "constraints": {
                "query_terms": ["耳机", "降噪"],
                "preferred_use_case": "commute",
                "required_features": ["静音"],
            },
        }
    )
    previous = SessionReferences(recommendation_source_run_id=source)
    result = project_references(previous, Presentation(blocks=(TaskOutcomeBlock(data=task),)))
    assert result.candidate_product_ids == (task.recommendations[0].product_id,)
    assert result.selected_constraints is not None
    assert result.selected_constraints["query_terms"] == ("耳机", "降噪")
    assert result.selected_constraints["preferred_use_case"] == "commute"
    assert result.selected_constraints["required_features"] == ("静音",)
