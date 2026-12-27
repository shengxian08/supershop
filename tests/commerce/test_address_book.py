from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from ecommerce_agent.commerce.address_book import AddressBook, AddressChange, SavedAddress
from ecommerce_agent.commerce.purchasing import ShippingAddress


def shipping() -> ShippingAddress:
    return ShippingAddress(
        recipient="PRIVATE_RECIPIENT",
        phone="13800000000",
        country="CN",
        region="浙江",
        city="杭州",
        address_line="PRIVATE_STREET",
        postal_code="",
    )


@pytest.mark.parametrize(
    "operation,address,body",
    [
        ("create", uuid4(), shipping()),
        ("update", None, shipping()),
        ("delete", uuid4(), shipping()),
        ("default", None, None),
        ("create", None, None),
    ],
)
def test_command_shape_is_closed(
    operation: str, address: UUID | None, body: ShippingAddress | None
) -> None:
    with pytest.raises(ValidationError):
        AddressChange.model_validate(
            dict(
                client_request_id=uuid4(),
                expected_version=0,
                operation=operation,
                address_id=address,
                shipping=body,
            )
        )


def test_book_default_and_uniqueness_and_private_repr() -> None:
    item = SavedAddress(
        address_id=uuid4(), label="家", shipping=shipping(), updated_at=datetime.now(UTC)
    )
    assert "PRIVATE" not in repr(item)
    with pytest.raises(ValidationError):
        AddressBook(version=1, items=(item,), default_address_id=uuid4())
    with pytest.raises(ValidationError):
        AddressBook(version=1, items=(item, item), default_address_id=None)
    assert "PRIVATE" not in repr(AddressBook(version=1, items=(item,), default_address_id=None))
