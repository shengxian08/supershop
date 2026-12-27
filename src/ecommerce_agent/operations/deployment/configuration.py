"""Read only explicitly mounted deployment files; no dotenv or environment credential fallback."""

import json
import os
import stat
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from ecommerce_agent.core.settings import AppEnvironment, Settings

SECRET_ROOT = Path("/run/secrets")
STATIC_ROOT = "/app/frontend/dist"
IMAGE_ROOT = "/var/lib/ecommerce/images"


class DeploymentError(Exception):
    def __init__(self, code: str = "DEPLOYMENT_CONFIGURATION_INVALID") -> None:
        self.code = code
        super().__init__(code)


class FileSettings(Settings):
    model_config = SettingsConfigDict(env_file=None)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings,)


def read_secret(path: Path, *, maximum: int) -> str:
    try:
        if type(maximum) is not int or not 1 <= maximum <= 65536:
            raise ValueError
        absolute = path.absolute()
        if any(p.is_symlink() or p.is_junction() for p in (absolute, *absolute.parents)):
            raise ValueError
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        flags |= getattr(os, "O_BINARY", 0)
        with os.fdopen(os.open(path, flags), "rb") as file:
            metadata = os.fstat(file.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > maximum:
                raise ValueError
            data = file.read(maximum + 1)
            if len(data) > maximum:
                raise ValueError
        value = data.decode("utf-8").strip()
        if not value or "\x00" in value:
            raise ValueError
        return value
    except Exception:
        raise DeploymentError() from None


def _pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError
        value[key] = item
    return value


def _constant(value: str) -> None:
    raise ValueError


def load_settings(
    root: Path = SECRET_ROOT,
    *,
    static_root: str = STATIC_ROOT,
    image_root: str = IMAGE_ROOT,
) -> Settings:
    try:
        payload: Any = json.loads(
            read_secret(root / "commerce_application", maximum=32768),
            object_pairs_hook=_pairs,
            parse_constant=_constant,
        )
        blocked = {"environment", "database_url", "web_static_dir", "image_storage_dir"}
        if not isinstance(payload, dict) or any(
            key not in Settings.model_fields
            or key in blocked
            or key.startswith(("demo_", "development_"))
            for key in payload
        ):
            raise ValueError
        required = {
            "openai_api_key",
            "openai_model",
            "auth_issuer",
            "auth_audience",
            "auth_jwks_url",
            "auth_browser_client_id",
            "auth_browser_client_secret",
            "auth_browser_origin",
            "auth_browser_authorization_url",
            "auth_browser_token_url",
            "auth_browser_csrf_key",
        }
        if not required.issubset(payload) or any(not payload[key] for key in required):
            raise ValueError
        return FileSettings(
            **payload,
            database_url=SecretStr(read_secret(root / "commerce_database", maximum=4096)),
            environment=AppEnvironment.PRODUCTION,
            web_static_dir=static_root,
            image_storage_dir=image_root,
        )
    except Exception:
        raise DeploymentError() from None
