"""Validate optional browser credentials before allocating application resources."""

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from ecommerce_agent.core.settings import Settings
from ecommerce_agent.infrastructure.auth.openid_provider import OpenIdClientOptions


@dataclass(frozen=True, slots=True, repr=False)
class BrowserIdentityConfiguration:
    client: OpenIdClientOptions
    origin: str
    csrf_key: bytes


def browser_identity_configuration(settings: Settings) -> BrowserIdentityConfiguration | None:
    if settings.auth_browser_client_id is None:
        return None
    failure = False
    try:
        if (settings.auth_issuer is None or settings.auth_browser_client_secret is None
                or settings.auth_browser_csrf_key is None or settings.auth_browser_origin is None
                or settings.auth_browser_authorization_url is None
                or settings.auth_browser_token_url is None):
            raise ValueError
        origin = settings.auth_browser_origin
        parts = urlsplit(origin)
        if parts.path:
            raise ValueError
        secret = settings.auth_browser_csrf_key.get_secret_value()
        if re.fullmatch(r"[a-fA-F0-9]{64}", secret) is None:
            raise ValueError
        return BrowserIdentityConfiguration(
            client=OpenIdClientOptions(
                issuer=settings.auth_issuer, client_id=settings.auth_browser_client_id,
                client_secret=settings.auth_browser_client_secret,
                authorization_endpoint=settings.auth_browser_authorization_url,
                token_endpoint=settings.auth_browser_token_url,
                redirect_uri=origin + "/auth/callback",
            ), origin=origin, csrf_key=bytes.fromhex(secret),
        )
    except (ValueError, TypeError):
        failure = True
    if failure:
        raise ValueError("Browser identity configuration is invalid.")
    raise AssertionError("Configuration validation must finish")
