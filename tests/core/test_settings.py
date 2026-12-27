import math
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import SecretStr, ValidationError

from ecommerce_agent.core.settings import AppEnvironment, Settings

TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")
CUSTOMER_ID = UUID("00000000-0000-0000-0000-000000000101")
OPENAI_KEY_SENTINEL = "task-4-openai-key-must-never-leak"


def test_settings_have_safe_development_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("ECOMMERCE_AGENT_ENVIRONMENT", raising=False)
    monkeypatch.delenv("ECOMMERCE_AGENT_LOG_LEVEL", raising=False)
    monkeypatch.chdir(tmp_path)

    settings = Settings()

    assert settings.app_name == "Enterprise E-commerce Agent"
    assert settings.environment is AppEnvironment.DEVELOPMENT
    assert settings.log_level == "INFO"


def test_settings_read_prefixed_environment_variables(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("ECOMMERCE_AGENT_ENVIRONMENT", "testing")
    monkeypatch.setenv("ECOMMERCE_AGENT_LOG_LEVEL", "DEBUG")
    monkeypatch.chdir(tmp_path)

    settings = Settings()

    assert settings.environment is AppEnvironment.TESTING
    assert settings.log_level == "DEBUG"


def test_settings_reject_unknown_fields() -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"unexpected_value": "unsafe"})


def test_phase_1_5_settings_have_safe_bounded_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)

    settings = Settings()

    assert settings.database_url is None
    assert settings.database_pool_size == 5
    assert settings.database_max_overflow == 5
    assert settings.database_pool_timeout_seconds == 10.0
    assert settings.database_pool_recycle_seconds == 1_800
    assert settings.database_readiness_timeout_seconds == 2.0
    assert settings.development_tenant_id is None
    assert settings.development_customer_id is None
    assert settings.agent_max_steps == 8
    assert settings.agent_max_tool_calls == 4
    assert settings.agent_run_timeout_seconds == 30.0
    assert settings.agent_model_timeout_seconds == 15.0
    assert settings.agent_max_answer_bytes == 32_768
    assert settings.tool_timeout_seconds == 5.0
    assert settings.tool_max_result_bytes == 65_536


def test_openai_settings_are_optional_with_bounded_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in (
        "ECOMMERCE_AGENT_OPENAI_API_KEY",
        "ECOMMERCE_AGENT_OPENAI_MODEL",
        "ECOMMERCE_AGENT_OPENAI_MAX_OUTPUT_TOKENS",
        "ECOMMERCE_AGENT_OPENAI_MAX_RESPONSE_BYTES",
        "ECOMMERCE_AGENT_OPENAI_IMAGES_MODEL",
        "ECOMMERCE_AGENT_OPENAI_IMAGES_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings()

    assert settings.openai_api_key is None
    assert settings.openai_model is None
    assert settings.openai_images_model is None
    assert settings.openai_images_api_key is None
    assert settings.openai_max_output_tokens == 4_096
    assert settings.openai_max_response_bytes == 1_048_576
    assert {
        name for name in Settings.model_fields if name.startswith("openai_")
    } == {
        "openai_api_key",
        "openai_model",
        "openai_max_output_tokens",
        "openai_max_response_bytes",
        "openai_images_model",
        "openai_images_api_key",
    }


def test_openai_settings_parse_prefixed_environment_and_mask_secret(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ECOMMERCE_AGENT_OPENAI_API_KEY", OPENAI_KEY_SENTINEL)
    monkeypatch.setenv("ECOMMERCE_AGENT_OPENAI_MODEL", "  example-model  ")
    monkeypatch.setenv("ECOMMERCE_AGENT_OPENAI_MAX_OUTPUT_TOKENS", "2048")
    monkeypatch.setenv("ECOMMERCE_AGENT_OPENAI_MAX_RESPONSE_BYTES", "524288")

    settings = Settings()

    assert isinstance(settings.openai_api_key, SecretStr)
    assert settings.openai_api_key.get_secret_value() == OPENAI_KEY_SENTINEL
    assert settings.openai_model == "example-model"
    assert settings.openai_max_output_tokens == 2_048
    assert settings.openai_max_response_bytes == 524_288
    assert OPENAI_KEY_SENTINEL not in repr(settings)
    assert OPENAI_KEY_SENTINEL not in settings.model_dump_json()


@pytest.mark.parametrize("model", ("", "   ", "\t\r\n", "m" * 257, 123))
def test_openai_model_rejects_blank_overlong_or_non_string_values(
    model: object,
) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({"openai_model": model})


def test_openai_model_accepts_and_strips_exact_maximum_length() -> None:
    model = "m" * 256

    settings = Settings.model_validate({"openai_model": f"  {model}  "})

    assert settings.openai_model == model


def test_phase_1_5_settings_parse_prefixed_environment_strings(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(
        "ECOMMERCE_AGENT_DATABASE_URL",
        "postgresql+asyncpg://app:secret@localhost:5432/ecommerce",
    )
    monkeypatch.setenv("ECOMMERCE_AGENT_DATABASE_POOL_SIZE", "7")
    monkeypatch.setenv("ECOMMERCE_AGENT_DATABASE_MAX_OVERFLOW", "2")
    monkeypatch.setenv("ECOMMERCE_AGENT_DATABASE_POOL_TIMEOUT_SECONDS", "3.5")
    monkeypatch.setenv("ECOMMERCE_AGENT_DATABASE_POOL_RECYCLE_SECONDS", "900")
    monkeypatch.setenv("ECOMMERCE_AGENT_DATABASE_READINESS_TIMEOUT_SECONDS", "1.25")
    monkeypatch.setenv("ECOMMERCE_AGENT_DEVELOPMENT_TENANT_ID", str(TENANT_ID))
    monkeypatch.setenv("ECOMMERCE_AGENT_DEVELOPMENT_CUSTOMER_ID", str(CUSTOMER_ID))
    monkeypatch.setenv("ECOMMERCE_AGENT_AGENT_MAX_STEPS", "6")
    monkeypatch.setenv("ECOMMERCE_AGENT_AGENT_MAX_TOOL_CALLS", "3")
    monkeypatch.setenv("ECOMMERCE_AGENT_AGENT_RUN_TIMEOUT_SECONDS", "20")
    monkeypatch.setenv("ECOMMERCE_AGENT_AGENT_MODEL_TIMEOUT_SECONDS", "8")
    monkeypatch.setenv("ECOMMERCE_AGENT_AGENT_MAX_ANSWER_BYTES", "4096")
    monkeypatch.setenv("ECOMMERCE_AGENT_TOOL_TIMEOUT_SECONDS", "2.5")
    monkeypatch.setenv("ECOMMERCE_AGENT_TOOL_MAX_RESULT_BYTES", "8192")

    settings = Settings()

    assert isinstance(settings.database_url, SecretStr)
    assert settings.database_url.get_secret_value().startswith("postgresql+asyncpg://")
    assert settings.database_pool_size == 7
    assert settings.database_max_overflow == 2
    assert settings.database_pool_timeout_seconds == 3.5
    assert settings.database_pool_recycle_seconds == 900
    assert settings.database_readiness_timeout_seconds == 1.25
    assert settings.development_tenant_id == TENANT_ID
    assert settings.development_customer_id == CUSTOMER_ID
    assert settings.agent_max_steps == 6
    assert settings.agent_max_tool_calls == 3
    assert settings.agent_run_timeout_seconds == 20.0
    assert settings.agent_model_timeout_seconds == 8.0
    assert settings.agent_max_answer_bytes == 4_096
    assert settings.tool_timeout_seconds == 2.5
    assert settings.tool_max_result_bytes == 8_192


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("database_pool_size", True),
        ("database_pool_size", 0),
        ("database_max_overflow", True),
        ("database_max_overflow", -1),
        ("database_pool_timeout_seconds", True),
        ("database_pool_timeout_seconds", 0),
        ("database_pool_timeout_seconds", math.inf),
        ("database_pool_timeout_seconds", math.nan),
        ("database_pool_recycle_seconds", True),
        ("database_pool_recycle_seconds", 0),
        ("database_readiness_timeout_seconds", True),
        ("database_readiness_timeout_seconds", 0),
        ("database_readiness_timeout_seconds", -1),
        ("database_readiness_timeout_seconds", math.inf),
        ("database_readiness_timeout_seconds", math.nan),
        ("agent_max_steps", True),
        ("agent_max_steps", 0),
        ("agent_max_tool_calls", True),
        ("agent_max_tool_calls", -1),
        ("agent_run_timeout_seconds", True),
        ("agent_run_timeout_seconds", math.inf),
        ("agent_model_timeout_seconds", 0),
        ("agent_model_timeout_seconds", math.nan),
        ("agent_max_answer_bytes", True),
        ("agent_max_answer_bytes", 0),
        ("tool_timeout_seconds", True),
        ("tool_timeout_seconds", -1),
        ("tool_max_result_bytes", True),
        ("tool_max_result_bytes", 0),
        ("openai_max_output_tokens", True),
        ("openai_max_output_tokens", 0),
        ("openai_max_response_bytes", True),
        ("openai_max_response_bytes", -1),
    ),
)
def test_phase_1_5_numeric_settings_reject_invalid_values(
    field: str,
    value: object,
) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate({field: value})


def test_database_url_is_masked_and_validation_errors_hide_inputs() -> None:
    secret = "postgresql+asyncpg://app:sensitive-password@localhost/ecommerce"
    settings = Settings.model_validate({"database_url": secret})

    assert secret not in repr(settings)
    assert "sensitive-password" not in settings.model_dump_json()

    with pytest.raises(ValidationError) as captured:
        Settings.model_validate({"agent_run_timeout_seconds": math.inf})

    assert "input_value" not in str(captured.value)


def test_openai_key_is_absent_from_unrelated_validation_errors() -> None:
    with pytest.raises(ValidationError) as captured:
        Settings.model_validate(
            {
                "openai_api_key": OPENAI_KEY_SENTINEL,
                "openai_max_output_tokens": 0,
            }
        )

    rendered = str(captured.value)
    assert OPENAI_KEY_SENTINEL not in rendered
    assert "input_value" not in rendered


def test_authentication_settings_are_bounded_and_claim_names_are_centralized() -> None:
    settings = Settings()

    assert settings.auth_issuer is None
    assert settings.auth_audience is None
    assert settings.auth_jwks_url is None
    assert settings.auth_allowed_algorithms == ("RS256",)
    assert settings.auth_tenant_claim == "tenant_id"
    assert settings.auth_customer_claim == "customer_id"
    assert settings.auth_subject_claim == "sub"
    assert settings.auth_max_token_bytes == 16 * 1024
    assert settings.auth_jwks_max_body_bytes == 64 * 1024
    assert settings.auth_jwks_max_keys == 32
    assert settings.auth_jwks_timeout_seconds == 3.0
    assert settings.auth_jwks_cache_ttl_seconds == 300


@pytest.mark.parametrize(
    "values",
    (
        {"auth_jwks_url": "http://issuer.example.test/jwks"},
        {"auth_jwks_url": "https://user:pass@issuer.example.test/jwks"},
        {"auth_jwks_url": "https://issuer.example.test/jwks#fragment"},
        {"auth_allowed_algorithms": ("HS256",)},
        {"auth_allowed_algorithms": ("RS256", "RS256")},
        {"auth_tenant_claim": "subject", "auth_subject_claim": "subject"},
        {"auth_max_token_bytes": True},
        {"auth_jwks_max_body_bytes": 0},
        {"auth_jwks_timeout_seconds": math.inf},
    ),
)
def test_authentication_settings_reject_unsafe_values(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(values)
