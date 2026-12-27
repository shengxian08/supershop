"""Explicit purchase wording, with bounded references from durable conversation state."""

# ruff: noqa: RUF001

import re
from dataclasses import dataclass
from uuid import UUID

from ecommerce_agent.agent.models.references import SessionReferences

_PREFIX = r"(?:请帮我|请给我|帮我|给我|我想要|我想|我要|想要|想|要|现在|立刻|请)?(?:直接|立即)?"
_UNITS = r"[件个台把副双本条套张支瓶盒包款]"
_NUMBER = r"[0-9零一二三四五六七八九十百千万两]+"
_REFERENCE = rf"(?:(?:这|那){_UNITS}(?:商品|产品)?|它|刚才(?:这|那){_UNITS}(?:商品|产品)?)"
_PATTERN = re.compile(
    rf" *{_PREFIX} *(?:购买|买|下单) *"
    rf"(?:(?P<before>{_NUMBER}) *{_UNITS} *)?"
    r"(?P<query>[\u4e00-\u9fffA-Za-z0-9（）()_\- ]{1,100}?) *"
    rf"(?:(?P<after>{_NUMBER}) *{_UNITS})? *[。！!]? *"
)
_LEADING_REFERENCE = re.compile(
    rf" *(?:就是|就)?(?P<reference>{_REFERENCE}) *[，,]? *(?:购买|买|下单) *"
    rf"(?P<quantity>{_NUMBER}) *{_UNITS} *[。！!]? *"
)
_CONFIRM_QUANTITY = re.compile(
    rf" *(?:(?:是的|对的|对|好的|好|确认) *[，,]? *)?(?:只要|要)? *"
    rf"(?P<quantity>{_NUMBER}) *{_UNITS} *[。！!]? *"
)
_FORBIDDEN = re.compile(
    r"不|别|勿|莫|无须|无需|如果|假如|假设|要是|若|除非|只要|只在|等到|的话|才|就|有货|没货|否则"
    r"|和|与|及|或|还是|再|并|但|各|还有|也要|也买|跟|加|同时|连同|顺便"
    r"|(?<![A-Za-z])(?:and|or|if|unless|not|without|except)(?![A-Za-z])",
    re.IGNORECASE,
)
_QUERY_ACTION = re.compile(rf"买|购买|下单|{_NUMBER} *{_UNITS}")
_QUANTITIES = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5}


@dataclass(frozen=True, slots=True)
class PurchaseIntent:
    query: str
    quantity: int
    product_id: UUID | None = None


def _quantity(value: str) -> int:
    return int(value) if value.isascii() and value.isdecimal() else _QUANTITIES.get(value, 0)


def parse_purchase_quantity_reply(message: str) -> int | None:
    """Recognize an explicit quantity; this alone never grants purchase authority."""
    match = _CONFIRM_QUANTITY.fullmatch(message) if len(message) <= 160 else None
    quantity = _quantity(match["quantity"]) if match is not None else 0
    return quantity if 1 <= quantity <= 5 else None


def parse_purchase_intent(message: str) -> PurchaseIntent | None:
    """Accept one direct request; unsupported wording never authorizes a payment."""
    if not isinstance(message, str) or len(message) > 160:
        return None
    leading = _LEADING_REFERENCE.fullmatch(message)
    if leading is not None:
        message = f"买{leading['reference']}{leading['quantity']}件"
    elif message.startswith("就买") or message.startswith("就购买"):
        message = message[1:]
    if _FORBIDDEN.search(message):
        return None
    match = _PATTERN.fullmatch(message)
    if match is None:
        return None
    query = match.group("query").strip()
    values = [value for value in (match.group("before"), match.group("after")) if value]
    if re.fullmatch(_REFERENCE, query):
        query = "这个"
    else:
        query = re.sub(rf"^(?:这|那){_UNITS} *", "", query)
    if len(query) < 2 or len(values) > 1 or _QUERY_ACTION.search(query):
        return None
    quantity = 1
    if values:
        value = values[0]
        quantity = _quantity(value)
    if not 1 <= quantity <= 5:
        return None
    return PurchaseIntent(query, quantity)


def resolve_purchase_intent(
    message: str,
    references: SessionReferences,
    *,
    previous_message: str | None = None,
    previous_purchase_completed: bool = False,
    previous_references: SessionReferences | None = None,
) -> PurchaseIntent | None:
    """Resolve only user intent and trusted IDs; current price/access checks stay in the DB.

    Quantity replies can continue the immediately preceding explicit purchase, never
    a recommendation or a completed checkout. Assistant prose supplies no authority.
    """
    intent = parse_purchase_intent(message)
    if intent is None:
        quantity = parse_purchase_quantity_reply(message)
        if quantity is None or previous_purchase_completed or previous_message is None:
            return None
        previous = parse_purchase_intent(previous_message)
        if previous is None:
            return None
        if previous.query == "这个":
            # A failed buying turn can observe other products. Only the references
            # at that request's start describe what its original pronoun meant.
            if previous_references is None:
                return None
            references = previous_references
        intent = PurchaseIntent(previous.query, quantity)
    if intent.query != "这个":
        return intent
    if references.products_truncated:
        return None
    selected = references.focused_product_id
    if (
        selected is None and references.last_turn_intent == "product_detail"
        and len(references.product_ids) == 1 and not references.products_truncated
    ):
        selected = references.product_ids[0]
    if selected is not None:
        return PurchaseIntent(intent.query, intent.quantity, selected)
    if references.candidates_truncated:
        return None
    if selected is None:
        selected = references.selected_product_id
    if selected is None:
        candidates = references.candidate_product_ids or references.product_ids
        if (
            references.products_truncated or references.candidates_truncated
            or len(candidates) != 1
        ):
            return None
        selected = candidates[0]
    return PurchaseIntent(intent.query, intent.quantity, selected)
