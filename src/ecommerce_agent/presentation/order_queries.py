# ruff: noqa: RUF001
"""Order-query scope comes from checked fact paths, never a projected list offset."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from ecommerce_agent.presentation.customer_text import _plain, readable_money
from ecommerce_agent.presentation.models import (
    CustomerOrdersBlock,
    OrderDetailBlock,
    OrderStatusBlock,
    Presentation,
    PresentationBlock,
)
from ecommerce_agent.presentation.task_models import TaskFact, TaskOutcomeBlock
from ecommerce_agent.tools.contracts import ToolSuccess

OWN_ORDER_READS = frozenset(
    {
        "list_customer_orders",
        "get_order",
        "get_order_status",
        "get_aftersales_context",
    }
)
_ORDER_STATUS = {
    "pending_payment": "待付款",
    "paid": "已付款",
    "processing": "处理中",
    "shipped": "已发货",
    "delivered": "已送达",
    "cancelled": "已取消",
    "refund_pending": "退款处理中",
    "refunded": "已退款",
}
_SHIPMENT_STATUS = {
    "label_created": "运单已创建",
    "in_transit": "运输中",
    "out_for_delivery": "派送中",
    "delivered": "已签收",
    "exception": "物流异常",
}
_CASE_STATUS = {
    "requested": "已提交，等待审核",
    "approved": "已批准",
    "rejected": "已拒绝",
    "return_required": "等待退货",
    "refund_pending": "退款处理中",
    "refunded": "已退款",
}


def _aliases(row: Mapping[str, object]) -> set[tuple[str, str]]:
    return {
        (key, value)
        for key in ("order_id", "order_no")
        if isinstance(value := row.get(key), str) and value
    }


def order_identity_matches(
    first: Mapping[str, object],
    second: Mapping[str, object],
) -> bool:
    """An alias can join reads only while every supplied identity field agrees."""
    left, right = _aliases(first), _aliases(second)
    return bool(left.intersection(right)) and all(
        len({value for key, value in left | right if key == field_}) <= 1
        for field_ in ("order_id", "order_no")
    )


def order_fact_row(
    fact: TaskFact,
    observations: Sequence[ToolSuccess],
) -> Mapping[str, object] | None:
    """Resolve the order enclosing the exact original scalar witness, including nested items."""
    source = next(
        (
            result
            for result in observations
            if result.tool_call_id == fact.tool_call_id
            and result.tool_name == fact.tool_name
            and result.tool_name in OWN_ORDER_READS
        ),
        None,
    )
    if source is None:
        return None
    value: object = source.output
    order: Mapping[str, object] | None = None
    try:
        for part in fact.path.split("."):
            if isinstance(value, Mapping):
                if order is None and _aliases(value):
                    order = value
                value = value[part]
            elif isinstance(value, (tuple, list)) and part.isdecimal():
                value = value[int(part)]
            else:
                return None
    except (KeyError, IndexError):
        return None
    return order if type(value) is type(fact.value) and value == fact.value else None


@dataclass
class OrderQueryRow:
    """Internal merged view. It never changes the stored tool result or fact paths."""

    values: dict[str, object] = field(default_factory=dict)
    status_read: bool = False
    context: Mapping[str, object] | None = None


def order_query_rows(
    facts: Sequence[TaskFact],
    observations: Sequence[ToolSuccess],
) -> list[OrderQueryRow]:
    selected: list[Mapping[str, object]] = []
    for fact in facts:
        source_row = order_fact_row(fact, observations)
        if source_row is not None:
            selected.append(source_row)
    rows: list[OrderQueryRow] = []
    for result in observations:
        if result.tool_name not in OWN_ORDER_READS or not isinstance(result.output, Mapping):
            continue
        items = result.output.get("items")
        candidates = (
            items
            if result.tool_name == "list_customer_orders" and isinstance(items, (tuple, list))
            else (result.output,)
        )
        for candidate in candidates:
            if not isinstance(candidate, Mapping):
                continue
            if not any(order_identity_matches(candidate, source) for source in selected):
                continue
            row = next(
                (item for item in rows if order_identity_matches(item.values, candidate)), None
            )
            if row is None:
                row = OrderQueryRow()
                rows.append(row)
            row.values.update(candidate)
            if result.tool_name == "get_order_status":
                row.status_read = True
            elif result.tool_name == "get_aftersales_context":
                row.context = candidate
    return rows


def _text(value: object, default: str = "尚未取得") -> str:
    return value.replace("\r", " ") if isinstance(value, str) and value else default


def _products(row: Mapping[str, object]) -> str:
    items = row.get("items")
    names = (
        [
            _text(item.get("product_name_snapshot"))
            + (f" × {item['quantity']}" if type(item.get("quantity")) is int else "")
            for item in items
            if isinstance(item, Mapping)
        ]
        if isinstance(items, (tuple, list))
        else []
    )
    if not names:
        summaries = row.get("item_names")
        names = (
            [name for name in summaries if isinstance(name, str)]
            if isinstance(summaries, (tuple, list))
            else []
        )
    return "、".join(names) or "尚未取得商品明细"


def _logistics(row: OrderQueryRow, failed: bool) -> str:
    if not row.status_read:
        return "尚未取得物流信息" if failed else "尚未查询物流"
    if "shipment" not in row.values:
        return "尚未取得可靠物流信息"
    shipment = row.values.get("shipment")
    if shipment is None:
        status = row.values.get("status")
        return "待发货（暂无物流记录）" if status in {"paid", "processing"} else "暂无物流记录"
    if not isinstance(shipment, Mapping):
        return "尚未取得可靠物流信息"
    state = _SHIPMENT_STATUS.get(str(shipment.get("status")), "物流状态待确认")
    parts = [state]
    event = shipment.get("latest_event")
    if isinstance(event, Mapping):
        parts.extend(
            _text(event.get(key), "") for key in ("location", "description", "occurred_at")
        )
    parts.extend(_text(shipment.get(key), "") for key in ("carrier", "tracking_number"))
    estimated = shipment.get("estimated_delivery_at")
    if isinstance(estimated, str) and estimated:
        parts.append("预计送达：" + estimated)
    return "；".join(part for part in parts if part)


def compose_order_query(
    facts: Sequence[TaskFact],
    observations: Sequence[ToolSuccess],
    *,
    failed: bool = False,
) -> tuple[str, str]:
    rows = order_query_rows(facts, observations)
    if not rows:
        text = "尚未取得可核对的目标订单，请提供本人订单号或选择具体订单。"
        return text, text
    summary = "已核对以下订单。"
    lines = [
        summary,
        "",
        "| 订单号 | 商品 | 金额 | 订单状态 | 物流进度 | 下单时间 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        value = row.values
        amount = value.get("total_amount_minor")
        cells = (
            _text(value.get("order_no"), "订单号尚未取得"),
            _products(value),
            readable_money(amount, value.get("currency")) if type(amount) is int else "尚未取得",
            _ORDER_STATUS.get(str(value.get("status")), "状态待确认"),
            _logistics(row, failed),
            _text(value.get("created_at")),
        )
        lines.append("| " + " | ".join(_plain(cell) for cell in cells) + " |")
    last_page = next(
        (
            result.output
            for result in reversed(observations)
            if result.tool_name == "list_customer_orders" and isinstance(result.output, Mapping)
        ),
        None,
    )
    if isinstance(last_page, Mapping) and last_page.get("has_more") is True:
        lines.extend(["", "当前展示已查询范围内的匹配订单，后续订单尚未查询。"])
    for row in rows:
        if row.context is None:
            continue
        cases = row.context.get("cases")
        if not isinstance(cases, (list, tuple)):
            continue
        identity = _plain(_text(row.values.get("order_no"), "该订单"))
        if not cases:
            lines.extend(
                [
                    "",
                    identity + "：本次查询未查到已提交的售后申请记录，"
                    "订单付款状态不能代替退款进度。",
                ]
            )
        else:
            labels = [
                _CASE_STATUS.get(str(case.get("status")), "申请状态待确认")
                for case in cases
                if isinstance(case, Mapping)
            ]
            lines.extend(["", identity + "：本次查询的申请状态：" + "；".join(labels) + "。"])
    if failed:
        lines.extend(["", "本轮部分订单或物流查询失败，未取得的信息仍需重新查询。"])
        summary += " 部分查询失败。"
    return "\n".join(lines), summary


def scope_order_query_presentation(
    presentation: Presentation | None,
    task: TaskOutcomeBlock,
    observations: Sequence[ToolSuccess],
) -> Presentation | None:
    """Filter visible rows after verification while leaving evidence offsets immutable."""
    if presentation is None or task.data.intent not in {"order_lookup", "tracking"}:
        return presentation
    rows = order_query_rows(task.data.facts, observations)
    if not rows:
        return presentation
    blocks: list[PresentationBlock] = []
    for block in presentation.blocks:
        if isinstance(block, CustomerOrdersBlock):
            items = tuple(
                item
                for item in block.data.items
                if any(
                    order_identity_matches(
                        {"order_id": str(item.order_id), "order_no": item.order_no},
                        row.values,
                    )
                    for row in rows
                )
            )
            if items:
                blocks.append(
                    block.model_copy(
                        update={
                            "data": block.data.model_copy(
                                update={
                                    "items": items,
                                    "intent": task.data.intent,
                                }
                            )
                        }
                    )
                )
        elif not isinstance(block, (OrderDetailBlock, OrderStatusBlock)) or any(
            order_identity_matches({"order_no": block.data.order_no}, row.values) for row in rows
        ):
            blocks.append(block)
    return presentation.model_copy(update={"blocks": tuple(blocks)})
