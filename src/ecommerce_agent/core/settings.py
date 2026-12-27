from contextlib import suppress
from enum import StrEnum
from pathlib import PureWindowsPath
from typing import Annotated, Literal
from urllib.parse import SplitResult, urlsplit
from uuid import UUID

from pydantic import BeforeValidator, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _reject_bool(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("Boolean values are not valid numeric settings")
    return value


def _strip_string(value: object) -> object:
    if isinstance(value, str):
        return value.strip()
    return value


type PositiveIntegerSetting = Annotated[
    int,
    BeforeValidator(_reject_bool),
    Field(gt=0),
]
type NonNegativeIntegerSetting = Annotated[
    int,
    BeforeValidator(_reject_bool),
    Field(ge=0),
]
type PositiveFiniteFloatSetting = Annotated[
    float,
    BeforeValidator(_reject_bool),
    Field(gt=0, allow_inf_nan=False),
]
type SessionDatabaseTimeoutSetting = Annotated[
    float,
    BeforeValidator(_reject_bool),
    Field(ge=0.001, le=60.0, allow_inf_nan=False),
]
type OpenAIModelSetting = Annotated[
    str,
    BeforeValidator(_strip_string),
    Field(min_length=1, max_length=256, strict=True),
]
type TelemetryOtlpEndpointSetting = Annotated[
    str,
    BeforeValidator(_strip_string),
    Field(min_length=1, max_length=2048, strict=True),
]
type DemoStaticDirectorySetting = Annotated[
    str,
    BeforeValidator(_strip_string),
    Field(min_length=1, max_length=4096, strict=True),
]
type ClaimNameSetting = Annotated[
    str,
    BeforeValidator(_strip_string),
    Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z][A-Za-z0-9_.-]*$",
        strict=True,
    ),
]
type AuthAlgorithmSetting = Literal["RS256", "RS384", "RS512", "ES256"]


def _validate_configured_https_url(value: str) -> str:
    parsed = _parse_url_safely(value)
    if (
        parsed is None
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
    ):
        raise ValueError("Authentication URL must be an HTTPS URL without userinfo or fragment")
    return value


def _validate_telemetry_otlp_endpoint(value: str) -> str:
    parsed = _parse_url_safely(value)
    if (
        parsed is None
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Telemetry endpoint must be an HTTPS URL without userinfo, query, or fragment"
        )
    return value


def _parse_url_safely(value: str) -> SplitResult | None:
    with suppress(ValueError):
        parsed = urlsplit(value)
        _ = parsed.port
        return parsed
    return None


def validate_refund_notify_url(value: str) -> str:
    """Keep the configured callback literal stable for durable refund replay."""
    if not isinstance(value, str):
        raise ValueError("Refund notification URL is invalid.")
    parsed = _parse_url_safely(value)
    if (
        not 1 <= len(value) <= 256
        or any(ord(char) < 33 or ord(char) > 126 for char in value)
        or any(char in value for char in ("\\", "?", "#"))
        or parsed is None
        or parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Refund notification URL is invalid.")
    return value


class AppEnvironment(StrEnum):
    """Supported deployment environments."""

    DEVELOPMENT = "development"
    DEMO = "demo"
    TESTING = "testing"
    PRODUCTION = "production"


class Settings(BaseSettings):
    runtime_role: Literal["all", "api", "agent-worker", "business-worker"] = "all"
    """Validated application settings loaded from explicit sources."""

    model_config = SettingsConfigDict(
        env_prefix="ECOMMERCE_AGENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
        case_sensitive=False,
        hide_input_in_errors=True,
    )

    app_name: str = "Enterprise E-commerce Agent"
    environment: AppEnvironment = AppEnvironment.DEVELOPMENT
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    database_url: SecretStr | None = None
    database_pool_size: PositiveIntegerSetting = 5
    database_max_overflow: NonNegativeIntegerSetting = 5
    database_pool_timeout_seconds: PositiveFiniteFloatSetting = 10.0
    database_pool_recycle_seconds: PositiveIntegerSetting = 1_800
    database_readiness_timeout_seconds: PositiveFiniteFloatSetting = 2.0
    session_database_timeout_seconds: SessionDatabaseTimeoutSetting = 5.0

    openai_api_key: SecretStr | None = None
    openai_model: OpenAIModelSetting | None = None
    openai_max_output_tokens: PositiveIntegerSetting = Field(default=4_096, le=1_000_000)
    openai_max_response_bytes: PositiveIntegerSetting = 1_048_576

    development_tenant_id: UUID | None = None
    development_customer_id: UUID | None = None

    # Defaults are resolved only by the isolated Demo composition root.
    demo_provider: Literal["deterministic", "openai", "deepseek"] | None = None
    demo_tenant_id: UUID | None = None
    demo_customer_id: UUID | None = None
    demo_subject: OpenAIModelSetting | None = None
    demo_static_dir: DemoStaticDirectorySetting | None = None
    portfolio_demo_origin: OpenAIModelSetting | None = None
    portfolio_demo_session_key: SecretStr | None = None
    portfolio_deepseek_api_key: SecretStr | None = None
    web_static_dir: DemoStaticDirectorySetting | None = None
    image_storage_dir: DemoStaticDirectorySetting | None = None
    openai_images_model: OpenAIModelSetting | None = None
    openai_images_api_key: SecretStr | None = None
    wechatpay_mchid: OpenAIModelSetting | None = None
    wechatpay_appid: OpenAIModelSetting | None = None
    wechatpay_merchant_serial: OpenAIModelSetting | None = None
    wechatpay_private_key_pem: SecretStr | None = None
    wechatpay_api_v3_key: SecretStr | None = None
    wechatpay_public_key_id: OpenAIModelSetting | None = None
    wechatpay_public_key_pem: SecretStr | None = None
    wechatpay_notify_url: TelemetryOtlpEndpointSetting | None = None
    wechatpay_refund_notify_url: Annotated[str, Field(strict=True)] | None = None
    wechatpay_bill_tenant_id: UUID | None = None

    @field_validator("wechatpay_refund_notify_url")
    @classmethod
    def validate_wechatpay_refund_notify_url(cls, value: str | None) -> str | None:
        return None if value is None else validate_refund_notify_url(value)

    # OIDC resource-server configuration.  Production composition requires all
    # identity endpoint values; development leaves them intentionally optional.
    auth_issuer: OpenAIModelSetting | None = None
    auth_audience: OpenAIModelSetting | None = None
    auth_jwks_url: OpenAIModelSetting | None = None
    auth_allowed_algorithms: tuple[AuthAlgorithmSetting, ...] = ("RS256",)
    auth_tenant_claim: ClaimNameSetting = "tenant_id"
    auth_customer_claim: ClaimNameSetting = "customer_id"
    auth_subject_claim: ClaimNameSetting = "sub"
    auth_max_token_bytes: PositiveIntegerSetting = 16 * 1024
    auth_max_subject_length: PositiveIntegerSetting = 256
    auth_jwks_max_body_bytes: PositiveIntegerSetting = 64 * 1024
    auth_jwks_max_keys: PositiveIntegerSetting = 32
    auth_jwks_timeout_seconds: PositiveFiniteFloatSetting = 3.0
    auth_jwks_cache_ttl_seconds: PositiveIntegerSetting = 300
    auth_jwks_min_refresh_interval_seconds: PositiveFiniteFloatSetting = 1.0

    # Optional browser authorization-code client; all values are required together.
    auth_browser_client_id: OpenAIModelSetting | None = None
    auth_browser_client_secret: SecretStr | None = None
    auth_browser_origin: TelemetryOtlpEndpointSetting | None = None
    auth_browser_authorization_url: TelemetryOtlpEndpointSetting | None = None
    auth_browser_token_url: TelemetryOtlpEndpointSetting | None = None
    auth_browser_csrf_key: SecretStr | None = None

    telemetry_otlp_endpoint: TelemetryOtlpEndpointSetting | None = None

    agent_max_input_bytes: PositiveIntegerSetting = Field(default=262_144, le=1_000_000)
    agent_tenant_concurrency: PositiveIntegerSetting = Field(default=8, le=1000)
    agent_owner_concurrency: PositiveIntegerSetting = Field(default=2, le=1000)
    agent_tenant_requests_per_minute: PositiveIntegerSetting = Field(default=60, le=100000)
    agent_owner_requests_per_minute: PositiveIntegerSetting = Field(default=20, le=100000)
    agent_tenant_daily_tokens: PositiveIntegerSetting = Field(
        default=100_000_000, le=1_000_000_000_000
    )
    agent_owner_daily_tokens: PositiveIntegerSetting = Field(
        default=30_000_000, le=1_000_000_000_000
    )
    agent_mcp_enabled: bool = False
    agent_merchant_strategy: Literal["single", "multi"] = "single"
    agent_task_tool_filter: bool = True
    agent_constraint_memory: bool = True
    agent_conversation_enabled: bool = True
    agent_shopping_dialogue_v2_enabled: bool = False
    agent_max_reserved_tokens: PositiveIntegerSetting = Field(default=1_000_000, le=10_000_000)
    agent_max_steps: PositiveIntegerSetting = Field(default=8, le=1000)
    agent_max_tool_calls: NonNegativeIntegerSetting = 4
    agent_run_timeout_seconds: PositiveFiniteFloatSetting = 30.0
    agent_model_timeout_seconds: PositiveFiniteFloatSetting = 15.0
    agent_max_answer_bytes: PositiveIntegerSetting = 32_768

    tool_timeout_seconds: PositiveFiniteFloatSetting = 5.0
    tool_max_result_bytes: PositiveIntegerSetting = 65_536

    @field_validator("auth_jwks_url")
    @classmethod
    def validate_auth_jwks_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_configured_https_url(value)

    @field_validator("demo_static_dir", "web_static_dir", "image_storage_dir")
    @classmethod
    def validate_demo_static_directory(cls, value: str | None) -> str | None:
        if value is not None:
            windows = PureWindowsPath(value)
            if (
                "\x00" in value
                or value.startswith(("//", "\\\\"))
                or (":" in value and not (len(windows.drive) == 2 and windows.is_absolute()))
            ):
                raise ValueError("Demo static directory must be a local filesystem path")
        return value

    @model_validator(mode="after")
    def reject_production_demo_settings(self) -> "Settings":
        if self.environment is AppEnvironment.PRODUCTION and any(
            value is not None
            for value in (
                self.demo_provider,
                self.demo_tenant_id,
                self.demo_customer_id,
                self.demo_subject,
                self.demo_static_dir,
                self.portfolio_demo_origin,
                self.portfolio_demo_session_key,
                self.portfolio_deepseek_api_key,
            )
        ):
            raise ValueError("Portfolio Demo settings are not allowed in production")
        return self

    @model_validator(mode="after")
    def validate_portfolio_demo_settings(self) -> "Settings":
        values = (self.portfolio_demo_origin, self.portfolio_demo_session_key)
        if any(value is not None for value in values) and (
            self.environment is not AppEnvironment.DEMO or any(value is None for value in values)
        ):
            raise ValueError("Portfolio Demo configuration must be complete and demo-only")
        if self.portfolio_deepseek_api_key is not None and any(value is None for value in values):
            raise ValueError("Portfolio Demo configuration must be complete and demo-only")
        return self

    @field_validator("portfolio_deepseek_api_key", mode="before")
    @classmethod
    def blank_portfolio_deepseek_key_disables_model(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("telemetry_otlp_endpoint")
    @classmethod
    def validate_telemetry_otlp_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_telemetry_otlp_endpoint(value)

    @field_validator("telemetry_otlp_endpoint", mode="before")
    @classmethod
    def blank_otlp_disables_export(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("auth_allowed_algorithms")
    @classmethod
    def validate_auth_algorithms(
        cls,
        value: tuple[AuthAlgorithmSetting, ...],
    ) -> tuple[AuthAlgorithmSetting, ...]:
        if not value or len(set(value)) != len(value):
            raise ValueError("Authentication algorithms must be non-empty and distinct")
        return value

    @model_validator(mode="after")
    def validate_distinct_auth_claim_names(self) -> "Settings":
        claim_names = (
            self.auth_tenant_claim,
            self.auth_customer_claim,
            self.auth_subject_claim,
        )
        if len(set(claim_names)) != len(claim_names):
            raise ValueError("Authentication claim names must be distinct")
        return self

    @model_validator(mode="after")
    def validate_browser_identity_mode(self) -> "Settings":
        if self.web_static_dir is not None and (
            self.environment is not AppEnvironment.PRODUCTION or self.auth_browser_client_id is None
        ):
            raise ValueError("Production web requires configured browser identity.")
        values = (
            self.auth_browser_client_id,
            self.auth_browser_client_secret,
            self.auth_browser_origin,
            self.auth_browser_authorization_url,
            self.auth_browser_token_url,
            self.auth_browser_csrf_key,
        )
        if any(value is not None for value in values) and (
            self.environment is not AppEnvironment.PRODUCTION
            or any(value is None for value in values)
            or self.auth_browser_client_id == self.auth_audience
        ):
            raise ValueError("Browser identity requires complete production configuration.")
        return self
