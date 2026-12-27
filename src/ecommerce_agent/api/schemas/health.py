from typing import Literal

from pydantic import BaseModel, ConfigDict


class HealthOkResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["ok"] = "ok"


class HealthUnavailableResponse(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["unavailable"] = "unavailable"
