"""Customer wording generated from verified observations, never free model prose."""

# ruff: noqa: RUF001

import re
from collections.abc import Mapping
from decimal import Decimal

from ecommerce_agent.agent.models.tasks import TaskMode
from ecommerce_agent.presentation.task_models import TaskFact
from ecommerce_agent.tools.contracts import ToolSuccess

FIELD_LABELS = {
    "name": "商品名称",
    "sku": "商品编号",
    "description": "商品说明",
    "category": "商品类别",
    "price_minor": "当前售价",
    "unit_price_minor": "商品单价",
    "quantity": "数量",
    "available": "可用库存",
    "available_quantity": "可用库存",
    "currency": "币种",
    "subtotal_minor": "商品小计",
    "line_total_minor": "商品小计",
    "total_amount_minor": "订单金额",
    "total_minor": "合计",
    "stock_sufficient": "库存是否足够",
    "status": "当前状态",
    "wearing_style": "佩戴方式",
    "weight_g": "重量",
    "battery_hours": "续航",
    "noise_cancelling": "主动降噪",
    "product_type": "商品类型",
    "source": "资料来源",
    "text": "政策说明",
    "title": "政策标题",
    "version": "资料版本",
    "product_version": "商品版本",
    "published_revision": "发布版本",
    "requires_review": "是否需人工审核",
    "count": "数量",
    "capped": "是否有更多结果",
    "requires_explicit_confirmation": "是否需要您确认",
    "effective_from": "政策生效时间",
    "effective_until": "政策结束时间",
    "order_no": "订单号",
    "applicability": "政策适用范围",
    "has_more": "是否有更多结果",
}
_VALUES = {
    "over_ear": "头戴式",
    "on_ear": "贴耳式",
    "in_ear": "入耳式",
    "headphones": "耳机",
    "digital": "数码",
    "home": "家居",
    "daily": "日用",
    "other": "其他",
    "pending_payment": "待付款",
    "paid": "已付款",
    "processing": "处理中",
    "shipped": "已发货",
    "delivered": "已送达",
    "cancelled": "已取消",
    "refund_pending": "退款处理中",
    "refunded": "已退款",
    "pending": "等待确认",
    "confirmed": "已确认",
    "rejected": "已拒绝",
    "expired": "已过期",
    "requires_review": "需要人工审核",
    "requests_submitted_in_period": "以申请提交时适用政策为准",
}
_MINOR_DIGITS = {"CNY": 2, "USD": 2, "SGD": 2, "EUR": 2, "GBP": 2, "JPY": 0, "KWD": 3}


def readable_money(value: int, currency: object) -> str:
    digits = _MINOR_DIGITS.get(currency) if isinstance(currency, str) else None
    if digits is None:
        return f"{value}（最小货币单位，币种或换算规则待确认）"
    amount = Decimal(value) / (Decimal(10) ** digits)
    return f"{amount:.{digits}f} 元" if currency == "CNY" else f"{currency} {amount:.{digits}f}"


def _parents(output: object, path: str) -> list[Mapping[str, object]]:
    parents: list[Mapping[str, object]] = []
    current = output
    for part in path.split("."):
        if isinstance(current, Mapping):
            parents.append(current)
            current = current.get(part)
        elif isinstance(current, (tuple, list)) and part.isdecimal() and int(part) < len(current):
            current = current[int(part)]
        else:
            break
    return parents


def decorate_fact(fact: TaskFact, observation: ToolSuccess) -> TaskFact:
    parents = _parents(observation.output, fact.path)
    currency: object = None
    subject: str | None = None
    for parent in reversed(parents):
        product = parent.get("product")
        sources = (product, parent) if isinstance(product, Mapping) else (parent,)
        for source in sources:
            if not isinstance(source, Mapping):
                continue
            if currency is None:
                currency = source.get("currency")
            if subject is None:
                name = source.get("name") or source.get("order_no") or source.get("title")
                if isinstance(name, str):
                    subject = name[:200]
    field = fact.path.rsplit(".", 1)[-1]
    value = fact.value
    if field.endswith("_minor") and type(value) is int:
        display = readable_money(value, currency)
    elif field == "weight_g" and type(value) is int:
        display = f"{value} 克"
    elif field == "battery_hours" and type(value) is int:
        display = f"{value} 小时"
    elif type(value) is bool:
        display = "是" if value else "否"
    elif isinstance(value, str):
        display = _VALUES.get(value, value)
    else:
        display = str(value)
    return fact.model_copy(
        update={
            "label": FIELD_LABELS.get(field, "已核对信息"),
            "display_value": display,
            "subject": subject,
        }
    )


def _plain(value: str) -> str:
    # Product and policy text is data. Escape Markdown controls before inserting
    # it into the chat renderer; the structured cards render text with React.
    return re.sub(r"([\\`*_\[\]<>|#!])", r"\\\1", value.replace("\n", " "))[:400]


def _tradeoffs(facts: list[TaskFact]) -> list[str]:
    advice: list[str] = []
    for field, preference, comparison, reverse in (
        ("price_minor", "价格", "较低", False),
        ("weight_g", "轻便", "更轻", False),
        ("battery_hours", "续航", "更长", True),
    ):
        candidates = [
            f
            for f in facts
            if f.path.rsplit(".", 1)[-1] == field and type(f.value) is int and f.subject
        ]
        if len({f.subject for f in candidates}) < 2:
            continue
        if field == "price_minor":
            currencies = {
                "CNY"
                if (f.display_value or "").endswith(" 元")
                else ((f.display_value or "").split(" ", 1)[0])
                for f in candidates
            }
            if len(currencies) != 1 or not re.fullmatch(r"[A-Z]{3}", next(iter(currencies))):
                continue
        ordered = sorted(candidates, key=lambda f: int(str(f.value)), reverse=reverse)
        best = ordered[0]
        if all(f.value == best.value for f in ordered):
            continue
        name = _plain((best.subject or "")[:80])
        advice.append(
            f"如果更看重{preference}，已核对数据里{name}的{FIELD_LABELS[field]}{comparison}"
            f"（{best.display_value}）。"
        )
    return advice


def customer_answer(mode: TaskMode, facts: list[TaskFact]) -> tuple[str, str]:
    quote = any(f.tool_name == "quote_purchase_plan" for f in facts)
    if quote:
        summary = "已核对商品小计。运费与优惠尚未确认，当前报价未预留库存，确认购买前需重新核对。"
    elif mode == "shopping":
        tradeoffs = _tradeoffs(facts)
        summary = (
            " ".join(tradeoffs) + " 可以在下方选择商品，缺失规格仍需核对。"
            if tradeoffs
            else "已取得以下查询时的商品信息。可以查看候选卡片，选择一款后继续核对。"
        )
    elif mode == "aftersales":
        summary = "已核对以下订单或政策信息。售后申请仍需您确认和后续审核，申请受理不代表退款到账。"
    else:
        summary = "已核对以下商品与业务信息。内容草稿仍需要人工核对。"
    visible: list[TaskFact] = []
    seen: set[tuple[str | None, str | None, str | None]] = set()
    for fact in facts:
        if fact.path.rsplit(".", 1)[-1] in {"product_version", "published_revision", "version"}:
            continue
        key = (fact.subject, fact.label, fact.display_value)
        if key not in seen:
            seen.add(key)
            visible.append(fact)
    lines = [summary]
    for fact in visible[:12]:
        prefix = f"{_plain(fact.subject)} · " if fact.subject else ""
        lines.append(f"- {prefix}{fact.label}：{_plain(fact.display_value or str(fact.value))}")
    if len(visible) > 12:
        lines.append("更多信息请查看结果卡片与依据。")
    return "\n\n".join((lines[0], "\n".join(lines[1:]))), summary


def customer_question(
    mode: TaskMode,
    constraints: Mapping[str, object],
    observations: list[ToolSuccess],
    requested: tuple[str, ...] = (),
) -> tuple[str, tuple[str, ...]]:
    if mode == "aftersales":
        current = next(
            (
                r
                for r in reversed(observations)
                if r.tool_name in {"get_aftersales_context", "get_order"}
            ),
            None,
        )
        if current is None:
            return ("请先选择您要处理的订单。可以从下方最近订单卡片选择，也可以提供订单号。"), (
                "order",
            )
        return (
            "这笔订单您希望因为什么原因申请售后？"
            "例如商品损坏、质量问题或不合适。"
            "申请将按当前政策准备，后续由人工审核。"
        ), ("reason",)
    if mode == "shopping":
        searches = [r for r in observations if r.tool_name == "search_products_filtered"]
        search_data = searches[-1].output if searches else None
        search_items = search_data.get("items") if isinstance(search_data, Mapping) else None
        if isinstance(search_items, (tuple, list)) and not search_items:
            return (
                "目前没有找到满足这些条件的商品。"
                "您愿意放宽哪一项条件，例如预算、佩戴方式或重量？"
                "其他要求会继续保留。"
            ), ("constraints",)
        is_headphone = constraints.get("product_type") == "headphones" or "耳机" in str(
            constraints.get("query", "")
        )
        if "wearing_style" in requested or (
            is_headphone
            and not constraints.get("wearing_style")
            and not constraints.get("excluded_wearing_styles")
        ):
            return "您更偏好入耳式、贴耳式还是头戴式？也可以明确排除一种佩戴方式。", (
                "wearing_style",
            )
        if not constraints.get("query") and not constraints.get("product_type"):
            return "您想挑选什么商品，主要用在什么场景？例如通勤耳机或书桌台灯。", (
                "product",
                "use_case",
            )
        if "max_price_minor" not in constraints and "budget_minor" not in constraints:
            return (
                "您的预算上限大约是多少，使用哪种币种？明确预算后，我会按现货和您已说明的条件筛选。"
            ), ("budget", "currency")
        return (
            "您希望继续比较哪些商品，还是选择其中一款？请使用候选卡片选择，已有条件会继续保留。"
        ), ("selection",)
    return "请先选择要处理的商品，并说明需要准备文案、图片还是运营查询。", ("product",)


def observation_fallback(mode: TaskMode, observations: list[ToolSuccess]) -> str | None:
    """Explain observed unknowns without accepting an unsupported model answer."""
    if mode != "shopping":
        return None
    for result in reversed(observations):
        if result.tool_name == "quote_purchase_plan":
            quote = result.output
            if (
                isinstance(quote, Mapping)
                and type(quote.get("subtotal_minor")) is int
                and isinstance(quote.get("currency"), str)
                and all(quote.get(key) is None for key in (
                    "shipping_minor", "discount_minor", "total_minor"
                ))
            ):
                return (
                    "已取得商品报价。报价仅包含查询时的商品小计；"
                    "运费、优惠和最终应付总额仍需结算确认。"
                    "当前报价未预留库存，购买前需重新核对价格和现货。"
                )
            return None
        if result.tool_name not in {
            "get_product_detail", "search_products_filtered", "compare_products"
        }:
            continue
        output = result.output
        if not isinstance(output, Mapping):
            return None
        items = output.get("items")
        if result.tool_name != "get_product_detail":
            if isinstance(items, (tuple, list)) and not items:
                return (
                    "本次查询没有匹配商品。您可以调整预算、佩戴方式或其他筛选条件，"
                    "再查询当前商品。"
                )
            if isinstance(items, (tuple, list)) and items and all(
                isinstance(item, Mapping)
                and all(
                    key in item for key in ("product_id", "sku", "name", "price_minor", "currency")
                )
                for item in items
            ):
                label = "比较结果" if result.tool_name == "compare_products" else "商品候选"
                return (
                    f"已查询到{label}，当前价格和公开规格请查看下方卡片。"
                    "您可以选定一款继续核对；没有提供的规格保留未知。"
                )
            return None
        specifications = output.get("specifications")
        if (
            not isinstance(specifications, Mapping)
            or specifications.get("product_type") != "headphones"
        ):
            return None
        missing = [
            label for field, label in (("weight_g", "重量"), ("battery_hours", "续航"))
            if field in specifications and specifications[field] is None
        ]
        if missing:
            name = output.get("name")
            subject = _plain(name[:80]) if isinstance(name, str) else "这款商品"
            return (
                f"已查询到{subject}的商品详情。当前公开规格中的{'、'.join(missing)}未知，"
                "请查看下方详情卡片；尚不能据此确认它满足相应要求。"
            )
        return None
    return None
