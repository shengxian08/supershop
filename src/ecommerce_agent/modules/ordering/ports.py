from typing import Protocol
from uuid import UUID

from ecommerce_agent.modules.ordering.models import OrderStatusView, OrderView


class OrderQueryRepository(Protocol):
    async def get_for_customer(
        self,
        tenant_id: UUID,
        customer_id: UUID,
        order_no: str,
        *,
        subject: str | None = None,
    ) -> OrderView | None:
        """Return an order-detail projection scoped to one tenant and customer."""
        ...

    async def get_status_for_customer(
        self,
        tenant_id: UUID,
        customer_id: UUID,
        order_no: str,
        *,
        subject: str | None = None,
    ) -> OrderStatusView | None:
        """Return an order-status projection scoped to one tenant and customer."""
        ...
