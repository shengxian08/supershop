"""Short PostgreSQL transactions serialize authorized, idempotent catalog commands."""

import hashlib
import json
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from functools import wraps
from typing import Any, cast
from uuid import UUID, uuid4

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select, text, tuple_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.shopping import read_published_specifications
from ecommerce_agent.infrastructure.database.models import (
    CatalogCommandReceiptRow,
    CatalogMembershipRow,
    CatalogProductDeletionRow,
    ImageAssetRow,
    ProductAuditEventRow,
    ProductDraftRow,
    ProductRow,
)
from ecommerce_agent.modules.catalog.management import (
    CatalogAccessView,
    CatalogAuditEvent,
    CatalogAuditPage,
    CatalogCommand,
    CatalogCursor,
    CatalogErrorCode,
    CatalogManagementError,
    CatalogMutationResult,
    CatalogOperation,
    CatalogProductPage,
    CatalogProductView,
    CatalogRemovalResult,
    CatalogRole,
    CatalogScope,
    CatalogStatus,
    ProductContent,
    ProductImageReference,
    encode_catalog_cursor,
    normalize_catalog_specifications,
    parse_product_category,
)

_PRODUCT_VIEW = TypeAdapter(CatalogProductView)
_IMAGES = TypeAdapter(tuple[ProductImageReference, ...])


def _safe_storage_errors[**P, T](
    operation: Callable[P, Awaitable[T]],
) -> Callable[P, Coroutine[Any, Any, T]]:
    @wraps(operation)
    async def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        failure: CatalogErrorCode
        try:
            return await operation(*args, **kwargs)
        except IntegrityError as error:
            cause = getattr(error.orig, "__cause__", None)
            constraint = getattr(cause, "constraint_name", None)
            failure = (
                "PRODUCT_SKU_CONFLICT"
                if constraint == "uq_products_tenant_sku"
                else "CATALOG_STORAGE_UNAVAILABLE"
            )
        except (SQLAlchemyError, ValidationError, OSError):
            failure = "CATALOG_STORAGE_UNAVAILABLE"
        # Outside both the handler and async context manager's __aexit__:
        # contextlib otherwise reattaches the original exception to the new one.
        raise CatalogManagementError(failure)

    return wrapped


def _snapshot(view: CatalogProductView) -> dict[str, object]:
    return cast(dict[str, object], _PRODUCT_VIEW.dump_python(view, mode="json"))


def _view(product: ProductRow, draft: ProductDraftRow | None) -> CatalogProductView:
    # Raw SQL and older importers may still create only a products row. Such rows
    # remain readable, and the first mutation materializes their working draft.
    content = draft if draft is not None else product
    revision = draft.revision if draft is not None else 1
    published_revision = product.published_revision
    if published_revision is None and product.is_active:
        published_revision = 1
    status: CatalogStatus = "draft"
    if product.archived_at is not None:
        status = "archived"
    elif product.is_active:
        status = "active"
    try:
        category = parse_product_category(content.category)
    except ValueError:
        raise CatalogManagementError("CATALOG_STORAGE_UNAVAILABLE") from None
    return CatalogProductView(
        product_id=product.id,
        sku=product.sku,
        name=content.name,
        description=content.description,
        price_minor=content.price_minor,
        currency=content.currency,
        category=category,
        status=status,
        version=product.version,
        draft_revision=revision,
        published_revision=published_revision,
        has_unpublished_changes=published_revision != revision,
        created_at=product.created_at,
        updated_at=product.updated_at,
        archived_at=product.archived_at,
        images=_IMAGES.validate_python(content.images),
        specifications=read_published_specifications(
            draft.specifications if draft is not None and draft.specifications is not None
            else product.specifications
        ).model_dump(mode="json", exclude_defaults=True),
    )


def _fingerprint(command: CatalogCommand) -> str:
    content = asdict(command.content) if command.content is not None else None
    if content is not None and command.content is not None:
        if command.content.images is None:
            content.pop("images")  # Preserve pre-image request fingerprints exactly.
        else:
            content["images"] = _IMAGES.dump_python(command.content.images, mode="json")
        if command.content.category is None:
            content.pop("category")  # Preserve fingerprints for requests before categories.
        if command.content.specifications is None:
            content.pop("specifications")  # Preserve requests from before editable specifications.
    payload = {
        "operation": command.operation,
        "product_id": str(command.product_id) if command.product_id else None,
        "expected_version": command.expected_version,
        "sku": command.sku,
        "content": content,
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    ).hexdigest()


def _lock_key(scope: CatalogScope, request_id: UUID) -> int:
    payload = json.dumps(
        [
            "catalog-command",
            str(scope.tenant_id),
            str(scope.customer_id),
            scope.actor_subject,
            str(request_id),
        ],
        separators=(",", ":"),
    )
    return int.from_bytes(hashlib.sha256(payload.encode("utf-8")).digest()[:8], "big", signed=True)


class SqlAlchemyCatalogManagementRepository:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @_safe_storage_errors
    async def get_access(self, scope: CatalogScope) -> CatalogAccessView:
        async with self._transaction() as session:
            role = await session.scalar(
                select(CatalogMembershipRow.role).where(
                    CatalogMembershipRow.tenant_id == scope.tenant_id,
                    CatalogMembershipRow.customer_id == scope.customer_id,
                    CatalogMembershipRow.actor_subject == scope.actor_subject,
                    CatalogMembershipRow.is_active.is_(True),
                )
            )
        # This UI hint never replaces authorization in the command transaction.
        return CatalogAccessView(
            cast(CatalogRole, role) if role in {"catalog_manager", "catalog_editor"} else None
        )

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        async with self._session_factory.begin() as session:
            await session.execute(text("SET LOCAL lock_timeout = '5s'"))
            await session.execute(text("SET LOCAL statement_timeout = '5s'"))
            yield session

    async def _authorize(
        self,
        session: AsyncSession,
        scope: CatalogScope,
        *,
        manager: bool = False,
    ) -> None:
        grant = (
            await session.execute(
                select(CatalogMembershipRow)
                .where(
                    CatalogMembershipRow.tenant_id == scope.tenant_id,
                    CatalogMembershipRow.customer_id == scope.customer_id,
                    CatalogMembershipRow.actor_subject == scope.actor_subject,
                )
                .with_for_update(read=True)
            )
        ).scalar_one_or_none()
        allowed_roles = {"catalog_manager"} if manager else {"catalog_manager", "catalog_editor"}
        if grant is None or not grant.is_active or grant.role not in allowed_roles:
            raise CatalogManagementError("FORBIDDEN")

    @_safe_storage_errors
    async def execute(self, scope: CatalogScope, command: CatalogCommand) -> CatalogMutationResult:
        async with self._transaction() as session:
            return await self.execute_in_transaction(session, scope, command)

    async def execute_in_transaction(
        self, session: AsyncSession, scope: CatalogScope, command: CatalogCommand
    ) -> CatalogMutationResult:
        """Use the caller's transaction; authorization, command, audit and receipt stay together."""
        fingerprint = _fingerprint(command)
        # Shared grant locks allow concurrent commands, but revocation waits
        # for this authorized transaction; subsequent requests see revocation.
        await self._authorize(
            session,
            scope,
            manager=command.operation
            in {
                "publish",
                "unpublish",
                "archive",
            },
        )
        await session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": _lock_key(scope, command.client_request_id)},
        )
        if await session.get(CatalogProductDeletionRow, (
            scope.tenant_id, scope.customer_id, scope.actor_subject, command.client_request_id,
        )) is not None:
            raise CatalogManagementError("IDEMPOTENCY_CONFLICT")
        receipt = await session.get(
            CatalogCommandReceiptRow,
            (
                scope.tenant_id,
                scope.customer_id,
                scope.actor_subject,
                command.client_request_id,
            ),
        )
        if receipt is not None:
            if receipt.request_fingerprint != fingerprint:
                raise CatalogManagementError("IDEMPOTENCY_CONFLICT")
            return CatalogMutationResult(
                _PRODUCT_VIEW.validate_python(receipt.result_snapshot),
                cast(CatalogOperation, receipt.operation),
                command.client_request_id,
                True,
            )
        now = datetime.now(UTC)
        before: CatalogProductView | None = None
        if command.operation == "create":
            product, draft = await self._create(session, scope, command, now)
        else:
            product, draft = await self._load_for_update(session, scope, command)
            before = _view(product, draft)
            self._change(product, draft, command, now)
            if command.operation in {"update", "publish"}:
                await self._validate_images(
                    session, scope, _IMAGES.validate_python(draft.images)
                )
        await session.flush()
        after = _view(product, draft)
        snapshot = _snapshot(after)
        session.add(
            ProductAuditEventRow(
                tenant_id=scope.tenant_id,
                id=uuid4(),
                product_id=product.id,
                actor_subject=scope.actor_subject,
                client_request_id=command.client_request_id,
                trace_id=command.trace_id,
                operation=command.operation,
                version=product.version,
                before_snapshot=_snapshot(before) if before is not None else None,
                after_snapshot=snapshot,
                occurred_at=now,
            )
        )
        session.add(
            CatalogCommandReceiptRow(
                tenant_id=scope.tenant_id,
                customer_id=scope.customer_id,
                actor_subject=scope.actor_subject,
                client_request_id=command.client_request_id,
                product_id=product.id,
                operation=command.operation,
                request_fingerprint=fingerprint,
                result_snapshot=snapshot,
                created_at=now,
            )
        )
        await session.flush()
        return CatalogMutationResult(after, command.operation, command.client_request_id)

    async def _validate_images(
        self,
        session: AsyncSession,
        scope: CatalogScope,
        images: tuple[ProductImageReference, ...],
    ) -> None:
        if not images:
            return
        ids = {image.asset_id for image in images}
        rows = (
            await session.scalars(
                select(ImageAssetRow.id)
                .where(
                    ImageAssetRow.tenant_id == scope.tenant_id,
                    ImageAssetRow.id.in_(ids),
                    ImageAssetRow.status == "ready",
                )
                .order_by(ImageAssetRow.id)
                .with_for_update(read=True)
            )
        ).all()
        if set(rows) != ids:
            raise CatalogManagementError("INVALID_CATALOG_INPUT")

    async def _create(
        self,
        session: AsyncSession,
        scope: CatalogScope,
        command: CatalogCommand,
        now: datetime,
    ) -> tuple[ProductRow, ProductDraftRow]:
        assert command.content is not None and command.sku is not None
        content = asdict(command.content)
        specifications = content.pop("specifications")
        content["category"] = command.content.category or "other"
        content["images"] = _IMAGES.dump_python(command.content.images or (), mode="json")
        await self._validate_images(session, scope, command.content.images or ())
        product = ProductRow(
            tenant_id=scope.tenant_id,
            id=uuid4(),
            sku=command.sku,
            is_active=False,
            version=1,
            published_revision=None,
            created_at=now,
            updated_at=now,
            specifications=specifications or {},
            **content,
        )
        session.add(product)
        await session.flush()
        draft = ProductDraftRow(
            tenant_id=scope.tenant_id, product_id=product.id, revision=1, updated_at=now,
            specifications=specifications, **content
        )
        session.add(draft)
        return product, draft

    async def _load_for_update(
        self,
        session: AsyncSession,
        scope: CatalogScope,
        command: CatalogCommand,
    ) -> tuple[ProductRow, ProductDraftRow]:
        product = (
            await session.execute(
                select(ProductRow)
                .where(
                    ProductRow.tenant_id == scope.tenant_id,
                    ProductRow.id == command.product_id,
                )
                .with_for_update()
            )
        ).scalar_one_or_none()
        if product is None:
            raise CatalogManagementError("PRODUCT_NOT_FOUND")
        if product.version != command.expected_version:
            raise CatalogManagementError("PRODUCT_VERSION_CONFLICT")
        if product.archived_at is not None or product.version >= 9_000_000_000_000:
            raise CatalogManagementError("PRODUCT_STATE_CONFLICT")
        draft = await session.get(ProductDraftRow, (scope.tenant_id, product.id))
        if draft is None:
            draft = ProductDraftRow(
                tenant_id=scope.tenant_id,
                product_id=product.id,
                name=product.name,
                description=product.description,
                price_minor=product.price_minor,
                currency=product.currency,
                category=product.category,
                images=product.images,
                revision=1,
                updated_at=product.updated_at,
            )
            session.add(draft)
        if product.is_active and product.published_revision is None:
            product.published_revision = 1
        return product, draft

    def _change(
        self,
        product: ProductRow,
        draft: ProductDraftRow,
        command: CatalogCommand,
        now: datetime,
    ) -> None:
        if command.operation == "update":
            assert command.content is not None
            draft.name = command.content.name
            draft.description = command.content.description
            draft.price_minor = command.content.price_minor
            draft.currency = command.content.currency
            if command.content.category is not None:
                draft.category = command.content.category
            if command.content.images is not None:
                draft.images = _IMAGES.dump_python(command.content.images, mode="json")
            if command.content.specifications is not None:
                draft.specifications = command.content.specifications
            draft.revision += 1
            draft.updated_at = now
        elif command.operation == "publish":
            if product.is_active and product.published_revision == draft.revision:
                raise CatalogManagementError("PRODUCT_STATE_CONFLICT")
            # Imported legacy rows also pass current publish-time validation.
            content = ProductContent(
                draft.name, draft.description, draft.price_minor, draft.currency
            )
            product.name = content.name
            product.description = content.description
            product.price_minor = content.price_minor
            product.currency = content.currency
            product.category = draft.category
            product.images = list(draft.images)
            product.specifications = normalize_catalog_specifications(
                draft.specifications if draft.specifications is not None else product.specifications
            )
            product.is_active = True
            product.published_revision = draft.revision
        elif command.operation == "unpublish":
            if not product.is_active:
                raise CatalogManagementError("PRODUCT_STATE_CONFLICT")
            product.is_active = False
        elif command.operation == "archive":
            product.is_active = False
            product.archived_at = now
        product.version += 1
        product.updated_at = now

    @_safe_storage_errors
    async def remove_product(
        self, scope: CatalogScope, product_id: UUID, expected_version: int,
        client_request_id: UUID, trace_id: UUID,
    ) -> CatalogRemovalResult:
        async with self._transaction() as session:
            await self._authorize(session, scope, manager=True)
            await session.execute(text("SELECT pg_advisory_xact_lock(:key)"),
                                  {"key": _lock_key(scope, client_request_id)})
            key = (scope.tenant_id, scope.customer_id, scope.actor_subject, client_request_id)
            if await session.get(CatalogCommandReceiptRow, key) is not None:
                raise CatalogManagementError("IDEMPOTENCY_CONFLICT")
            previous = await session.get(CatalogProductDeletionRow, key)
            if previous is not None:
                if (previous.product_id != product_id
                        or previous.expected_version != expected_version):
                    raise CatalogManagementError("IDEMPOTENCY_CONFLICT")
                return CatalogRemovalResult(product_id, client_request_id,
                                            previous.product_version, replayed=True)
            product = await session.get(ProductRow, (scope.tenant_id, product_id),
                                        with_for_update=True)
            if product is None or await self._is_removed(session, scope, product_id):
                raise CatalogManagementError("PRODUCT_NOT_FOUND")
            if product.version != expected_version:
                raise CatalogManagementError("PRODUCT_VERSION_CONFLICT")
            draft = await session.get(ProductDraftRow, (scope.tenant_id, product_id))
            before = _snapshot(_view(product, draft))
            now = datetime.now(UTC)
            product.is_active = False
            if product.archived_at is None:
                product.archived_at = now
            product.version += 1
            product.updated_at = now
            session.add(CatalogProductDeletionRow(
                tenant_id=scope.tenant_id, customer_id=scope.customer_id,
                actor_subject=scope.actor_subject, client_request_id=client_request_id,
                product_id=product_id, expected_version=expected_version,
                product_version=product.version, trace_id=trace_id,
                deleted_at=now, before_snapshot=before,
            ))
            await session.flush()
            return CatalogRemovalResult(product_id, client_request_id, product.version)

    async def _is_removed(
        self, session: AsyncSession, scope: CatalogScope, product_id: UUID,
    ) -> bool:
        return await session.scalar(select(CatalogProductDeletionRow.product_id).where(
            CatalogProductDeletionRow.tenant_id == scope.tenant_id,
            CatalogProductDeletionRow.product_id == product_id,
        )) is not None

    @_safe_storage_errors
    async def list_products(
        self,
        scope: CatalogScope,
        limit: int,
        cursor: CatalogCursor | None,
    ) -> CatalogProductPage:
        async with self._transaction() as session:
            await self._authorize(session, scope)
            statement = (
                select(ProductRow, ProductDraftRow)
                .outerjoin(
                    ProductDraftRow,
                    (ProductDraftRow.tenant_id == ProductRow.tenant_id)
                    & (ProductDraftRow.product_id == ProductRow.id),
                )
                .where(ProductRow.tenant_id == scope.tenant_id, ~select(
                    CatalogProductDeletionRow.product_id,
                ).where(CatalogProductDeletionRow.tenant_id == ProductRow.tenant_id,
                        CatalogProductDeletionRow.product_id == ProductRow.id).exists())
            )
            if cursor is not None:
                statement = statement.where(
                    tuple_(ProductRow.created_at, ProductRow.id)
                    > (cursor.occurred_at, cursor.item_id)
                )
            rows = (
                await session.execute(
                    statement.order_by(ProductRow.created_at, ProductRow.id).limit(limit + 1)
                )
            ).all()
            has_more = len(rows) > limit
            next_cursor = (
                encode_catalog_cursor(
                    scope,
                    CatalogCursor(
                        rows[limit - 1][0].created_at,
                        rows[limit - 1][0].id,
                    ),
                )
                if has_more
                else None
            )
            return CatalogProductPage(
                tuple(_view(product, draft) for product, draft in rows[:limit]),
                has_more,
                next_cursor,
            )

    @_safe_storage_errors
    async def get_product(self, scope: CatalogScope, product_id: UUID) -> CatalogProductView:
        async with self._transaction() as session:
            await self._authorize(session, scope)
            row = (
                await session.execute(
                    select(ProductRow, ProductDraftRow)
                    .outerjoin(
                        ProductDraftRow,
                        (ProductDraftRow.tenant_id == ProductRow.tenant_id)
                        & (ProductDraftRow.product_id == ProductRow.id),
                    )
                    .where(ProductRow.tenant_id == scope.tenant_id, ProductRow.id == product_id)
                )
            ).one_or_none()
            if row is None or await self._is_removed(session, scope, product_id):
                raise CatalogManagementError("PRODUCT_NOT_FOUND")
            return _view(row[0], row[1])

    @_safe_storage_errors
    async def list_audit(
        self,
        scope: CatalogScope,
        product_id: UUID,
        limit: int,
        cursor: CatalogCursor | None,
    ) -> CatalogAuditPage:
        async with self._transaction() as session:
            await self._authorize(session, scope)
            exists = await session.scalar(
                select(ProductRow.id).where(
                    ProductRow.tenant_id == scope.tenant_id,
                    ProductRow.id == product_id,
                )
            )
            if exists is None:
                raise CatalogManagementError("PRODUCT_NOT_FOUND")
            statement = select(ProductAuditEventRow).where(
                ProductAuditEventRow.tenant_id == scope.tenant_id,
                ProductAuditEventRow.product_id == product_id,
            )
            if cursor is not None:
                statement = statement.where(
                    tuple_(ProductAuditEventRow.occurred_at, ProductAuditEventRow.id)
                    < (cursor.occurred_at, cursor.item_id)
                )
            rows = await session.execute(
                statement.order_by(
                    ProductAuditEventRow.occurred_at.desc(), ProductAuditEventRow.id.desc()
                ).limit(limit + 1)
            )
            records = rows.scalars().all()
            has_more = len(records) > limit
            next_cursor = (
                encode_catalog_cursor(
                    scope,
                    CatalogCursor(
                        records[limit - 1].occurred_at,
                        records[limit - 1].id,
                    ),
                    product_id,
                )
                if has_more
                else None
            )
            return CatalogAuditPage(
                tuple(
                    CatalogAuditEvent(
                        event_id=row.id,
                        product_id=row.product_id,
                        operation=cast(CatalogOperation, row.operation),
                        actor_subject=row.actor_subject,
                        client_request_id=row.client_request_id,
                        trace_id=row.trace_id,
                        version=row.version,
                        before=_PRODUCT_VIEW.validate_python(row.before_snapshot)
                        if row.before_snapshot is not None
                        else None,
                        after=_PRODUCT_VIEW.validate_python(row.after_snapshot),
                        occurred_at=row.occurred_at,
                    )
                    for row in records[:limit]
                ),
                has_more,
                next_cursor,
            )
