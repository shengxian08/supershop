"""Verify structured claims against successful tool observations, never model self-grading."""

import json
import re
from collections.abc import Mapping
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError

from ecommerce_agent.agent.models.dialogue import FactReference, QuestionField, TurnIntent
from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.presentation.customer_text import (
    customer_answer,
    customer_question,
    decorate_fact,
    observation_fallback,
)
from ecommerce_agent.presentation.dialogue_answers import (
    compose_dialogue_answer,
    dialogue_question,
    observed_product_facts,
    policy_rows,
)
from ecommerce_agent.presentation.order_queries import (
    OWN_ORDER_READS,
    order_fact_row,
    order_identity_matches,
    order_query_rows,
)
from ecommerce_agent.presentation.task_models import TaskFact, TaskOutcome, TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolExecutionResult, ToolFailure, ToolSuccess

_FIELDS = frozenset(
    {
        "name",
        "sku",
        "description",
        "category",
        "price_minor",
        "unit_price_minor",
        "currency",
        "available",
        "available_quantity",
        "quantity",
        "subtotal_minor",
        "line_total_minor",
        "total_minor",
        "total_amount_minor",
        "stock_sufficient",
        "product_version",
        "published_revision",
        "status",
        "version",
        "source",
        "text",
        "title",
        "effective_from",
        "effective_until",
        "applicability",
        "requires_review",
        "count",
        "capped",
        "requires_explicit_confirmation",
        "wearing_style",
        "weight_g",
        "battery_hours",
        "noise_cancelling",
        "product_type",
        "has_more",
        "order_no",
    }
)


class _Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tool_call_id: str = Field(min_length=1, max_length=128)
    path: str = Field(min_length=1, max_length=160)
    value: JsonValue


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    outcome: Literal["answer", "needs_input", "unknown"]
    content: str = Field(min_length=1, max_length=4000)
    constraints: dict[str, JsonValue] = Field(default_factory=dict, max_length=20)
    facts: tuple[_Claim, ...] = Field(default=(), max_length=40)
    clarification_fields: tuple[str, ...] = Field(default=(), max_length=8)
    intent: TurnIntent | None = None
    recommended_product_id: UUID | None = None
    recommendation_reasons: tuple[FactReference, ...] = Field(default=(), max_length=8)
    assumptions: dict[str, str] = Field(default_factory=dict, max_length=4)
    next_question: QuestionField | None = None


def _read(value: object, path: str) -> object:
    parts = path.split(".")
    use_case_element = (
        len(parts) >= 3 and parts[-3:-1] == ["specifications", "use_cases"]
        and parts[-1] in {str(n) for n in range(6)}
    )
    if parts[-2:] == ["specifications", "use_cases"]:
        raise ValueError(
            "Use a scalar element path such as " + path + ".0, not the use_cases array"
        )
    if len(parts) > 8 or (parts[-1] not in _FIELDS and not use_case_element):
        raise ValueError("Unsupported fact field")
    for index, part in enumerate(parts):
        if use_case_element and index == len(parts) - 1:
            allowed = {"commute", "office", "sport", "travel", "home", "gaming"}
            if (
                not isinstance(value, (list, tuple)) or not 1 <= len(value) <= 6
                or any(not isinstance(v, str) or v not in allowed for v in value)
                or len(set(value)) != len(value)
            ):
                raise ValueError("Invalid typed public use_cases list")
        if isinstance(value, Mapping) and part in value:
            if use_case_element and part == "use_cases" and not value.get("source"):
                raise ValueError("Public use_cases require specification source")
            value = value[part]
        elif isinstance(value, (list, tuple)) and part.isdecimal() and int(part) < len(value):
            value = value[int(part)]
        else:
            raise ValueError("Unknown fact reference")
    if type(value) not in (str, bool, int) or (isinstance(value, str) and len(value) > 1000):
        raise ValueError("Unknown or non-scalar fact")
    return value


def _identity(value: object) -> tuple[str, str | int] | None:
    if isinstance(value, Mapping):
        for field in ("product_id", "order_id", "order_no", "policy_id", "id", "policy_key"):
            identity = value.get(field)
            if isinstance(identity, (str, int)) and not isinstance(identity, bool):
                return field, identity
    return None


def _fact_entity(output: object, path: str) -> tuple[tuple[str, str | int] | None, str]:
    parts = path.split(".")
    value = output
    identity, relative = None, path
    for index, part in enumerate(parts):
        current = _identity(value)
        if current is not None:
            identity, relative = current, ".".join(parts[index:])
        if isinstance(value, Mapping):
            value = value[part]
        elif isinstance(value, (tuple, list)):
            value = value[int(part)]
        else:
            raise ValueError("Unknown fact entity")
    return identity, relative


def _find_entity(
    output: object, identity: tuple[str, str | int], depth: int = 0, prefix: str = ""
) -> tuple[object, str] | None:
    if isinstance(output, Mapping) and output.get(identity[0]) == identity[1]:
        return output, prefix
    if depth >= 8:
        return None
    values = (
        output.items()
        if isinstance(output, Mapping)
        else enumerate(output)
        if isinstance(output, (tuple, list))
        else ()
    )
    for key, value in values:
        location = f"{prefix}.{key}" if prefix else str(key)
        found = _find_entity(value, identity, depth + 1, location)
        if found is not None:
            return found
    return None


_PUBLIC_PRODUCT_READS = frozenset(
    {
        "search_products",
        "search_products_filtered",
        "compare_products",
        "get_product_detail",
        "quote_purchase_plan",
        "get_cart",
    }
)
_ORDER_READS = frozenset(
    {
        "get_order",
        "get_order_status",
        "get_aftersales_context",
        "list_customer_orders",
    }
)


def _same_read_domain(first: str, later: str) -> bool:
    return first == later or any(
        first in group and later in group for group in (_PUBLIC_PRODUCT_READS, _ORDER_READS)
    )


def _located_field(entity: object, relative: str) -> tuple[object, str]:
    inventory_alias = {"available": "available_quantity", "available_quantity": "available"}.get(
        relative
    )
    if (
        inventory_alias
        and isinstance(entity, Mapping)
        and relative not in entity
        and inventory_alias in entity
    ):
        return _read(entity, inventory_alias), inventory_alias
    # A cart line uses unit_price_minor for the same current product amount.
    if (
        relative == "price_minor"
        and isinstance(entity, Mapping)
        and "price_minor" not in entity
        and "unit_price_minor" in entity
    ):
        return _read(entity, "unit_price_minor"), "unit_price_minor"
    if (
        relative == "unit_price_minor"
        and isinstance(entity, Mapping)
        and "unit_price_minor" not in entity
        and "price_minor" in entity
    ):
        return _read(entity, "price_minor"), "price_minor"
    return _read(entity, relative), relative


def verify_task_answer(
    mode: TaskMode,
    content: str,
    observations: tuple[ToolExecutionResult, ...],
    *,
    intent: TurnIntent | None = None,
    constraints_override: Mapping[str, JsonValue] | None = None,
    preference_fields: tuple[str, ...] = (),
    user_message: str = "",
) -> tuple[str, TaskOutcomeBlock]:
    successful = [item for item in observations if isinstance(item, ToolSuccess)]
    order_query_failed = any(
        isinstance(item, ToolFailure) and item.tool_name in OWN_ORDER_READS for item in observations
    )
    pending = any(
        isinstance(item.output, Mapping)
        and item.output.get("status") == "pending"
        and item.output.get("requires_explicit_confirmation") is True
        for item in successful
    )
    facts: list[TaskFact] = []
    issues: list[str] = []
    constraints: dict[str, JsonValue] = {}
    outcome: Literal["verified", "needs_input", "unknown", "needs_confirmation"] = "unknown"
    draft: str | None = None
    summary: str | None = None
    clarification_fields: tuple[str, ...] = ()
    answer = "未获得可核查的任务结果。请补充明确条件或重新查询当前业务状态。"
    envelope: _Envelope | None = None
    recommended: UUID | None = None
    reasons: tuple[str, ...] = ()
    assumptions: dict[str, str] = {}
    next_question: QuestionField | None = None
    try:
        envelope = _Envelope.model_validate_json(content)
        if len(json.dumps(envelope.constraints).encode()) > 4000:
            raise ValueError("Constraints exceed the allowed size")
        constraints = (
            dict(constraints_override) if constraints_override is not None else envelope.constraints
        )
        intent = intent or envelope.intent
        next_question = envelope.next_question
        if intent == "recommend" and next_question not in {"use_case", "budget"}:
            next_question = None
        if (
            intent == "recommend"
            and next_question is None
            and not constraints
            and re.search(r"喜好|偏好", user_message)
        ):
            next_question = "use_case"
        if (next_question == "use_case" and constraints.get("use_case") is not None) or (
            next_question == "budget" and constraints.get("max_price_minor") is not None
        ):
            next_question = None
        assumptions = {
            k: v
            for k, v in envelope.assumptions.items()
            if (k, v) in {("use_case", "office"), ("use_case", "gaming"), ("currency", "CNY")}
        }
        by_id = {item.tool_call_id: item for item in successful}
        for claim in envelope.facts:
            try:
                item = by_id.get(claim.tool_call_id)
                if item is None:
                    raise ValueError("Fact references no successful observation")
                path = (
                    claim.path.removeprefix("output.")
                    if isinstance(item.output, Mapping) and "output" not in item.output
                    else claim.path
                )
                value = _read(item.output, path)
                if type(value) is not type(claim.value) or value != claim.value:
                    raise ValueError("Fact disagrees with business observation")
                # Reconcile the same entity across public reads; final display labels
                # depend on its currency/name as well as on the claimed scalar.
                identity, relative = _fact_entity(item.output, path)
                aliases = [identity] if identity is not None else []
                initial_order: Mapping[str, object] | None = None
                if identity is not None:
                    initial = _find_entity(item.output, identity)
                    if initial is not None and isinstance(initial[0], Mapping):
                        if item.tool_name in OWN_ORDER_READS and identity[0] in {
                            "order_id", "order_no",
                        }:
                            initial_order = initial[0]
                        order_no = initial[0].get("order_no")
                        if isinstance(order_no, str) and identity[0] == "order_id":
                            aliases.append(("order_no", order_no))
                display_item, display_path = item, path
                for later in successful[successful.index(item) + 1 :]:
                    if not _same_read_domain(item.tool_name, later.tool_name):
                        continue
                    if identity is not None:
                        located = next(
                            (
                                found
                                for alias in aliases
                                if (found := _find_entity(later.output, alias)) is not None
                            ),
                            None,
                        )
                        if located is None:
                            continue
                        current, prefix = located
                        if initial_order is not None and (
                            not isinstance(current, Mapping)
                            or not order_identity_matches(initial_order, current)
                        ):
                            continue
                    elif any(part.isdecimal() for part in path.split(".")):
                        # A list position without an entity ID cannot identify a later object.
                        continue
                    else:
                        if later.tool_name != item.tool_name:
                            continue
                        current = later.output
                        prefix = ""
                    try:
                        latest, latest_relative = _located_field(current, relative)
                    except ValueError:
                        # A different read may not observe this field at all. It
                        # must not erase a price merely by reading shipment status.
                        try:
                            cursor = current
                            for part in relative.split("."):
                                if isinstance(cursor, Mapping):
                                    cursor = cursor[part]
                                elif isinstance(cursor, (tuple, list)):
                                    cursor = cursor[int(part)]
                                else:
                                    raise KeyError(part)
                        except (KeyError, IndexError, ValueError, TypeError):
                            if later.tool_name != item.tool_name:
                                continue
                        raise ValueError("Fact uses an unknown newer observation") from None
                    if type(latest) is not type(value) or latest != value:
                        raise ValueError("Fact uses a superseded observation")
                    display_item = later
                    display_path = f"{prefix}.{latest_relative}" if prefix else latest_relative
                observed = (
                    display_item.output.get("observed_at")
                    if isinstance(display_item.output, Mapping)
                    else None
                )
                facts.append(
                    decorate_fact(
                        TaskFact(
                            tool_call_id=display_item.tool_call_id,
                            tool_name=display_item.tool_name,
                            path=display_path,
                            value=claim.value,
                            observed_at=observed if isinstance(observed, str) else None,
                        ),
                        display_item,
                    )
                )
            except (ValueError, TypeError, KeyError, IndexError):
                issues.append("Unsupported fact: " + claim.path)
        if intent in {"recommend", "product_detail", "browse_catalog", "compare"}:
            cited = {(fact.tool_call_id, fact.path) for fact in facts}
            facts.extend(
                fact
                for fact in observed_product_facts(successful)
                if (fact.tool_call_id, fact.path) not in cited
            )
            facts = facts[:40]
        elif intent is not None and not facts and not envelope.facts:
            facts.extend(observed_product_facts(successful))
        if intent in {"order_lookup", "tracking"}:
            order_facts: list[TaskFact] = []
            seen_order_facts: set[tuple[str, str]] = set()
            for fact in facts:
                row = order_fact_row(fact, successful)
                key = fact.tool_call_id, fact.path
                if row is not None and key not in seen_order_facts:
                    seen_order_facts.add(key)
                    order_no = row.get("order_no")
                    order_facts.append(fact.model_copy(update={
                        "subject": order_no if isinstance(order_no, str) else fact.subject,
                    }))
            facts = order_facts
            if order_query_failed:
                issues.append("Order or logistics read failed; unavailable fields remain unknown")
        elif intent == "policy_query":
            policies = policy_rows(successful)
            facts = [
                fact for fact in facts
                if fact.tool_name == "search_policy"
                and fact.path.rsplit(".", 1)[-1] in {"title", "source", "version", "text"}
                and (fact.tool_call_id, fact.path.rpartition(".")[0]) in policies
            ]
        if facts or intent == "policy_query":
            if facts:
                outcome = "verified"
            if mode == "merchant_ops":
                draft = envelope.content
            if intent is not None:
                answer, summary, recommended, reasons = compose_dialogue_answer(
                    intent,
                    facts,
                    successful,
                    envelope.recommended_product_id,
                    envelope.recommendation_reasons,
                    next_question,
                    constraints,
                    preference_fields,
                    user_message,
                    order_query_failed,
                )
            else:
                answer, summary = customer_answer(mode, facts)
            if intent == "recommend" and recommended is None:
                outcome = "unknown"
        if envelope.outcome == "needs_input" and intent not in {
            "browse_catalog",
            "recommend",
            "product_detail",
            "compare",
            "quote",
            "order_lookup",
            "tracking",
            "policy_query",
        }:
            outcome = "needs_input"
            # This is explicitly a question; no business execution claim is emitted.
            question, clarification_fields = customer_question(
                mode, constraints, successful, envelope.clarification_fields
            )
            answer = (answer + "\n\n" + question) if facts else question
            summary = question
        elif intent in {"order_lookup", "tracking"} and (
            not order_query_rows(facts, successful)
            or (envelope.outcome == "needs_input" and "order" in envelope.clarification_fields)
        ):
            outcome = "needs_input"
            question = (
                "订单或物流查询失败、尚未取得可核对的结果。请核对本人订单号后重试。"
                if order_query_failed else dialogue_question("order")
            )
            answer = answer + "\n\n" + question if facts else question
            summary = question
            clarification_fields = ("order",)
        elif not facts:
            issues.append("No supported structured facts")
    except (ValidationError, ValueError, TypeError):
        facts.clear()
        issues.append("Answer format or fact support could not be verified")
        if (
            envelope is not None
            and envelope.outcome == "needs_input"
            and intent
            not in {
                "browse_catalog", "recommend", "product_detail", "order_lookup", "tracking",
                "policy_query",
            }
        ):
            outcome = "needs_input"
            answer, clarification_fields = customer_question(
                mode, constraints, successful, envelope.clarification_fields
            )
            summary = answer
    if (
        intent in {"recommend", "product_detail", "browse_catalog", "compare"}
        and not facts
        and successful
    ):
        facts.extend(observed_product_facts(successful))
        if facts:
            constraints = dict(constraints_override or constraints)
            next_question = (
                "use_case"
                if intent == "recommend"
                and not constraints
                and re.search(r"喜好|偏好", user_message)
                else None
            )
            answer, summary, recommended, reasons = compose_dialogue_answer(
                intent,
                facts,
                successful,
                None,
                (),
                next_question,
                constraints,
                preference_fields,
                user_message,
            )
            outcome = "verified" if intent != "recommend" or recommended is not None else "unknown"
    if (
        intent == "recommend"
        and successful
        and successful[-1].tool_name in {"search_products", "search_products_filtered"}
        and isinstance(successful[-1].output, Mapping)
        and successful[-1].output.get("items") in ([], ())
    ):
        outcome = "needs_input"
        answer = "目前没有找到满足这些条件的商品。" + dialogue_question("constraints")
        summary = answer
        clarification_fields = ("constraints",)
    if outcome == "unknown" and not pending and not (intent == "recommend" and facts):
        fallback = observation_fallback(mode, successful)
        if fallback is not None:
            answer = fallback
            summary = fallback
    if pending:
        outcome = "needs_confirmation"
        answer = "提案已保存、请在提案面板独立确认。执行结果以业务回执为准。"
        summary = answer
    return answer, TaskOutcomeBlock(
        data=TaskOutcome(
            task_mode=mode,
            outcome=outcome,
            facts=tuple(facts),
            constraints=constraints,
            issues=tuple(issues),
            draft=draft,
            summary=summary,
            clarification_fields=clarification_fields,
            intent=intent,
            recommended_product_id=recommended,
            recommendation_reasons=reasons,
            assumptions=assumptions,
            next_question="reason"
            if intent == "aftersale_request" and "reason" in clarification_fields
            else next_question
            if recommended is not None
            else None,
            preference_fields=("use_case",) if "use_case" in preference_fields else (),
            answer_origin="grounded"
            if facts and intent is not None
            else "fallback"
            if intent is not None
            else "legacy",
        )
    )
