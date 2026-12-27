from dataclasses import dataclass

from ecommerce_agent.modules.ordering.errors import OrderNotFoundError
from ecommerce_agent.modules.ordering.models import OrderStatusView, OrderView
from ecommerce_agent.modules.ordering.ports import OrderQueryRepository
from ecommerce_agent.security.actor import ActorContext


@dataclass(frozen=True, slots=True)
class GetOrderStatusQuery:
    order_no: str


@dataclass(frozen=True, slots=True)
class GetOrderQuery:
    order_no: str


class OrderQueryService:
    def __init__(self, repository: OrderQueryRepository) -> None:
        self._repository = repository

    async def get_order_status(
        self,
        *,
        actor: ActorContext,
        query: GetOrderStatusQuery,
    ) -> OrderStatusView:
        result = await self._repository.get_status_for_customer(
            actor.tenant_id,
            actor.customer_id,
            query.order_no,
            subject=actor.subject,
        )
        if result is None:
            raise OrderNotFoundError(query.order_no)
        return result

    async def get_order(
        self,
        *,
        actor: ActorContext,
        query: GetOrderQuery,
    ) -> OrderView:
        result = await self._repository.get_for_customer(
            actor.tenant_id,
            actor.customer_id,
            query.order_no,
            subject=actor.subject,
        )
        if result is None:
            raise OrderNotFoundError(query.order_no)
        return result
