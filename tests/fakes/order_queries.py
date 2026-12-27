from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from ecommerce_agent.modules.ordering.models import OrderStatusView, OrderView


@dataclass(frozen=True, slots=True)
class FakeOrderStatusRecord:
    tenant_id: UUID
    customer_id: UUID
    view: OrderStatusView


@dataclass(frozen=True, slots=True)
class FakeOrderDetailRecord:
    tenant_id: UUID
    customer_id: UUID
    view: OrderView


class FakeOrderQueryRepository:
    def __init__(
        self,
        records: Iterable[FakeOrderStatusRecord] = (),
        *,
        detail_records: Iterable[FakeOrderDetailRecord] = (),
    ) -> None:
        self._records = tuple(records)
        self._detail_records = tuple(detail_records)
        self.calls: list[tuple[UUID, UUID, str]] = []
        self.detail_calls: list[tuple[UUID, UUID, str]] = []

    async def get_for_customer(
        self,
        tenant_id: UUID,
        customer_id: UUID,
        order_no: str,
        *,
        subject: str | None = None,
    ) -> OrderView | None:
        self.detail_calls.append((tenant_id, customer_id, order_no))
        for record in self._detail_records:
            if (
                record.tenant_id == tenant_id
                and record.customer_id == customer_id
                and record.view.order_no == order_no
            ):
                return record.view
        return None

    async def get_status_for_customer(
        self,
        tenant_id: UUID,
        customer_id: UUID,
        order_no: str,
        *,
        subject: str | None = None,
    ) -> OrderStatusView | None:
        self.calls.append((tenant_id, customer_id, order_no))
        for record in self._records:
            if (
                record.tenant_id == tenant_id
                and record.customer_id == customer_id
                and record.view.order_no == order_no
            ):
                return record.view
        return None
