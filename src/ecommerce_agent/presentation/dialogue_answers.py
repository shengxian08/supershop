# ruff: noqa: RUF001
"""Compose advice from verified observations, without rendering arbitrary model prose."""

import re
from collections.abc import Mapping
from typing import cast
from uuid import UUID

from pydantic import JsonValue

from ecommerce_agent.agent.models.dialogue import FactReference, QuestionField, TurnIntent
from ecommerce_agent.presentation.customer_text import _plain, customer_answer, decorate_fact
from ecommerce_agent.presentation.order_queries import compose_order_query
from ecommerce_agent.presentation.task_models import TaskFact
from ecommerce_agent.tools.contracts import ToolSuccess

_QUESTIONS: dict[QuestionField, str] = {
    "use_case": "你平时更关注哪类商品或使用场景？",
    "budget": "你的预算上限大约是多少？",
    "selection": "你希望继续了解哪一款？",
    "constraints": "你愿意放宽哪一项筛选条件？其他要求会继续保留。",
    "order": "你想查看哪一笔订单？可以选择下方订单，或提供订单号。",
    "reason": "这笔订单你希望因为什么原因申请售后？",
}


def _products(
    observations: list[ToolSuccess],
) -> dict[str, tuple[Mapping[str, object], ToolSuccess, str]]:
    products: dict[str, tuple[Mapping[str, object], ToolSuccess, str]] = {}
    for result in observations:
        if result.tool_name not in {
            "search_products",
            "search_products_filtered",
            "compare_products",
            "get_product_detail",
            "quote_purchase_plan",
            "get_cart",
        }:
            continue
        output = result.output
        if not isinstance(output, Mapping):
            continue
        if result.tool_name == "quote_purchase_plan":
            lines = output.get("lines", ())
            rows = (
                [
                    (f"lines.{index}.product.", line.get("product"))
                    for index, line in enumerate(lines)
                    if isinstance(line, Mapping)
                ]
                if isinstance(lines, (list, tuple))
                else []
            )
        else:
            items = output.get("items")
            rows = (
                [(f"items.{index}.", row) for index, row in enumerate(items)]
                if isinstance(items, (list, tuple))
                else [("", output)]
            )
        for prefix, row in rows:
            if isinstance(row, Mapping) and isinstance(row.get("product_id"), str):
                data: Mapping[str, object] = row
                if result.tool_name == "get_cart":
                    data = {
                        **row,
                        "price_minor": row.get("unit_price_minor"),
                        "available": row.get("available_quantity"),
                    }
                products[str(row["product_id"])] = (data, result, prefix)
    return products


def policy_rows(observations: list[ToolSuccess]) -> dict[tuple[str, str], Mapping[str, object]]:
    """Index quotable policies by their original call and array position."""
    rows: dict[tuple[str, str], Mapping[str, object]] = {}
    for result in observations:
        if result.tool_name != "search_policy" or not isinstance(result.output, Mapping):
            continue
        items = result.output.get("items")
        if not isinstance(items, (tuple, list)):
            continue
        for index, row in enumerate(items):
            if not isinstance(row, Mapping):
                continue
            text = row.get("text")
            if isinstance(text, str) and text.strip():
                rows[result.tool_call_id, f"items.{index}"] = row
    return rows


def _policy_answer(facts: list[TaskFact], observations: list[ToolSuccess]) -> tuple[str, str]:
    # A verified citation selects a row, even when the text exceeds the scalar fact limit.
    cited = {(f.tool_call_id, f.path.rpartition(".")[0]) for f in facts}
    lines = []
    for key, row in policy_rows(observations).items():
        if key not in cited:
            continue
        title = _plain(str(row.get("title") or "售后政策"))
        version = f"（第 {row['version']} 版）" if type(row.get("version")) is int else ""
        source = f" 来源：{_plain(str(row['source']))}" if row.get("source") else ""
        text = str(row["text"])
        quote = _plain(text)
        if len(quote) < len(text):
            quote += "…"
        lines.append(f"《{title}》{version}{source}\n“{quote}”")
    if not lines:
        missing = "本次未取得可引用的政策原文，暂时无法确认相关规定。"
        return missing, missing
    return "\n\n".join(lines), "以下为本次查询到的政策原文。"


def compose_dialogue_answer(
    intent: TurnIntent,
    facts: list[TaskFact],
    observations: list[ToolSuccess],
    recommended: UUID | None,
    reason_refs: tuple[FactReference, ...],
    next_question: QuestionField | None,
    constraints: Mapping[str, object] | None = None,
    preference_fields: tuple[str, ...] = (),
    user_message: str = "",
    order_query_failed: bool = False,
) -> tuple[str, str, UUID | None, tuple[str, ...]]:
    if intent == "policy_query":
        text, summary = _policy_answer(facts, observations)
        return text, summary, None, ()
    if intent in {"order_lookup", "tracking"}:
        text, summary = compose_order_query(facts, observations, failed=order_query_failed)
        return text, summary, None, ()
    if intent not in {"recommend", "product_detail", "browse_catalog", "compare"}:
        text, summary = customer_answer("shopping" if intent == "quote" else "aftersales", facts)
        return text, summary, None, ()
    products = _products(observations)
    if not products:
        text = "尚未取得可核对的在售商品信息，请重新查询。"
        return text, text, None, ()
    if intent in {"browse_catalog", "compare"}:
        summary = (
            "以下是本次查询的在售商品，售罄与下架是不同状态。"
            if intent == "browse_catalog"
            else "以下是这些商品的已核对差异。"
        )
        text, _ = customer_answer("shopping", facts)
        rows = text.split("\n\n", 1)
        return summary + ("\n\n" + rows[1] if len(rows) > 1 else ""), summary, None, ()
    if recommended is not None and str(recommended) not in products:
        text = "推荐对象未获得本次查询支持，请从已展示商品中选择后继续核对。"
        return text, text, None, ()
    candidates = list(products.items())
    if intent == "recommend":
        last_search = next(
            (
                r
                for r in reversed(observations)
                if r.tool_name
                in {"search_products_filtered", "search_products", "compare_products"}
                and isinstance(r.output, Mapping)
                and isinstance(r.output.get("items"), (list, tuple))
            ),
            None,
        )
        if last_search is not None and isinstance(last_search.output, Mapping):
            items = last_search.output["items"]
            eligible_ids = (
                {str(row.get("product_id")) for row in items if isinstance(row, Mapping)}
                if isinstance(items, (list, tuple))
                else set()
            )
            candidates = [item for item in candidates if item[0] in eligible_ids]
        candidates = [
            (id_, observed)
            for id_, observed in candidates
            if _eligible(observed[0], constraints or {}, preference_fields)
        ]
        if not candidates or (recommended is not None and str(recommended) not in dict(candidates)):
            text = "这款当前库存不足或无法核对它符合你的条件，暂时不能推荐购买。"
            return text, text, None, ()
    if intent == "recommend":
        count = _recommendation_count(user_message, constraints or {})
        if count > 1 and len(candidates) > 1:
            return _recommend_several(
                candidates[:count], facts, observations, next_question, constraints or {}
            )
    identity, (product, _result, _prefix) = next(
        (item for item in candidates if item[0] == str(recommended)),
        candidates[0] if intent == "recommend" else candidates[-1],
    )
    name = _plain(str(product.get("name", "这款商品")))
    subject_facts = [
        f
        for f in facts
        if _fact_product_id(f, observations) == identity and not f.path.endswith("description")
    ]
    refs = {(r.tool_call_id, r.path) for r in reason_refs}
    reasons = tuple(
        f"{f.label}：{f.display_value}"
        for f in subject_facts
        if (not refs or (f.tool_call_id, f.path) in refs) and f.label and f.display_value
    )[:8]
    if not reasons:
        reasons = tuple(
            f"{f.label}：{f.display_value}" for f in subject_facts if f.label and f.display_value
        )[:3]
    summary = f"先推荐你看看{name}。" if intent == "recommend" else f"这是{name}的当前详情。"
    lines = (
        _recommendation_intro(summary, constraints or {}) if intent == "recommend" else [summary]
    )
    if reasons:
        lines.append(
            "推荐依据：" + "；".join(reasons) if intent == "recommend" else "；".join(reasons)
        )
    description = product.get("description")
    if isinstance(description, str) and description.strip():
        # This is explicitly the published description, never a verified specification.
        lines.append("商品介绍：" + _plain(description))
    if "键盘" in str(product.get("name", "")):
        lines.append("轴体、连接方式等资料尚未提供，不能据此保证静音或游戏表现。")
    else:
        specs = product.get("specifications")
        if not isinstance(specs, Mapping) or not specs.get("source"):
            lines.append("部分规格尚未提供，具体适用性还需要核对。")
    if intent == "recommend" and next_question is not None:
        lines.append(_product_question(next_question, name))
    try:
        selected = UUID(identity) if intent == "recommend" else None
    except ValueError:
        selected = None
    return "\n\n".join(lines), summary, selected, reasons if intent == "recommend" else ()


def _recommendation_count(message: str, constraints: Mapping[str, object]) -> int:
    number = re.search(
        r"(?<![\d一二两三四五六七八九十百])(\d+|[一二两三四五六七八九十])\s*(?:款|个|件|种)",
        message,
    )
    if number:
        value = number.group(1)
        count = (
            int(value)
            if value.isdecimal()
            else "一二三四五六七八九十".index(value.replace("两", "二")) + 1
        )
        return max(1, min(count, 8))
    if re.search(r"几[款个件种]|多[款个件种]|一些|几样|多个", message):
        return 3
    return 1 if constraints.get("product_type") or constraints.get("query") else 3


def _product_question(field: QuestionField, name: str) -> str:
    if field != "use_case":
        return _QUESTIONS[field]
    for word, question in (
        ("耳机", "你主要在通勤、运动还是其他场景使用？"),
        ("键盘", "你主要用来办公还是玩游戏？"),
        ("充电", "你准备给哪款手机或设备充电？"),
        ("雨伞", "你主要是日常随身携带，还是旅行时使用？"),
        ("杯", "你主要在通勤、居家还是运动时使用？"),
        ("香氛", "你准备把它放在哪个空间使用？"),
        ("包", "你主要用它日常出行，还是收纳物品？"),
    ):
        if word in name:
            return question
    return _QUESTIONS[field]


def _recommendation_intro(summary: str, constraints: Mapping[str, object]) -> list[str]:
    known_preferences = any(
        constraints.get(key) is not None
        for key in (
            "product_type",
            "query",
            "category",
            "use_case",
            "max_price_minor",
            "min_price_minor",
            "wearing_style",
            "excluded_wearing_styles",
            "max_weight_g",
            "min_battery_hours",
            "noise_cancelling",
            "exclude_terms",
        )
    )
    lines = [summary]
    if not known_preferences:
        lines.append("我还不了解你的具体喜好，先按当前在售且有库存的商品给你参考。")
    return lines


def _recommend_several(
    candidates: list[tuple[str, tuple[Mapping[str, object], ToolSuccess, str]]],
    facts: list[TaskFact],
    observations: list[ToolSuccess],
    next_question: QuestionField | None,
    constraints: Mapping[str, object],
) -> tuple[str, str, UUID | None, tuple[str, ...]]:
    summary = f"先推荐你看看这{len(candidates)}款商品。"
    lines = _recommendation_intro(summary, constraints)
    primary_reasons: tuple[str, ...] = ()
    for index, (identity, (product, _result, _prefix)) in enumerate(candidates):
        reasons = tuple(
            f"{f.label}：{f.display_value}"
            for f in facts
            if _fact_product_id(f, observations) == identity
            and f.label
            and f.display_value
            and not f.path.endswith("description")
        )[:3]
        if index == 0:
            primary_reasons = reasons
        row = "- " + _plain(str(product.get("name", "这款商品")))
        if reasons:
            row += "：" + "；".join(reasons)
        description = product.get("description")
        if isinstance(description, str) and description.strip():
            row += "。商品介绍：" + _plain(description)
        lines.append(row)
    if next_question is not None:
        lines.append(_QUESTIONS[next_question])
    try:
        selected = UUID(candidates[0][0])
    except ValueError:
        selected = None
    return "\n\n".join(lines), summary, selected, primary_reasons


def observed_product_facts(observations: list[ToolSuccess]) -> list[TaskFact]:
    facts: list[TaskFact] = []
    for product, result, prefix in _products(observations).values():
        for field in ("price_minor", "available", "description"):
            value = product.get(field)
            if type(value) not in (str, int) or (isinstance(value, str) and len(value) > 1000):
                continue
            facts.append(
                decorate_fact(
                    TaskFact(
                        tool_call_id=result.tool_call_id,
                        tool_name=result.tool_name,
                        path=prefix
                        + (
                            {
                                "price_minor": "unit_price_minor",
                                "available": "available_quantity",
                            }.get(field, field)
                            if result.tool_name == "get_cart"
                            else field
                        ),
                        value=cast(JsonValue, value),
                    ),
                    result,
                )
            )
        specs = product.get("specifications")
        if isinstance(specs, Mapping) and specs.get("source"):
            for field in (
                "wearing_style",
                "weight_g",
                "battery_hours",
                "noise_cancelling",
                "source",
            ):
                value = specs.get(field)
                if type(value) in (str, int, bool):
                    facts.append(
                        decorate_fact(
                            TaskFact(
                                tool_call_id=result.tool_call_id,
                                tool_name=result.tool_name,
                                path=prefix + "specifications." + field,
                                value=cast(JsonValue, value),
                            ),
                            result,
                        )
                    )
    return facts[:40]


def dialogue_question(field: QuestionField) -> str:
    return _QUESTIONS[field]


def _fact_product_id(fact: TaskFact, observations: list[ToolSuccess]) -> str | None:
    result = next((r for r in observations if r.tool_call_id == fact.tool_call_id), None)
    if result is None:
        return None
    value: object = result.output
    identity: str | None = None
    try:
        for part in fact.path.split("."):
            if isinstance(value, Mapping):
                if isinstance(value.get("product_id"), str):
                    identity = value["product_id"]
                value = value[part]
            elif isinstance(value, (list, tuple)):
                value = value[int(part)]
            else:
                return None
    except (KeyError, IndexError, TypeError, ValueError):
        return None
    return identity


def _eligible(
    product: Mapping[str, object], constraints: Mapping[str, object], preferences: tuple[str, ...]
) -> bool:
    excluded_terms = constraints.get("exclude_terms", ())
    public_text = " ".join(
        str(product.get(key, "")) for key in ("name", "sku", "description")
    ).casefold()
    if isinstance(excluded_terms, (list, tuple)) and any(
        isinstance(term, str) and term.casefold() in public_text for term in excluded_terms
    ):
        return False
    stock = product.get("available")
    if type(stock) is not int or int(str(stock)) < 1:
        return False
    currency = constraints.get("currency")
    if currency is not None and currency != product.get("currency"):
        return False
    price = product.get("price_minor")
    for key, lower in (("max_price_minor", False), ("min_price_minor", True)):
        bound = constraints.get(key)
        if type(bound) is int and (
            type(price) is not int
            or (int(str(price)) < int(str(bound)) if lower else int(str(price)) > int(str(bound)))
        ):
            return False
    specs = product.get("specifications")
    values = specs if isinstance(specs, Mapping) and specs.get("source") else {}
    desired_type = constraints.get("product_type")
    if (
        desired_type is not None
        and values.get("product_type") is not None
        and values["product_type"] != desired_type
    ):
        return False
    for field in ("wearing_style", "noise_cancelling"):
        if (
            field in constraints
            and constraints[field] is not None
            and values.get(field) != constraints[field]
        ):
            return False
    excluded = constraints.get("excluded_wearing_styles")
    if (
        isinstance(excluded, (list, tuple))
        and excluded
        and (values.get("wearing_style") is None or values.get("wearing_style") in excluded)
    ):
        return False
    for key, field, lower in (
        ("max_weight_g", "weight_g", False),
        ("min_battery_hours", "battery_hours", True),
    ):
        bound, actual = constraints.get(key), values.get(field)
        if type(bound) is int and (
            type(actual) is not int
            or (int(str(actual)) < int(str(bound)) if lower else int(str(actual)) > int(str(bound)))
        ):
            return False
    use_case = constraints.get("use_case")
    if use_case is not None and "use_case" not in preferences:
        cases = values.get("use_cases", ())
        if not isinstance(cases, (tuple, list)) or use_case not in cases:
            return False
    return True
