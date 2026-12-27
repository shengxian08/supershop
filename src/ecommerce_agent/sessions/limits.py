from pydantic import BaseModel, ConfigDict, Field


class ResourceLimits(BaseModel):
    """Finite admission policy; shared PostgreSQL transactions arbitrate all processes."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    tenant_concurrency: int = Field(default=8, ge=1, le=1000, strict=True)
    owner_concurrency: int = Field(default=2, ge=1, le=1000, strict=True)
    tenant_requests_per_minute: int = Field(default=60, ge=1, le=100000, strict=True)
    owner_requests_per_minute: int = Field(default=20, ge=1, le=100000, strict=True)
    tenant_daily_tokens: int = Field(default=100_000_000, ge=1, le=1_000_000_000_000, strict=True)
    owner_daily_tokens: int = Field(default=30_000_000, ge=1, le=1_000_000_000_000, strict=True)
    reservation_tokens: int = Field(default=4_358_144, ge=1, le=1_000_000_000_000, strict=True)
