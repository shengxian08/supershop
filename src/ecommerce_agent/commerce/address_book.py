"""Explicit, owner-scoped address management; checkout keeps independent snapshots."""

from datetime import datetime
from typing import Literal, Protocol, Self
from uuid import UUID

from pydantic import Field, field_validator, model_validator

from ecommerce_agent.commerce.purchasing import PurchaseModel, PurchaseScope, ShippingAddress, clean

type AddressOperation = Literal["create", "update", "delete", "default"]
type AddressErrorCode = Literal[
    "ADDRESS_FORBIDDEN",
    "ADDRESS_NOT_FOUND",
    "ADDRESS_BOOK_CHANGED",
    "ADDRESS_REQUEST_CONFLICT",
    "ADDRESS_CAPACITY",
    "ADDRESS_STORAGE_UNAVAILABLE",
]


class AddressError(Exception):
    def __init__(self, code: AddressErrorCode) -> None:
        self.code = code
        super().__init__(code)


class SavedAddress(PurchaseModel):
    address_id: UUID
    label: str = Field(strict=True, max_length=40, repr=False)
    shipping: ShippingAddress = Field(repr=False)
    updated_at: datetime


class AddressBook(PurchaseModel):
    version: int = Field(strict=True, ge=0, le=9_000_000_000_000)
    items: tuple[SavedAddress, ...] = Field(max_length=20, repr=False)
    default_address_id: UUID | None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        ids = {item.address_id for item in self.items}
        if len(ids) != len(self.items) or (
            self.default_address_id is not None and self.default_address_id not in ids
        ):
            raise ValueError("Invalid address book")
        return self


class AddressChange(PurchaseModel):
    client_request_id: UUID
    expected_version: int = Field(strict=True, ge=0, le=9_000_000_000_000)
    operation: AddressOperation
    address_id: UUID | None = None
    label: str = Field(default="", strict=True, max_length=40, repr=False)
    shipping: ShippingAddress | None = Field(default=None, repr=False)

    @field_validator("label")
    @classmethod
    def valid_label(cls, value: str) -> str:
        return clean(value) if value.strip() else ""

    @model_validator(mode="after")
    def shape(self) -> Self:
        if (self.operation == "create") != (self.address_id is None):
            raise ValueError("Invalid address operation")
        if (self.operation in {"create", "update"}) != (self.shipping is not None):
            raise ValueError("Invalid address operation")
        if self.operation in {"delete", "default"} and self.label:
            raise ValueError("Invalid address operation")
        return self


class AddressReceipt(PurchaseModel):
    client_request_id: UUID
    address_id: UUID
    operation: AddressOperation
    version: int = Field(strict=True, ge=1, le=9_000_000_000_000)


class AddressBookRepository(Protocol):
    async def read(self, owner: PurchaseScope) -> AddressBook: ...
    async def change(
        self, owner: PurchaseScope, command: AddressChange, trace_id: UUID
    ) -> AddressReceipt: ...
    async def receipt(self, owner: PurchaseScope, request_id: UUID) -> AddressReceipt: ...
