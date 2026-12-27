from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ecommerce_agent.commerce.address_book import AddressChange
from ecommerce_agent.commerce.application import CatalogManagementService
from ecommerce_agent.commerce.purchasing import CartChange, CheckoutInput, scope
from ecommerce_agent.infrastructure.database.address_book import PostgresAddressBook
from tests.commerce.test_address_book import shipping
from tests.integration.commerce.test_purchasing import stocked
from tests.integration.modules.catalog.test_catalog_management import MANAGER, factory, service

__all__ = ["factory", "service"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_saved_address_changes_do_not_modify_checkout_snapshot(
    factory: async_sessionmaker[AsyncSession],
    service: CatalogManagementService,
) -> None:
    purchase, product_id = await stocked(factory, service)
    owner = scope(MANAGER)
    addresses = PostgresAddressBook(factory)
    saved = await addresses.change(
        owner,
        AddressChange(
            client_request_id=uuid4(), expected_version=0, operation="create", shipping=shipping()
        ),
        uuid4(),
    )
    selected = (await addresses.read(owner)).items[0].shipping
    cart = await purchase.change_cart(
        owner,
        CartChange(
            client_request_id=uuid4(), expected_version=0, product_id=product_id, quantity=1
        ),
        uuid4(),
    )
    command = CheckoutInput(
        client_request_id=uuid4(),
        cart_version=cart.version,
        quote_digest=cart.quote_digest,
        shipping=selected,
    )
    order = await purchase.checkout(owner, command, uuid4())
    await addresses.change(
        owner,
        AddressChange(
            client_request_id=uuid4(),
            expected_version=1,
            operation="update",
            address_id=saved.address_id,
            shipping=shipping().model_copy(update={"phone": "13999999999"}),
        ),
        uuid4(),
    )
    await addresses.change(
        owner,
        AddressChange(
            client_request_id=uuid4(),
            expected_version=2,
            operation="delete",
            address_id=saved.address_id,
        ),
        uuid4(),
    )
    assert (await purchase.order(owner, order.order_id)).shipping == selected
    assert (await purchase.checkout(owner, command, uuid4())).shipping == selected
