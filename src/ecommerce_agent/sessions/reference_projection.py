"""Project completed successful UI snapshots, never text or raw tool observations."""

from ecommerce_agent.agent.models.references import SessionReferences
from ecommerce_agent.presentation.models import (
    CartBlock,
    CustomerOrdersBlock,
    OrderDetailBlock,
    OrderStatusBlock,
    Presentation,
    ProductComparisonBlock,
    ProductDetailBlock,
    ProductSearchBlock,
)
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock


def project_references(
    previous: SessionReferences,
    presentation: Presentation | None,
) -> SessionReferences:
    if presentation is None:
        return previous
    task_blocks = [b for b in presentation.blocks if isinstance(b, TaskOutcomeBlock)]
    dialogue = (
        task_blocks[-1].data if task_blocks and task_blocks[-1].data.intent is not None else None
    )
    details = [b for b in presentation.blocks if isinstance(b, ProductDetailBlock)]
    searches = [
        b
        for b in presentation.blocks
        if isinstance(b, (ProductSearchBlock, ProductComparisonBlock))
    ]
    carts = [b for b in presentation.blocks if isinstance(b, CartBlock)]
    orders = [b for b in presentation.blocks if isinstance(b, (OrderDetailBlock, OrderStatusBlock))]
    product_ids = previous.product_ids
    order_numbers = previous.order_numbers
    products_truncated = previous.products_truncated
    orders_truncated = previous.orders_truncated
    displayed_source = previous.displayed_recommendation_source_run_id
    candidates = previous.candidate_product_ids
    selected = previous.selected_product_id
    focused = None if presentation.truncated else previous.focused_product_id
    candidates_truncated = previous.candidates_truncated
    unavailable_recommendation = (
        dialogue is not None and dialogue.intent in {'recommend', 'revise_recommendation'}
        and dialogue.answer_scope != 'constraints' and not dialogue.recommendations
        and dialogue.outcome in {'unknown', 'needs_input', 'failed'}
        and (dialogue.answer_scope == 'recommendations' or dialogue.answer_origin != 'legacy')
    )
    if dialogue is not None and dialogue.intent == "browse_catalog" and not dialogue.constraints:
        selected = None
    if searches:
        displayed_source = None
        focused = None
        candidates = tuple(dict.fromkeys(item.product_id for item in searches[-1].data.items))[:20]
        candidates_truncated = len(searches[-1].data.items) > 20
        if dialogue is None and selected not in candidates:
            selected = None
    elif (
        dialogue is not None
        and dialogue.intent == "explain_recommendation"
        and dialogue.recommendations
        and dialogue.recommendation_source_run_id is not None
    ):
        displayed_source = (dialogue.recommendation_source_run_id
                            if dialogue.recommendation_source_run_id
                            != previous.recommendation_source_run_id else None)
        candidates = tuple(r.product_id for r in dialogue.recommendations)
        candidates_truncated = False
    if len(details) == 1 and dialogue is None and not presentation.truncated:
        selected = details[0].data.product_id
    if (
        len(details) == 1 and not presentation.truncated
        and (dialogue is None or dialogue.intent == "product_detail")
    ):
        focused = details[0].data.product_id
    if dialogue is not None and dialogue.selected_product_id is not None:
        selected = dialogue.selected_product_id
        focused = selected if not presentation.truncated else None
    if details or searches or carts:
        product_ids = tuple(
            dict.fromkeys(
                [b.data.product_id for b in details]
                if details
                else [item.product_id for b in searches for item in b.data.items]
                + [item.product_id for b in carts for item in b.data.items]
            )
        )
        if (
            not searches
            and (len(details) > 1 or dialogue is not None)
            and selected is not None
            and selected not in product_ids
        ):
            product_ids = (selected, *product_ids)
        products_truncated = len(product_ids) > 8 or (
            not details
            and (
                any(b.data.has_more for b in searches)
                or any(b.data.item_count != len(b.data.items) for b in carts)
            )
        )
        product_ids = product_ids[:8]
    # Explicit selection refers to an object, even when a later list omits it.
    if selected is not None and selected not in (*product_ids, *candidates):
        product_ids = (selected, *product_ids)[:8]
    if orders:
        order_numbers = tuple(dict.fromkeys(b.data.order_no for b in orders))
        orders_truncated = len(order_numbers) > 8
        order_numbers = order_numbers[:8]
    order_lists = [b for b in presentation.blocks if isinstance(b, CustomerOrdersBlock)]
    if order_lists and not orders:
        order_numbers = tuple(item.order_no for item in order_lists[-1].data.items)[:8]
        orders_truncated = order_lists[-1].data.has_more or len(order_lists[-1].data.items) > 8
    # A globally truncated snapshot may have omitted blocks in either category.
    # Preserve identifiers but invalidate implicit selection even if no block survived.
    selected_task, constraints = previous.selected_task, previous.selected_constraints
    count_mode = previous.recommendation_count_mode
    requested_count = previous.requested_recommendation_count
    if task_blocks:
        data = task_blocks[-1].data
        if data.recommendation_count_mode is not None:
            count_mode = data.recommendation_count_mode
            requested_count = data.requested_recommendation_count
        constraints = (
            dict(constraints or {})
            if selected_task == data.task_mode and (
                data.intent is None
                or (
                    data.outcome in {"unknown", "failed", "needs_input"}
                    and data.answer_origin != "grounded"
                    and "preference_fields" not in data.model_fields_set
                    and data.intent != "browse_catalog"
                )
            )
            else {}
        )
        for key, value in data.constraints.items():
            if value is None and key in constraints:
                constraints.pop(key)
                continue
            if (
                key
                in {
                    "query",
                    "category",
                    "currency",
                    "budget_minor",
                    "min_price_minor",
                    "max_price_minor",
                    "quantity",
                    "available_only",
                    "product_type",
                    "wearing_style",
                    "max_weight_g",
                    "min_battery_hours",
                    "noise_cancelling",
                    "use_case",
                    "preferred_use_case",
                    "sort_by",
                }
                and isinstance(value, (str, int))
                and len(str(value)) <= 128
            ):
                constraints[key] = value
            elif (
                key in {
                    "exclude_terms", "excluded_wearing_styles", "query_terms", "required_features",
                }
                and isinstance(value, (list, tuple))
                and len(value) <= 10
                and all(isinstance(item, str) and 0 < len(item) <= 50 for item in value)
            ):
                constraints[key] = tuple(str(item) for item in value)
        selected_task = data.task_mode
    return SessionReferences(
        displayed_recommendation_source_run_id=displayed_source,
        recommendation_source_run_id=None if unavailable_recommendation
        else previous.recommendation_source_run_id
        if dialogue is not None and dialogue.intent == 'explain_recommendation'
        else dialogue.recommendation_source_run_id
        if dialogue is not None and dialogue.recommendation_source_run_id is not None
        else previous.recommendation_source_run_id,
        recommended_product_id=None if unavailable_recommendation
        else dialogue.recommended_product_id
        if dialogue is not None and dialogue.recommended_product_id is not None
        else previous.recommended_product_id,
        selected_order_no=dialogue.selected_order_no
        if dialogue is not None and dialogue.selected_order_no is not None
        else orders[-1].data.order_no
        if orders and dialogue is not None
        else previous.selected_order_no,
        last_turn_intent=dialogue.intent if dialogue is not None else previous.last_turn_intent,
        preference_fields=(
            dialogue.preference_fields
            if dialogue is not None and (
                "preference_fields" in dialogue.model_fields_set
                or dialogue.intent == "browse_catalog"
                or selected_task != previous.selected_task
            )
            else tuple(
                field for field in previous.preference_fields if field in (constraints or {})
            )
        ),
        pending_question=dialogue.next_question
        if dialogue is not None
        else previous.pending_question,
        selected_task=selected_task,
        selected_constraints=constraints,
        recommendation_count_mode=count_mode,
        requested_recommendation_count=requested_count,
        product_ids=product_ids,
        candidate_product_ids=candidates,
        candidates_truncated=candidates_truncated or presentation.truncated,
        selected_product_id=selected if selected in (*product_ids, *candidates) else None,
        focused_product_id=focused if focused in (*product_ids, *candidates) else None,
        order_numbers=order_numbers,
        products_truncated=products_truncated or presentation.truncated,
        orders_truncated=orders_truncated or presentation.truncated,
    )
