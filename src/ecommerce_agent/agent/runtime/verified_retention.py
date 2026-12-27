"""Retain a uniquely determined prior set, using only current equal-valued evidence."""

# ruff: noqa: RUF001
import json
import re
from collections.abc import Mapping

from pydantic import ValidationError

from ecommerce_agent.agent.models.contracts import ModelToolCall, UserMessage
from ecommerce_agent.agent.runtime.shopping_answers import (
    ShoppingEnvelope,
    _saved_subjects,
    normalized_shopping_json,
    previous_outcome,
    verify_shopping_answer,
)
from ecommerce_agent.agent.runtime.shopping_search import recommendation_query_complete
from ecommerce_agent.agent.runtime.state import AgentRunState, complete_recommendation
from ecommerce_agent.agent.runtime.task_results import _fact_entity, _read
from ecommerce_agent.presentation.task_models import TaskOutcomeBlock
from ecommerce_agent.tools.contracts import (
    ToolCallRequest,
    ToolSuccess,
    to_json_object,
    to_mutable_json_object,
)


def verified_prior_retention(
    state: AgentRunState,
    rejected: str,
    search: tuple[ToolCallRequest, ToolSuccess] | None = None,
) -> tuple[str, TaskOutcomeBlock] | None:
    """Fail closed; this is never a substitute for a structurally valid model answer."""
    try:
        ShoppingEnvelope.model_validate_json(normalized_shopping_json(rejected))
    except (ValidationError, ValueError):
        pass
    else:
        return None
    decision = state.dialogue
    prior = state.revision_recommendation()
    saved = previous_outcome(prior)
    refs = state.references
    if (
        not state.shopping_v2
        or state.task_mode != "shopping"
        or decision is None
        or decision.decision_version != 2
        or not decision.semantic_authority
        or not decision.semantic_confirmed
        or decision.intent != "revise_recommendation"
        or decision.answer_scope == "constraints"
        or decision.revision_mode != "reselect"
        or decision.revision_target is not None
        or prior is None
        or not complete_recommendation(prior)
        or saved is None
        or saved.recommendation_source_run_id == state.run_id
        or not state._current_revision_source_matches(prior)
        or refs.selected_task != "shopping"
        or (
            state.interaction is not None
            and (
                state.interaction.compound
                or state.interaction.mutations
                or (
                    state.interaction.semantic_read_authority
                    and not state.interaction.read_intent_confirmed
                )
            )
        )
    ):
        return None
    current = to_mutable_json_object(
        to_json_object(
            {k: list(v) if isinstance(v, tuple) else v for k, v in decision.constraints.items()}
        )
    )
    old = to_mutable_json_object(
        to_json_object(
            {k: list(v) if isinstance(v, tuple) else v for k, v in saved.constraints.items()}
        )
    )
    retained = to_mutable_json_object(
        to_json_object(
            {
                k: list(v) if isinstance(v, tuple) else v
                for k, v in (refs.selected_constraints or {}).items()
            }
        )
    )
    count, old_count = decision.requested_count, saved.requested_recommendation_count
    maximum, old_maximum = current.get("max_price_minor"), old.get("max_price_minor")
    if (
        old != retained
        or saved.recommendation_count_mode != "specified"
        or refs.recommendation_count_mode != "specified"
        or refs.requested_recommendation_count != old_count
        or decision.count_mode != "specified"
        or not decision.count_change_declared
        or type(count) is not int
        or type(old_count) is not int
        or not 0 < count < old_count
        or old_count != len(saved.recommendations)
        or type(maximum) is not int
        or type(old_maximum) is not int
        or not 0 <= maximum < old_maximum
        or not isinstance(old.get("currency"), str)
        or {k: v for k, v in current.items() if k != "max_price_minor"}
        != {k: v for k, v in old.items() if k != "max_price_minor"}
        or set(decision.preference_fields) != set(saved.preference_fields)
        or set(refs.preference_fields) != set(saved.preference_fields)
    ):
        return None
    # Only the budget changed eligibility. Every old identity needs a known price/currency;
    # the complete current search must independently confirm exactly this filtered set.
    expected = []
    for rec, subject in zip(saved.recommendations, _saved_subjects(saved, prior), strict=True):
        price = subject.get("price_minor")
        if type(price) is not int or subject.get("currency") != old["currency"]:
            return None
        if price <= maximum:
            expected.append(rec)
    if len(expected) != count:
        return None
    successes = [entry for entry in state.transcript if isinstance(entry, ToolSuccess)]
    # Multiple reads would require a separate proof of freshness and aggregate scope.
    if len(successes) != 1:
        return None
    if search is None:
        return None
    request, result = search
    if (
        result is not successes[0]
        or not any(
            isinstance(entry, ModelToolCall) and entry.request.tool_call_id == request.tool_call_id
            for entry in state.transcript
        )
        or not recommendation_query_complete(
            request,
            result,
            constraints=current,
            preference_fields=tuple(decision.preference_fields),
            requested_count=count,
            count_mode="specified",
            previous=None,
            revision=None,
        )
    ):
        return None
    if not isinstance(result.output, Mapping) or result.output.get("next_offset") is not None:
        return None
    # No previous/revision was passed to completion: its replacement-discovery
    # exception is unavailable. Discovery, sort, limit and filters matched exactly.
    rows = result.output.get("items")
    if not isinstance(rows, (list, tuple)) or len(rows) != count:
        return None
    by_id = {
        row.get("product_id"): (index, row)
        for index, row in enumerate(rows)
        if isinstance(row, Mapping)
    }
    if set(by_id) != {str(rec.product_id) for rec in expected}:
        return None
    rebound = []
    for rec in expected:
        # The ordinary verifier accepts some true but weaker price bounds. Reusing
        # those can revive an old budget. Decline monetary claims altogether,
        # using the money atoms recognized by the ordinary claim checker rather
        # than enumerating bound suffixes. Even exact-price prose is declined here;
        # fresh prices still appear in the cards/body. Valid model answers keep
        # their ordinary verifier and take precedence over this exceptional path.
        if re.search(
            r"预算|限价|限额|上限|以内|以下|不超过|不高于|至多|最多|"
            r"budget|under|maximum|within|at\s+most|"
            r"(?<![\d.])\d+(?:\.\d+)?\s*(?:元|块|人民币)",
            rec.reason,
            re.I,
        ):
            return None
        index, row = by_id[str(rec.product_id)]
        fact_refs = []
        for ref in rec.fact_refs:
            supporting = [
                fact
                for fact in saved.facts
                if fact.tool_call_id == ref.tool_call_id
                and fact.path == ref.path.removeprefix("output.")
            ]
            if len(supporting) != 1 or supporting[0].product_id != rec.product_id:
                return None
            fact = supporting[0]
            # Only a product field of the same meaning can be rebound, never any
            # coincidentally equal value elsewhere in the current response.
            parts = fact.path.split(".")
            if len(parts) < 3 or parts[0] != "items" or not parts[1].isdigit():
                return None
            field = ".".join(parts[2:])
            path = f"items.{index}.{field}"
            try:
                value = _read(row, field)
            except ValueError:
                return None
            entity, _ = _fact_entity(result.output, path)
            if (
                entity != ("product_id", str(rec.product_id))
                or type(value) is not type(fact.value)
                or value != fact.value
            ):
                return None
            fact_refs.append({"tool_call_id": result.tool_call_id, "path": path})
        rebound.append(
            {"product_id": str(rec.product_id), "reason": rec.reason, "fact_refs": fact_refs}
        )
    text, block = verify_shopping_answer(
        json.dumps(
            {
                "outcome": "answer",
                "content": (
                    f"已按更新后的预算和数量核对，保留上次仍符合条件的以下{count}款商品及原顺序；"
                    "逐件依据已用本轮资料重新核对。"
                ),
                "recommendations": rebound,
            },
            ensure_ascii=False,
        ),
        (result,),
        intent="revise_recommendation",
        constraints=current,
        preference_fields=tuple(decision.preference_fields),
        user_message=state.user_message,
        previous=prior,
        run_id=state.run_id,
        requested_count=count,
        count_mode="specified",
        count_change_declared=True,
        revision=state.revision_plan(),
        user_history=tuple(m.content for m in state.history if isinstance(m, UserMessage)),
    )
    if block.data.outcome != "verified" or block.data.issues:
        return None
    return text, block.model_copy(
        update={
            "data": block.data.model_copy(
                update={
                    "answer_origin": "fallback",
                    "issues": (
                        "模型回答结构未通过校验；已仅保留经本轮事实重新核对的上次唯一合格子集。",
                    ),
                }
            )
        }
    )
