import pytest
from pydantic import SecretStr, ValidationError

from ecommerce_agent.bootstrap import BootstrapConfigurationError, create_production_app
from tests.test_production_bootstrap import production_settings


def browser_values() -> dict[str, object]:
    return {
        "auth_browser_client_id": "shop-browser",
        "auth_browser_client_secret": SecretStr("browser-secret-sentinel"),
        "auth_browser_origin": "https://shop.example.test",
        "auth_browser_authorization_url": "https://issuer.example.test/authorize",
        "auth_browser_token_url": "https://issuer.example.test/token",
        "auth_browser_csrf_key": SecretStr("a" * 64),
    }


@pytest.mark.parametrize("field", list(browser_values()))
def test_partial_browser_configuration_fails_before_serving(field: str) -> None:
    values = browser_values()
    values.pop(field)
    with pytest.raises((BootstrapConfigurationError, ValidationError)) as captured:
        create_production_app(settings=production_settings(**values))
    assert "browser-secret-sentinel" not in str(captured.value)


@pytest.mark.parametrize("field,value", [
    ("auth_browser_origin", "http://shop.example.test"),
    ("auth_browser_origin", "https://shop.example.test/path"),
    ("auth_browser_token_url", "https://user:private-oidc-password@issuer.example.test/token"),
    ("auth_browser_csrf_key", SecretStr("weak-key")),
])
def test_invalid_browser_configuration_cannot_leak_private_values(
    field: str, value: object,
) -> None:
    with pytest.raises((BootstrapConfigurationError, ValidationError)) as captured:
        create_production_app(settings=production_settings(**{**browser_values(), field: value}))
    assert "private-oidc-password" not in str(captured.value)
    assert "weak-key" not in str(captured.value)


def test_complete_browser_configuration_is_constructed_without_network() -> None:
    app = create_production_app(settings=production_settings(**browser_values()))
    assert "/auth/callback" in app.openapi()["paths"]


def test_browser_and_resource_audiences_must_be_distinct() -> None:
    values = browser_values()
    settings = production_settings()
    values["auth_browser_client_id"] = settings.auth_audience
    with pytest.raises((BootstrapConfigurationError, ValidationError)):
        create_production_app(settings=production_settings(**values))
