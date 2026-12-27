"""Read current public product fields and available stock in one short transaction."""

from typing import cast
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from ecommerce_agent.commerce.purchasing import PurchaseError, scope
from ecommerce_agent.commerce.shopping import (
    Category,
    CompareProducts,
    ProductFact,
    ProductFacts,
    ProductFilter,
    ProductSpecifications,
    PurchasePlan,
    PurchaseQuote,
    UseCase,
    calculate_quote,
    normalize_product_filter,
    read_published_specifications,
)
from ecommerce_agent.execution.trace import traced
from ecommerce_agent.infrastructure.database.models import ProductRow
from ecommerce_agent.infrastructure.database.purchasing import PostgresPurchasingRepository, _safe
from ecommerce_agent.infrastructure.database.purchasing_models import InventoryRow
from ecommerce_agent.modules.catalog.management import ProductImageReference
from ecommerce_agent.security.actor import ActorContext

_IMAGES = TypeAdapter(tuple[ProductImageReference, ...])

# Discovery/ranking vocabulary describes relevance, never published specifications.
# A match can make a product worth inspecting; it cannot establish a hard facet.
_USE_CASE_TERMS: dict[UseCase, tuple[str, ...]] = {
    "commute": ("通勤", "地铁", "公交", "commute", "commuting", "耳机", "headphone"),
    "office": (
        "办公", "键盘", "桌灯", "台灯", "桌面", "充电", "office", "keyboard",
        "desk lamp", "desk light", "charger",
    ),
    "sport": ("运动", "跑步", "健身", "sport", "running", "workout", "fitness"),
    "travel": ("旅行", "出行", "旅途", "便携", "行李", "travel", "portable", "luggage"),
    "home": ("居家", "家用", "客厅", "卧室", "home", "living room", "bedroom"),
    "gaming": ("游戏", "电竞", "gaming", "game", "低延迟", "low latency"),
}


class AgentShoppingService:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._db = PostgresPurchasingRepository(sessions)

    @_safe
    @traced("business", "按实际筛选条件检索商品", inputs=("input",))
    async def search(self, actor: ActorContext, input: ProductFilter) -> ProductFacts:
        return await self._read(actor, input=normalize_product_filter(input))

    @_safe
    @traced("business", "比较当前商品事实")
    async def compare(self, actor: ActorContext, input: CompareProducts) -> ProductFacts:
        result = await self._read(actor, ids=input.product_ids)
        if {p.product_id for p in result.items} != set(input.product_ids):
            raise PurchaseError("PRODUCT_UNAVAILABLE")
        by_id = {p.product_id: p for p in result.items}
        return result.model_copy(
            update={
                "items": tuple(by_id[id_] for id_ in dict.fromkeys(input.product_ids)),
            }
        )

    @_safe
    @traced("business", "按当前价格计算报价")
    async def quote(self, actor: ActorContext, input: PurchasePlan) -> PurchaseQuote:
        result = await self._read(actor, ids=tuple(line.product_id for line in input.lines))
        try:
            return calculate_quote(input, list(result.items))
        except ValueError:
            raise PurchaseError("INVALID_PURCHASE") from None

    @traced("db", "SQL 查询商品、库存与规格", inputs=("input",))
    async def _read(
        self, actor: ActorContext, *, input: ProductFilter | None = None, ids: tuple[UUID, ...] = ()
    ) -> ProductFacts:
        who = scope(actor)
        async with self._db._transaction() as session:
            await self._db._customer(session, who)
            available = func.coalesce(InventoryRow.on_hand - InventoryRow.reserved, 0)
            statement = (
                select(ProductRow, available)
                .outerjoin(
                    InventoryRow,
                    (InventoryRow.tenant_id == ProductRow.tenant_id)
                    & (InventoryRow.product_id == ProductRow.id),
                )
                .where(
                    ProductRow.tenant_id == actor.tenant_id,
                    ProductRow.is_active.is_(True),
                    ProductRow.archived_at.is_(None),
                )
            )
            limit = 20
            spec_filter = input is not None and _has_specification_filter(input)
            spec_sort = input is not None and input.sort_by in {"weight_asc", "battery_desc"}
            terms = _discovery_terms(input) if input else ()
            relevance_sort = bool(
                input and input.sort_by == "recommended" and (terms or input.preferred_use_case)
            )
            sourced_discovery = bool(input and terms and input.preferred_use_case)
            if ids:
                statement = statement.where(ProductRow.id.in_(ids))
            elif input:
                limit = input.limit
                if terms:
                    discovery = [_public_text_contains(term) for term in terms]
                    if input.preferred_use_case is not None:
                        discovery.append(ProductRow.specifications.contains(
                            {"use_cases": [input.preferred_use_case]},
                        ))
                    statement = statement.where(or_(*discovery))
                for term in input.exclude_terms:
                    statement = statement.where(~_public_text_contains(term))
                if input.category:
                    statement = statement.where(ProductRow.category == input.category)
                if input.currency:
                    statement = statement.where(ProductRow.currency == input.currency)
                if input.min_price_minor is not None:
                    statement = statement.where(ProductRow.price_minor >= input.min_price_minor)
                if input.max_price_minor is not None:
                    statement = statement.where(ProductRow.price_minor <= input.max_price_minor)
                if input.available_only:
                    statement = statement.where(available > 0)
                # These are safe candidate prefilters, not specification validation.
                # Never cast legacy JSON: only the shared typed reader decides which
                # claims have valid provenance and can satisfy a hard condition.
                for field in ("product_type", "wearing_style", "noise_cancelling"):
                    value = getattr(input, field)
                    if value is not None:
                        statement = statement.where(
                            ProductRow.specifications.contains({field: value})
                        )
                if input.use_case is not None:
                    statement = statement.where(
                        ProductRow.specifications.contains({"use_cases": [input.use_case]})
                    )
                if input.sort_by == "price_asc":
                    statement = statement.order_by(ProductRow.price_minor.asc())
                elif input.sort_by == "price_desc":
                    statement = statement.order_by(ProductRow.price_minor.desc())
            statement = statement.order_by(ProductRow.sku, ProductRow.id)
            if not spec_filter and not spec_sort and not relevance_sort and not sourced_discovery:
                statement = statement.limit(limit + 1)
            rows: list[tuple[ProductRow, int, ProductSpecifications]] = []
            ranked: list[tuple[tuple[bool, int, int], ProductRow, int, ProductSpecifications]] = []
            # The DB enforces only a bounded JSON object, not the typed schema.
            # Stream candidates so normalization happens before pagination. Spec
            # and relevance ranking scan all matches but retain only limit+1 rows.
            # OR discovery uses one product query, so overlapping terms never
            # duplicate a product or consume multiple candidate slots.
            result = await session.stream(statement.execution_options(yield_per=128))
            try:
                position = 0
                async for product, stock in result:
                    specs = read_published_specifications(product.specifications)
                    if input and spec_filter and not _matches_specifications(specs, input):
                        continue
                    if (
                        input and sourced_discovery
                        and not _matches_discovery(product, specs, input)
                    ):
                        continue
                    if input and (spec_sort or relevance_sort):
                        rank = (
                            _specification_rank(specs, input, position) if spec_sort else
                            (False, -_relevance_score(product, specs, input), position)
                        )
                        ranked.append(
                            (rank, product, stock, specs)
                        )
                        ranked.sort(key=lambda item: item[0])
                        if len(ranked) > limit + 1:
                            ranked.pop()
                        position += 1
                    else:
                        rows.append((product, stock, specs))
                        if len(rows) == limit + 1:
                            break
            finally:
                await result.close()
            if spec_sort or relevance_sort:
                rows = [(product, stock, specs) for _, product, stock, specs in ranked]
            observed_at = await self._db._clock(session)
            items = tuple(
                ProductFact(
                    product_id=p.id,
                    sku=p.sku,
                    name=p.name,
                    description=p.description,
                    category=cast(Category, p.category),
                    price_minor=p.price_minor,
                    currency=p.currency,
                    available=stock,
                    product_version=p.version,
                    published_revision=p.published_revision,
                    observed_at=observed_at,
                    specifications=specs,
                    images=_IMAGES.validate_python(p.images),
                )
                for p, stock, specs in rows[:limit]
            )
            return ProductFacts(items=items, has_more=len(rows) > limit, observed_at=observed_at)


def _public_text_contains(term: str) -> ColumnElement[bool]:
    """Literal, case-insensitive substring matching over published customer text."""
    literal = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{literal}%"
    return or_(
        ProductRow.name.ilike(pattern, escape="\\"),
        ProductRow.sku.ilike(pattern, escape="\\"),
        ProductRow.description.ilike(pattern, escape="\\"),
        ProductRow.category.ilike(pattern, escape="\\"),
    )


def _discovery_terms(input: ProductFilter) -> tuple[str, ...]:
    return tuple(dict.fromkeys(
        value.strip().casefold() for value in (input.query, *input.query_terms) if value.strip()
    ))


def _matches_discovery(
    product: ProductRow, specs: ProductSpecifications, input: ProductFilter,
) -> bool:
    public_text = tuple(
        value.casefold() for value in
        (product.name, product.description, product.category, product.sku)
    )
    return (
        any(term in value for term in _discovery_terms(input) for value in public_text)
        or input.preferred_use_case in specs.use_cases
    )


def _relevance_score(
    product: ProductRow, specs: ProductSpecifications, input: ProductFilter,
) -> int:
    """Bounded public-evidence relevance; SKU contributes only the stable SQL tie order."""
    name, description, category = (
        value.casefold() for value in (product.name, product.description, product.category)
    )
    score = sum(
        8 if term in name else 4 if term in description else 2 if term in category else 0
        for term in _discovery_terms(input)
    )
    preferred = input.preferred_use_case
    if preferred is not None:
        if preferred in specs.use_cases:
            score += 120
        vocabulary = _USE_CASE_TERMS[preferred]
        if any(term in name for term in vocabulary):
            score += 40
        if any(term in description for term in vocabulary):
            score += 20
    return score


def _has_specification_filter(input: ProductFilter) -> bool:
    return bool(input.excluded_wearing_styles) or any(
        value is not None
        for value in (
            input.product_type,
            input.wearing_style,
            input.max_weight_g,
            input.min_battery_hours,
            input.noise_cancelling,
            input.use_case,
        )
    )


def _matches_specifications(specs: ProductSpecifications, input: ProductFilter) -> bool:
    for field in ("product_type", "wearing_style", "noise_cancelling"):
        expected = getattr(input, field)
        if expected is not None and getattr(specs, field) != expected:
            return False
    if input.excluded_wearing_styles and (
        specs.wearing_style is None or specs.wearing_style in input.excluded_wearing_styles
    ):
        return False
    if input.max_weight_g is not None and (
        specs.weight_g is None or specs.weight_g > input.max_weight_g
    ):
        return False
    if input.min_battery_hours is not None and (
        specs.battery_hours is None or specs.battery_hours < input.min_battery_hours
    ):
        return False
    return input.use_case is None or input.use_case in specs.use_cases


def _specification_rank(
    specs: ProductSpecifications,
    input: ProductFilter,
    position: int,
) -> tuple[bool, int, int]:
    if input.sort_by == "weight_asc":
        return specs.weight_g is None, specs.weight_g or 0, position
    return specs.battery_hours is None, -(specs.battery_hours or 0), position
