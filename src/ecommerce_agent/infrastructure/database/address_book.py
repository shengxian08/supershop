"""Serialize each owner's book and atomically commit its privacy-preserving receipt."""

import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.address_book import (
    AddressBook,
    AddressChange,
    AddressError,
    AddressReceipt,
    SavedAddress,
)
from ecommerce_agent.commerce.purchasing import PurchaseScope
from ecommerce_agent.infrastructure.database.address_book_models import (
    AddressBookRow,
    AddressReceiptRow,
)
from ecommerce_agent.infrastructure.database.models import CustomerRow


def _key(owner: PurchaseScope) -> tuple[UUID, UUID, str]:
    return owner.tenant_id, owner.customer_id, owner.subject


def _receipt(row: AddressReceiptRow) -> AddressReceipt:
    return AddressReceipt.model_validate(
        {
            "client_request_id": row.client_request_id,
            "address_id": row.address_id,
            "operation": row.operation,
            "version": row.version,
        }
    )


def _book(row: AddressBookRow | None) -> AddressBook:
    return AddressBook.model_validate(
        {
            "version": row.version if row else 0,
            "items": row.entries if row else [],
            "default_address_id": row.default_address_id if row else None,
        }
    )


class PostgresAddressBook:
    def __init__(self, factory: async_sessionmaker[AsyncSession]) -> None:
        self._factory = factory

    @asynccontextmanager
    async def _transaction(
        self, owner: PurchaseScope, *, write: bool = False
    ) -> AsyncIterator[AsyncSession]:
        try:
            async with self._factory.begin() as session:
                await session.execute(text("SET LOCAL lock_timeout='3s'"))
                await session.execute(text("SET LOCAL statement_timeout='5s'"))
                if (
                    not owner.subject
                    or len(owner.subject) > 256
                    or await session.get(
                        CustomerRow,
                        (owner.tenant_id, owner.customer_id),
                        with_for_update={"read": True},
                    )
                    is None
                ):
                    raise AddressError("ADDRESS_FORBIDDEN")
                if write:
                    await session.execute(
                        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                        {
                            "key": "address-book:"
                            + json.dumps([str(value) for value in _key(owner)]),
                        },
                    )
                yield session
        except (SQLAlchemyError, ValidationError, OSError):
            raise AddressError("ADDRESS_STORAGE_UNAVAILABLE") from None

    async def read(self, owner: PurchaseScope) -> AddressBook:
        async with self._transaction(owner) as session:
            return _book(await session.get(AddressBookRow, _key(owner)))

    async def receipt(self, owner: PurchaseScope, request_id: UUID) -> AddressReceipt:
        async with self._transaction(owner) as session:
            row = await session.get(AddressReceiptRow, (*_key(owner), request_id))
            if row is None:
                raise AddressError("ADDRESS_NOT_FOUND")
            return _receipt(row)

    async def change(
        self, owner: PurchaseScope, command: AddressChange, trace_id: UUID
    ) -> AddressReceipt:
        fingerprint = hashlib.sha256(
            json.dumps(
                command.model_dump(mode="json"),
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            ).encode()
        ).hexdigest()
        async with self._transaction(owner, write=True) as session:
            previous = await session.get(
                AddressReceiptRow, (*_key(owner), command.client_request_id)
            )
            if previous:
                if not hmac.compare_digest(previous.fingerprint, fingerprint):
                    raise AddressError("ADDRESS_REQUEST_CONFLICT")
                return _receipt(previous)
            row = await session.get(AddressBookRow, _key(owner), with_for_update=True)
            book = _book(row)
            if book.version != command.expected_version:
                raise AddressError("ADDRESS_BOOK_CHANGED")
            if book.version >= 9_000_000_000_000:
                raise AddressError("ADDRESS_CAPACITY")
            entries = {item.address_id: item for item in book.items}
            if command.operation != "create" and command.address_id not in entries:
                raise AddressError("ADDRESS_NOT_FOUND")
            if command.operation == "create" and len(entries) >= 20:
                raise AddressError("ADDRESS_CAPACITY")
            address_id = command.address_id or uuid4()
            default_id = book.default_address_id
            now = await session.scalar(select(func.clock_timestamp()))
            if command.operation in {"create", "update"}:
                item = SavedAddress.model_validate(
                    {
                        "address_id": address_id,
                        "label": command.label,
                        "shipping": command.shipping,
                        "updated_at": now,
                    }
                )
                entries[address_id] = item
            elif command.operation == "delete":
                del entries[address_id]
                if default_id == address_id:
                    default_id = None
            else:
                default_id = address_id
            updated = AddressBook(
                version=book.version + 1,
                items=tuple(entries.values()),
                default_address_id=default_id,
            )
            if row is None:
                row = AddressBookRow(
                    tenant_id=owner.tenant_id,
                    customer_id=owner.customer_id,
                    actor_subject=owner.subject,
                )
                session.add(row)
            row.version = updated.version
            row.entries = cast(list[dict[str, object]], updated.model_dump(mode="json")["items"])
            row.default_address_id = updated.default_address_id
            await session.flush()
            receipt = AddressReceiptRow(
                tenant_id=owner.tenant_id,
                customer_id=owner.customer_id,
                actor_subject=owner.subject,
                client_request_id=command.client_request_id,
                address_id=address_id,
                operation=command.operation,
                fingerprint=fingerprint,
                version=updated.version,
                trace_id=trace_id,
                created_at=now,
            )
            session.add(receipt)
            await session.flush()
            return _receipt(receipt)
