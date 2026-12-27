from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from ecommerce_agent.modules.ordering.models import (
    OrderStatus,
    OrderStatusView,
    ShipmentStatus,
)


class GetOrderStatusArguments(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        str_strip_whitespace=True,
    )

    order_no: str = Field(min_length=1, max_length=64)


class ShipmentEventOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    description: str
    occurred_at: AwareDatetime
    location: str | None = None


class ShipmentOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    carrier: str
    tracking_number: str
    status: ShipmentStatus
    latest_event: ShipmentEventOutput | None = None
    estimated_delivery_at: AwareDatetime | None = None


class GetOrderStatusOutput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    order_no: str
    status: OrderStatus
    shipment: ShipmentOutput | None

    @classmethod
    def from_view(cls, view: OrderStatusView) -> "GetOrderStatusOutput":
        shipment = None
        if view.shipment is not None:
            latest_event = None
            if view.shipment.latest_event is not None:
                latest_event = ShipmentEventOutput(
                    description=view.shipment.latest_event.description,
                    occurred_at=view.shipment.latest_event.occurred_at,
                    location=view.shipment.latest_event.location,
                )
            shipment = ShipmentOutput(
                carrier=view.shipment.carrier,
                tracking_number=view.shipment.tracking_number,
                status=view.shipment.status,
                latest_event=latest_event,
                estimated_delivery_at=view.shipment.estimated_delivery_at,
            )
        return cls(
            order_no=view.order_no,
            status=view.status,
            shipment=shipment,
        )
