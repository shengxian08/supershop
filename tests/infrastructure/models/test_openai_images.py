"""Real HTTP serialization and raster decoding, with network replaced by MockTransport."""

import asyncio
import base64
import io
import json
import traceback
from collections.abc import AsyncIterator

import httpx
import pytest
from PIL import Image
from pydantic import SecretStr, ValidationError

from ecommerce_agent.infrastructure.models import openai_images as provider_module
from ecommerce_agent.media import contracts
from ecommerce_agent.media.errors import ImageProviderError


def _png(size: tuple[int, int] = (1024, 1024)) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", size, "white").save(output, format="PNG")
    return output.getvalue()


def _raster(format_name: str = "PNG", mode: str = "RGB", *, animated: bool = False) -> bytes:
    output = io.BytesIO()
    image = Image.new(mode, (1024, 1024), "white")
    if animated:
        image.save(
            output,
            format=format_name,
            save_all=True,
            append_images=[Image.new(mode, (1024, 1024), "black")],
            duration=100,
            loop=0,
        )
    else:
        image.save(output, format=format_name)
    return output.getvalue()


def _body(data: bytes | None = None, **extra: object) -> bytes:
    return json.dumps(
        {
            "data": [{"b64_json": base64.b64encode(data or _png()).decode("ascii")}],
            **extra,
        }
    ).encode()


def _options(**overrides: object) -> provider_module.OpenAIImagesOptions:
    return provider_module.OpenAIImagesOptions.model_validate(
        {
            "api_key": "sk-test-image-private",
            "model": "gpt-image-2.5-sunburst",
            **overrides,
        }
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("after_dispatch", [False, True])
async def test_local_capacity_distinguishes_dispatch_and_preserves_request_id(
    after_dispatch: bool,
) -> None:
    calls = 0

    async def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        await provider._work._slots.acquire()
        await provider._work._slots.acquire()
        return httpx.Response(200, headers={"x-request-id": "known-request"}, content=_body())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = provider_module.OpenAIImagesProvider(client=client, options=_options())
        if not after_dispatch:
            await provider._work._slots.acquire()
            await provider._work._slots.acquire()
        with pytest.raises(ImageProviderError) as raised:
            await provider.generate(contracts.ImageGenerateRequest(prompt="product"))
        assert raised.value.retryable is (not after_dispatch)
        assert raised.value.provider_request_id == ("known-request" if after_dispatch else None)
        assert calls == int(after_dispatch)


class CountingStream(httpx.AsyncByteStream):
    def __init__(self, *chunks: bytes) -> None:
        self.chunks = chunks
        self.iterations = 0
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self.chunks:
            self.iterations += 1
            yield chunk

    async def aclose(self) -> None:
        self.closed = True


async def _failure(
    response: httpx.Response,
    **options: object,
) -> ImageProviderError:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: response),
        follow_redirects=True,
    ) as client:
        provider = provider_module.OpenAIImagesProvider(client=client, options=_options(**options))
        with pytest.raises(ImageProviderError) as raised:
            await provider.generate(
                contracts.ImageGenerateRequest(prompt="private-prompt-sentinel")
            )
        assert not client.is_closed
        return raised.value


@pytest.mark.asyncio
async def test_generate_posts_once_decodes_image_and_borrows_client() -> None:
    from ecommerce_agent.infrastructure.models.openai_images import (
        OpenAIImagesOptions,
        OpenAIImagesProvider,
    )
    from ecommerce_agent.media.contracts import ImageGenerateRequest

    source = _png()
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            headers={"x-request-id": "req_image_1"},
            json={"data": [{"b64_json": base64.b64encode(source).decode("ascii")}]},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = OpenAIImagesProvider(
            client=client,
            options=OpenAIImagesOptions(
                api_key=SecretStr("sk-test-image-private"), model="gpt-image-2.5-sunburst"
            ),
        )
        result = await provider.generate(ImageGenerateRequest(prompt="Create a product photo."))

        assert result.image.data == source
        assert result.image.media_type == "image/png"
        assert (result.width, result.height) == (1024, 1024)
        assert result.model == "gpt-image-2.5-sunburst"
        assert result.provider_request_id == "req_image_1"
        assert result.usage is None
        assert not client.is_closed
        assert not hasattr(provider, "aclose")
        assert len(calls) == 1
        assert str(calls[0].url) == "https://api.openai.com/v1/images/generations"
        assert calls[0].headers["authorization"] == "Bearer sk-test-image-private"
        assert calls[0].headers["accept-encoding"] == "identity"
        assert json.loads(calls[0].content) == {
            "model": "gpt-image-2.5-sunburst",
            "prompt": "Create a product photo.",
            "n": 1,
            "size": "1024x1024",
            "quality": "medium",
            "output_format": "png",
            "background": "opaque",
            "moderation": "auto",
            "stream": False,
        }


@pytest.mark.parametrize(
    "values",
    [
        {"prompt": " "},
        {"prompt": "x" * 32001},
        {"prompt": "\ud800"},
        {"prompt": "\x00"},
        {"prompt": 2},
        {"model": "attacker-model"},
        {"url": "http://127.0.0.1"},
        {"n": 4},
        {"size": "1x1"},
        {"output_format": "svg"},
        {"output_format": "jpeg", "background": "transparent"},
    ],
)
def test_request_rejects_invalid_or_provider_owned_configuration(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as raised:
        contracts.ImageGenerateRequest.model_validate(
            {"prompt": "private-prompt-sentinel", **values}
        )
    assert "input_value" not in str(raised.value)
    assert "private-prompt-sentinel" not in str(raised.value)


@pytest.mark.parametrize(
    "values",
    [
        {"model": " "},
        {"model": "x" * 257},
        {"api_key": " "},
        {"model": "secret\nmodel"},
        {"api_key": "private\nsecret"},
        {"max_response_bytes": 0},
        {"max_response_bytes": True},
        {"max_input_bytes": -1},
        {"max_output_bytes": 0},
        {"max_pixels": 0},
        {"timeout_seconds": float("inf")},
        {"timeout_seconds": True},
        {"endpoint": "https://attacker.example"},
    ],
)
def test_options_are_strict_bounded_and_secret_safe(values: dict[str, object]) -> None:
    with pytest.raises(ValidationError) as raised:
        _options(**values)
    assert "input_value" not in str(raised.value)
    assert "sk-test-image-private" not in str(raised.value)


def test_options_and_binary_requests_do_not_expose_contents_in_repr() -> None:
    assert "sk-test-image-private" not in repr(_options())
    assert "sk-test-image-private" not in _options().model_dump_json()
    request = contracts.ImageEditRequest(
        prompt="private-prompt-sentinel",
        images=(contracts.RasterImage(data=b"private-image-sentinel", media_type="image/png"),),
    )
    assert "private-prompt-sentinel" not in repr(request)
    assert "private-image-sentinel" not in repr(request)


@pytest.mark.asyncio
async def test_edit_sends_validated_local_images_and_mask_as_json_data_urls() -> None:
    image = _raster()
    mask = _raster(mode="RGBA")
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, content=_body())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = provider_module.OpenAIImagesProvider(client=client, options=_options())
        result = await provider.edit(
            contracts.ImageEditRequest(
                prompt="Change the background.",
                images=(contracts.RasterImage(data=image, media_type="image/png"),),
                mask=contracts.RasterImage(data=mask, media_type="image/png"),
            )
        )
    assert result.image.data == image
    assert len(calls) == 1
    assert str(calls[0].url) == "https://api.openai.com/v1/images/edits"
    payload = json.loads(calls[0].content)
    assert payload["images"] == [
        {"image_url": "data:image/png;base64," + base64.b64encode(image).decode()}
    ]
    assert payload["mask"] == {
        "image_url": "data:image/png;base64," + base64.b64encode(mask).decode()
    }
    assert "input_fidelity" not in payload


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "image,mime,mask",
    [
        (b"<svg>malicious</svg>", "image/png", None),
        (_png()[:50], "image/png", None),
        (_png(), "image/jpeg", None),
        (_raster("GIF"), "image/png", None),
        (_raster("PNG", animated=True), "image/png", None),
        (_png(), "image/png", _png()),
        (_png(), "image/png", _png((8, 8))),
    ],
    ids=lambda value: "bytes" if isinstance(value, bytes) else None,
)
async def test_invalid_edit_input_never_reaches_network(
    image: bytes,
    mime: str,
    mask: bytes | None,
) -> None:
    calls = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=_body())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = provider_module.OpenAIImagesProvider(client=client, options=_options())
        request = contracts.ImageEditRequest.model_validate(
            {
                "prompt": "Edit.",
                "images": [{"data": image, "media_type": mime}],
                "mask": {"data": mask, "media_type": "image/png"} if mask else None,
            }
        )
        with pytest.raises(ImageProviderError) as raised:
            await provider.edit(request)
        assert raised.value.category == "invalid_request"
    assert calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"max_request_bytes": 10},
        {"max_input_bytes": 10},
        {"max_total_input_bytes": 10},
        {"max_pixels": 50},
    ],
)
async def test_edit_byte_and_pixel_limits_are_checked_before_dispatch(
    overrides: dict[str, object],
) -> None:
    calls = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=_body())

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        provider = provider_module.OpenAIImagesProvider(
            client=client, options=_options(**overrides)
        )
        with pytest.raises(ImageProviderError) as raised:
            await provider.edit(
                contracts.ImageEditRequest(
                    prompt="Edit.",
                    images=(contracts.RasterImage(data=_png(), media_type="image/png"),),
                )
            )
    assert raised.value.category == "invalid_request"
    assert calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "format_name,mime", [("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")]
)
async def test_output_format_matches_actual_decoded_raster(format_name: str, mime: str) -> None:
    data = _raster(format_name)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=_body(data)))
    ) as client:
        result = await provider_module.OpenAIImagesProvider(
            client=client, options=_options()
        ).generate(
            contracts.ImageGenerateRequest.model_validate(
                {"prompt": "Photo.", "output_format": format_name.lower()}
            ),
        )
    assert result.image.media_type == mime
    assert result.image.data == data


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        b"not-json-private-body",
        b"[]",
        b'{"data":[]}',
        b'{"data":[{}]}',
        b'{"data":[{"b64_json":"%%%"}]}',
        b'{"data":[{"b64_json":"eA==\\n"}]}',
        b'{"data":[{"b64_json":3}]}',
        b'{"data":[{"url":"http://127.0.0.1"}]}',
        b'{"data":[{"b64_json":"eA=="}],"data":[]}',
        b'{"data":[{"b64_json":"eA=="}],"usage":NaN}',
        _body(b"<html>private-body</html>"),
        _body(_png()[:60]),
        _body(_raster("JPEG")),
        _body(_raster("PNG", animated=True)),
        _body(_png((1, 1))),
    ],
    ids=lambda value: "payload" if isinstance(value, bytes) else None,
)
async def test_malformed_json_base64_or_raster_is_rejected(payload: bytes) -> None:
    error = await _failure(httpx.Response(200, content=payload))
    assert error.category == "invalid_response"
    assert not error.retryable


@pytest.mark.asyncio
async def test_more_than_one_output_is_rejected() -> None:
    payload = json.loads(_body())
    payload["data"] *= 2
    assert (await _failure(httpx.Response(200, json=payload))).category == "invalid_response"


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [{"max_output_bytes": 10}, {"max_pixels": 50}])
async def test_decoded_output_has_independent_byte_and_pixel_limits(
    overrides: dict[str, object],
) -> None:
    assert (
        await _failure(httpx.Response(200, content=_body()), **overrides)
    ).category == "invalid_response"


@pytest.mark.asyncio
async def test_exact_body_bound_succeeds_and_closes_response() -> None:
    body = _body()
    stream = CountingStream(body)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream))
    ) as client:
        await provider_module.OpenAIImagesProvider(
            client=client, options=_options(max_response_bytes=len(body))
        ).generate(
            contracts.ImageGenerateRequest(prompt="Photo."),
        )
    assert stream.closed


@pytest.mark.asyncio
async def test_stream_stops_at_first_oversized_chunk_and_closes_response() -> None:
    stream = CountingStream(b"x" * 11, b"not-read")
    error = await _failure(httpx.Response(200, stream=stream), max_response_bytes=10)
    assert error.category == "response_too_large"
    assert stream.iterations == 1
    assert stream.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers,category",
    [
        ({"content-length": "11"}, "response_too_large"),
        ({"content-length": "-1"}, "invalid_response"),
        ({"content-length": "9" * 21}, "invalid_response"),
        ({"content-encoding": "gzip"}, "invalid_response"),
        ({"content-type": "text/html"}, "invalid_response"),
    ],
)
async def test_response_headers_are_checked_before_body(
    headers: dict[str, str],
    category: str,
) -> None:
    stream = CountingStream(b"private-body")
    error = await _failure(
        httpx.Response(200, headers=headers, stream=stream), max_response_bytes=10
    )
    assert error.category == category
    assert stream.iterations == 0
    assert stream.closed


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,code,category,retryable",
    [
        (401, "invalid_api_key", "authentication", False),
        (403, "permission_denied", "authentication", False),
        (429, "insufficient_quota", "quota", False),
        (429, "rate_limit_exceeded", "rate_limit", True),
        (400, "moderation_blocked", "refused", False),
        (400, "invalid_image", "invalid_request", False),
        (500, "server_error", "http_error", True),
        (302, "", "http_error", False),
    ],
)
async def test_http_failures_are_sanitized_and_never_retried(
    status: int,
    code: str,
    category: str,
    retryable: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls = 0
    response = httpx.Response(
        status,
        headers={
            "x-request-id": "req_image_error",
            "location": "https://attacker.example/leak",
        },
        json={"error": {"code": code, "message": "private-provider-body-sentinel"}},
    )

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return response

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handle), follow_redirects=True
    ) as client:
        with pytest.raises(ImageProviderError) as raised:
            await provider_module.OpenAIImagesProvider(client=client, options=_options()).generate(
                contracts.ImageGenerateRequest(prompt="private-prompt-sentinel"),
            )
    error = raised.value
    assert error.category == category
    assert error.retryable is retryable
    assert error.http_status == status
    assert error.provider_request_id == "req_image_error"
    assert calls == 1
    rendered = str(error) + repr(error) + caplog.text + "".join(traceback.format_exception(error))
    for sentinel in ("private-provider-body-sentinel", "sk-test-image-private"):
        assert sentinel not in rendered
    assert error.__context__ is None


@pytest.mark.asyncio
async def test_transport_timeout_is_sanitized_and_not_retried() -> None:
    calls = 0

    def handle(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        raise httpx.ReadTimeout("private-transport-sentinel", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ImageProviderError) as raised:
            await provider_module.OpenAIImagesProvider(client=client, options=_options()).generate(
                contracts.ImageGenerateRequest(prompt="Photo."),
            )
    assert raised.value.category == "timeout"
    assert not raised.value.retryable
    assert raised.value.__context__ is None
    assert "private-transport-sentinel" not in "".join(traceback.format_exception(raised.value))
    assert calls == 1


@pytest.mark.asyncio
async def test_total_deadline_bounds_hanging_transport() -> None:
    async def handle(_: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ImageProviderError) as raised:
            await provider_module.OpenAIImagesProvider(
                client=client, options=_options(timeout_seconds=0.01)
            ).generate(
                contracts.ImageGenerateRequest(prompt="Photo."),
            )
    assert raised.value.category == "timeout"


@pytest.mark.asyncio
async def test_cancellation_propagates_and_closes_active_response() -> None:
    started = asyncio.Event()

    class WaitingStream(CountingStream):
        async def __aiter__(self) -> AsyncIterator[bytes]:
            started.set()
            await asyncio.Event().wait()
            yield b""

    stream = WaitingStream()
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream))
    ) as client:
        provider = provider_module.OpenAIImagesProvider(client=client, options=_options())
        task = asyncio.create_task(
            provider.generate(contracts.ImageGenerateRequest(prompt="Photo."))
        )
        await asyncio.wait_for(started.wait(), timeout=1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stream.closed
        assert not client.is_closed


@pytest.mark.asyncio
async def test_usage_is_optional_bounded_and_typed() -> None:
    usage = {
        "input_tokens": 10,
        "output_tokens": 20,
        "total_tokens": 30,
        "input_tokens_details": {"text_tokens": 3, "image_tokens": 7},
    }
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=_body(usage=usage)))
    ) as client:
        result = await provider_module.OpenAIImagesProvider(
            client=client, options=_options()
        ).generate(
            contracts.ImageGenerateRequest(prompt="Photo."),
        )
    assert result.usage is not None
    assert result.usage.input_tokens == 10
    assert result.usage.output_tokens == 20
    assert result.usage.total_tokens == 30
    assert result.usage.image_input_tokens == 7
    assert result.usage.text_input_tokens == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "usage",
    [
        {"input_tokens": True, "output_tokens": 2},
        {"input_tokens": -1, "output_tokens": 2},
        {"input_tokens": 1, "output_tokens": 2, "total_tokens": 4},
        {"input_tokens": 1, "output_tokens": 2, "input_tokens_details": {"image_tokens": 5}},
    ],
)
async def test_malformed_usage_is_unknown_without_losing_valid_image(
    usage: dict[str, object],
) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                content=_body(usage=usage),
            )
        )
    ) as client:
        result = await provider_module.OpenAIImagesProvider(
            client=client, options=_options()
        ).generate(
            contracts.ImageGenerateRequest(prompt="Photo."),
        )
    assert result.image.data == _png()
    assert result.usage is None


@pytest.mark.asyncio
async def test_invalid_request_id_is_not_persisted() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                headers={"x-request-id": "x" * 513},
                content=_body(),
            )
        )
    ) as client:
        result = await provider_module.OpenAIImagesProvider(
            client=client, options=_options()
        ).generate(
            contracts.ImageGenerateRequest(prompt="Photo."),
        )
    assert result.provider_request_id is None


@pytest.mark.asyncio
async def test_transparent_request_rejects_image_without_alpha_channel() -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                content=_body(),
            )
        )
    ) as client:
        with pytest.raises(ImageProviderError) as raised:
            await provider_module.OpenAIImagesProvider(client=client, options=_options()).generate(
                contracts.ImageGenerateRequest(prompt="Photo.", background="transparent"),
            )
    assert raised.value.category == "invalid_response"


@pytest.mark.asyncio
async def test_response_size_error_keeps_valid_request_id() -> None:
    error = await _failure(
        httpx.Response(
            200,
            headers={"x-request-id": "req_size_error", "content-length": "100"},
            stream=CountingStream(b"not-read"),
        ),
        max_response_bytes=10,
    )
    assert error.provider_request_id == "req_size_error"


@pytest.mark.asyncio
async def test_user_correctable_error_is_never_retryable() -> None:
    error = await _failure(
        httpx.Response(
            429,
            json={
                "error": {
                    "code": "invalid_reference",
                    "type": "image_generation_user_error",
                }
            },
        )
    )
    assert error.category == "invalid_request"
    assert not error.retryable


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [99, 600, 999])
async def test_unsupported_http_status_remains_a_safe_provider_failure(status: int) -> None:
    error = await _failure(httpx.Response(status, headers={"x-request-id": "req_nonstandard"}))
    assert error.category == "invalid_response"
    assert error.http_status is None
    assert error.provider_request_id == "req_nonstandard"
    assert not error.retryable


@pytest.mark.asyncio
async def test_constructed_invalid_request_cannot_bypass_preflight_validation() -> None:
    calls = 0

    def handle(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, content=_body())

    request = contracts.ImageGenerateRequest.model_construct(prompt="Photo.", size="8x8")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ImageProviderError) as raised:
            await provider_module.OpenAIImagesProvider(client=client, options=_options()).generate(
                request
            )
    assert calls == 0
    assert raised.value.category == "invalid_request"
