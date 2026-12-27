"""Evidence is explicit, private, original, and never retries unknown paid calls."""

import asyncio
import base64
import hashlib
import json
import sys
from pathlib import Path

import httpx
import pytest

from ecommerce_agent.infrastructure.media.live_verification import (
    check_environment,
    execute_verification,
)
from ecommerce_agent.infrastructure.models.openai_images import OpenAIImagesProvider
from ecommerce_agent.media.contracts import (
    ImageEditRequest,
    ImageGenerateRequest,
    ImageResult,
    RasterImage,
)
from ecommerce_agent.media.errors import ImageErrorCategory, ImageProviderError
from tests.infrastructure.models.test_openai_images import _body, _png


def environment(directory: Path) -> dict[str, str]:
    return {
        "ECOMMERCE_AGENT_OPENAI_IMAGES_API_KEY": "sk-private-test-only",
        "ECOMMERCE_AGENT_OPENAI_IMAGES_MODEL": "gpt-image-2.5-sunburst",
        "ECOMMERCE_AGENT_IMAGE_STORAGE_DIR": str(directory),
    }


def test_check_without_configuration_does_not_write_or_disclose(tmp_path: Path) -> None:
    checked = check_environment({}, None, tmp_path)
    assert checked.configuration is None
    assert checked.report == {
        "mode": "check",
        "ready": False,
        "api_key": False,
        "model": False,
        "private_output": False,
        "network_called": False,
    }
    assert list(tmp_path.iterdir()) == []


def test_check_uses_only_supplied_environment_and_never_reads_dotenv(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("PRIVATE_DOTENV_DO_NOT_READ", encoding="utf-8")
    checked = check_environment(environment(tmp_path), None, tmp_path)
    assert checked.configuration is not None
    assert checked.report["ready"] is True
    assert "sk-private" not in repr(checked)
    assert sorted(p.name for p in tmp_path.iterdir()) == [".env"]


@pytest.mark.parametrize("name", ["frontend/dist", "frontend/public", "served"])
def test_public_outputs_are_rejected(tmp_path: Path, name: str) -> None:
    destination = tmp_path / name / "images"
    destination.mkdir(parents=True)
    env = environment(destination)
    env["ECOMMERCE_AGENT_WEB_STATIC_DIR"] = str(tmp_path / "served")
    assert check_environment(env, None, tmp_path).configuration is None


@pytest.mark.parametrize("field", ["API_KEY", "MODEL"])
def test_invalid_configuration_is_payload_free(tmp_path: Path, field: str) -> None:
    env = environment(tmp_path)
    env[f"ECOMMERCE_AGENT_OPENAI_IMAGES_{field}"] = "private\ninvalid"
    checked = check_environment(env, None, tmp_path)
    assert checked.configuration is None
    assert "private\ninvalid" not in repr(checked)


@pytest.mark.asyncio
async def test_real_adapter_preserves_output_and_edits_generated_input(tmp_path: Path) -> None:
    calls: list[httpx.Request] = []
    raw = _png()

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        directories = list(tmp_path.glob("image-verification-*"))
        manifest = json.loads((directories[0] / "manifest.json").read_text())
        assert manifest["steps"][-1]["status"] == "outcome_unknown"
        body = json.loads(request.content)
        assert body["quality"] == "low" and body["size"] == "1024x1024"
        assert body["output_format"] == "png"
        if len(calls) == 2:
            assert body["images"] == [
                {
                    "image_url": "data:image/png;base64," + base64.b64encode(raw).decode(),
                }
            ]
        return httpx.Response(200, content=_body(raw), headers={"x-request-id": "req-synthetic"})

    config = check_environment(environment(tmp_path), None, tmp_path).configuration
    assert config is not None
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        outcome = await execute_verification(
            OpenAIImagesProvider(client=client, options=config.options),
            config.output,
        )
    assert outcome.exit_code == 0
    assert [str(call.url) for call in calls] == [
        "https://api.openai.com/v1/images/generations",
        "https://api.openai.com/v1/images/edits",
    ]
    manifest = json.loads(outcome.manifest.read_text())
    assert manifest["status"] == "succeeded"
    assert manifest["scope"] == "image_adapter_only"
    for step in manifest["steps"]:
        assert (outcome.manifest.parent / step["file"]).read_bytes() == raw
        assert step["sha256"] == hashlib.sha256(raw).hexdigest()
        assert step["usage"] is None
        assert step["model_source"] == "configured_request"
    assert "sk-private" not in outcome.manifest.read_text()


class FailingProvider:
    def __init__(self, fail_edit: bool, cancelled: bool = False) -> None:
        self.fail_edit = fail_edit
        self.cancelled = cancelled
        self.calls: list[str] = []

    async def generate(self, request: ImageGenerateRequest) -> ImageResult:
        self.calls.append("generate")
        if self.cancelled:
            raise asyncio.CancelledError
        if not self.fail_edit:
            raise ImageProviderError(category=ImageErrorCategory.TRANSPORT_ERROR)
        return ImageResult(
            image=RasterImage(data=_png(), media_type="image/png"),
            width=1024,
            height=1024,
            model="test-model",
        )

    async def edit(self, request: ImageEditRequest) -> ImageResult:
        self.calls.append("edit")
        raise ImageProviderError(category=ImageErrorCategory.TIMEOUT)


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_edit", [False, True])
async def test_unknown_outcome_is_not_retried_and_keeps_partial_evidence(
    tmp_path: Path,
    fail_edit: bool,
) -> None:
    provider = FailingProvider(fail_edit)
    outcome = await execute_verification(provider, tmp_path)
    assert outcome.exit_code == (3 if fail_edit else 1)
    assert provider.calls == (["generate", "edit"] if fail_edit else ["generate"])
    manifest = json.loads(outcome.manifest.read_text())
    assert manifest["status"] == ("partial" if fail_edit else "failed")
    assert manifest["steps"][-1]["status"] == "outcome_unknown"
    assert (outcome.manifest.parent / "generate.png").exists() is fail_edit


@pytest.mark.asyncio
async def test_cancel_preserves_uncertainty_before_propagating(tmp_path: Path) -> None:
    provider = FailingProvider(False, cancelled=True)
    with pytest.raises(asyncio.CancelledError):
        await execute_verification(provider, tmp_path)
    manifest = json.loads(next(tmp_path.glob("*/manifest.json")).read_text())
    assert manifest["status"] == "interrupted"
    assert manifest["steps"][0]["status"] == "outcome_unknown"
    assert provider.calls == ["generate"]


def test_cli_default_does_not_call_provider_even_when_ready(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts import verify_live_images

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("scripts.verify_live_images.os.environ", environment(tmp_path))
    monkeypatch.setattr(sys, "argv", ["verify_live_images.py"])

    async def unexpected(*_: object) -> None:
        pytest.fail("Offline check attempted a paid call")

    monkeypatch.setattr(verify_live_images, "execute_live", unexpected)
    assert verify_live_images.main() == 0
    assert json.loads(capsys.readouterr().out)["network_called"] is False
    assert list(tmp_path.iterdir()) == []


def test_cli_execute_missing_configuration_cannot_call_provider(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts import verify_live_images

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("scripts.verify_live_images.os.environ", {})
    monkeypatch.setattr(sys, "argv", ["verify_live_images.py", "--execute"])
    assert verify_live_images.main() == 2
    assert json.loads(capsys.readouterr().out)["ready"] is False
    assert list(tmp_path.iterdir()) == []


def test_cli_rejects_project_static_output_when_started_from_another_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts import verify_live_images

    project = tmp_path / "project"
    public = project / "frontend" / "dist"
    public.mkdir(parents=True)
    working = tmp_path / "elsewhere"
    working.mkdir()
    monkeypatch.chdir(working)
    monkeypatch.setattr(
        verify_live_images, "__file__", str(project / "scripts" / "verify_live_images.py")
    )
    monkeypatch.setattr("scripts.verify_live_images.os.environ", environment(public))
    monkeypatch.setattr(sys, "argv", ["verify_live_images.py"])
    assert verify_live_images.main() == 2
    assert json.loads(capsys.readouterr().out)["private_output"] is False
