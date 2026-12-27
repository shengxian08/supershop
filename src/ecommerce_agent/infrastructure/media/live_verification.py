"""Explicit Images adapter acceptance; no settings-file loading or automatic retries."""

import asyncio
import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
from pydantic import SecretStr

from ecommerce_agent.infrastructure.media.configuration import private_image_directory
from ecommerce_agent.infrastructure.models.openai_images import (
    OpenAIImagesOptions,
    OpenAIImagesProvider,
)
from ecommerce_agent.media.contracts import (
    ImageEditRequest,
    ImageGenerateRequest,
    ImageProvider,
    ImageResult,
)
from ecommerce_agent.media.errors import ImageErrorCategory, ImageProviderError

_PREFIX = "ECOMMERCE_AGENT_"
_GENERATE = (
    "Studio product photograph of one plain unbranded teal ceramic mug on a white "
    "background, soft natural shadow, centered, no text, no logo, no people."
)
_EDIT = (
    "Keep the same mug, shape, angle and white background. Change only the mug's "
    "glaze from teal to warm terracotta. No text, no logo, no people."
)


@dataclass(frozen=True)
class LiveConfiguration:
    options: OpenAIImagesOptions = field(repr=False)
    output: Path = field(repr=False)


@dataclass(frozen=True)
class ConfigurationCheck:
    report: dict[str, object]
    configuration: LiveConfiguration | None = field(repr=False)


@dataclass(frozen=True)
class VerificationOutcome:
    exit_code: int
    manifest: Path


def check_environment(
    environment: Mapping[str, str],
    output_directory: str | None,
    working_directory: Path,
    *,
    project_directory: Path | None = None,
) -> ConfigurationCheck:
    """Read supplied process values only; check never opens a client or writes a file."""
    key = environment.get(_PREFIX + "OPENAI_IMAGES_API_KEY") or environment.get(
        _PREFIX + "OPENAI_API_KEY",
        "",
    )
    model = environment.get(_PREFIX + "OPENAI_IMAGES_MODEL", "")
    options: OpenAIImagesOptions | None = None
    key_valid = bool(key) and all(0x21 <= ord(c) <= 0x7E for c in key)
    model_valid = 1 <= len(model.strip()) <= 256 and all(
        0x21 <= ord(c) <= 0x7E for c in model.strip()
    )
    if key_valid and model_valid:
        options = OpenAIImagesOptions(api_key=SecretStr(key), model=model)
    output: Path | None = None
    raw_output = output_directory or environment.get(_PREFIX + "IMAGE_STORAGE_DIR")
    if raw_output:
        try:
            requested = Path(raw_output)
            if not requested.is_absolute():
                requested = working_directory / requested
            configured_static = tuple(
                str(working_directory / value)
                for name in ("WEB_STATIC_DIR", "DEMO_STATIC_DIR")
                if (value := environment.get(_PREFIX + name))
            )
            candidate = private_image_directory(str(requested), configured_static)
            defaults = (
                root / "frontend" / name
                for root in (working_directory, project_directory or working_directory)
                for name in ("dist", "public")
            )
            if not any(candidate.is_relative_to(public.resolve()) for public in defaults):
                output = candidate
        except (ValueError, OSError):
            pass
    configuration = (
        LiveConfiguration(options, output) if options is not None and output is not None else None
    )
    return ConfigurationCheck(
        {
            "mode": "check",
            "ready": configuration is not None,
            "api_key": key_valid,
            "model": model_valid,
            "private_output": output is not None,
            "network_called": False,
        },
        configuration,
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write_manifest(path: Path, manifest: dict[str, object]) -> None:
    temporary = path.with_name(f".manifest-{uuid4().hex}.tmp")
    with temporary.open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=True, indent=2, allow_nan=False)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


def _save_result(directory: Path, operation: str, result: ImageResult) -> dict[str, object]:
    if result.image.media_type != "image/png":
        raise ImageProviderError(category=ImageErrorCategory.INVALID_RESPONSE)
    filename = f"{operation}.png"
    with (directory / filename).open("xb") as stream:
        stream.write(result.image.data)
        stream.flush()
        os.fsync(stream.fileno())
    return {
        "status": "succeeded",
        "file": filename,
        "sha256": hashlib.sha256(result.image.data).hexdigest(),
        "width": result.width,
        "height": result.height,
        "model": result.model,
        # Images adapter reports the configured name; no resolved model is inferred.
        "model_source": "configured_request",
        "provider_request_id": result.provider_request_id,
        "usage": result.usage.model_dump(mode="json") if result.usage is not None else None,
        "completed_at": _now(),
    }


async def execute_verification(provider: ImageProvider, output: Path) -> VerificationOutcome:
    """Explicit caller-owned execution; each operation is attempted at most once."""
    directory = output / f"image-verification-{uuid4().hex}"
    directory.mkdir(mode=0o700)
    path = directory / "manifest.json"
    steps: list[dict[str, object]] = []
    manifest: dict[str, object] = {
        "version": 1,
        "scope": "image_adapter_only",
        "status": "running",
        "started_at": _now(),
        "steps": steps,
        "automatic_retry": False,
        "quality": "low",
        "size": "1024x1024",
        "output_format": "png",
    }
    _write_manifest(path, manifest)
    generated: ImageResult | None = None
    completed = 0
    try:
        for operation in ("generate", "edit"):
            step: dict[str, object] = {
                "operation": operation,
                "attempt": 1,
                "started_at": _now(),
                "status": "outcome_unknown",
            }
            steps.append(step)
            # Durable intent before I/O: process loss never falsely implies no charge.
            _write_manifest(path, manifest)
            if operation == "generate":
                result = await provider.generate(
                    ImageGenerateRequest(prompt=_GENERATE, quality="low")
                )
                generated = result
            else:
                assert generated is not None
                result = await provider.edit(
                    ImageEditRequest(
                        prompt=_EDIT,
                        quality="low",
                        images=(generated.image,),
                    )
                )
            step.update(_save_result(directory, operation, result))
            completed += 1
            _write_manifest(path, manifest)
    except asyncio.CancelledError:
        manifest.update(status="interrupted", completed_at=_now())
        _write_manifest(path, manifest)
        raise
    except ImageProviderError as error:
        steps[-1].update(
            error_category=error.category.value, provider_request_id=error.provider_request_id
        )
        manifest.update(status="partial" if completed else "failed", completed_at=_now())
        _write_manifest(path, manifest)
        return VerificationOutcome(3 if completed else 1, path)
    except Exception:
        # Do not serialize exception text, request objects, environment or secrets.
        manifest.update(status="partial" if completed else "failed", completed_at=_now())
        if steps:
            steps[-1]["error_category"] = "local_failure"
        _write_manifest(path, manifest)
        return VerificationOutcome(3 if completed else 1, path)
    manifest.update(status="succeeded", completed_at=_now())
    _write_manifest(path, manifest)
    return VerificationOutcome(0, path)


async def execute_live(configuration: LiveConfiguration) -> VerificationOutcome:
    async with httpx.AsyncClient(
        trust_env=False,
        follow_redirects=False,
        transport=httpx.AsyncHTTPTransport(retries=0, trust_env=False),
    ) as client:
        return await execute_verification(
            OpenAIImagesProvider(client=client, options=configuration.options),
            configuration.output,
        )
