"""Caller-owned Images API HTTP adapter; no database or conversation dependency."""

import asyncio
import base64
import binascii
import io
import json
from dataclasses import dataclass
from typing import Annotated, Literal, NoReturn, cast

import httpx
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from ecommerce_agent.infrastructure.media.concurrency import BoundedBlockingWork
from ecommerce_agent.media.assets import AssetError
from ecommerce_agent.media.contracts import (
    ImageEditRequest,
    ImageGenerateRequest,
    ImageMediaType,
    ImageResult,
    ImageUsage,
    RasterImage,
)
from ecommerce_agent.media.errors import (
    ImageErrorCategory,
    ImageProviderError,
    valid_provider_request_id,
)

_ENDPOINTS = {
    "generate": "https://api.openai.com/v1/images/generations",
    "edit": "https://api.openai.com/v1/images/edits",
}
_MIME_TYPES = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}
_MAX_DATA_URL_CHARACTERS = 20_971_520
type PositiveLimit = Annotated[int, Field(strict=True, gt=0)]


class OpenAIImagesOptions(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    api_key: SecretStr
    model: str = Field(strict=True, min_length=1, max_length=256)
    max_request_bytes: PositiveLimit = Field(default=33_554_432, le=67_108_864)
    max_response_bytes: PositiveLimit = Field(default=25_165_824, le=67_108_864)
    max_input_bytes: PositiveLimit = Field(default=10_485_760, le=15_728_000)
    max_total_input_bytes: PositiveLimit = Field(default=20_971_520, le=41_943_040)
    max_output_bytes: PositiveLimit = Field(default=16_777_216, le=33_554_432)
    max_pixels: PositiveLimit = Field(default=16_000_000, le=16_000_000)
    max_input_images: PositiveLimit = Field(default=4, le=16)
    timeout_seconds: float = Field(default=180.0, strict=True, gt=0, le=600, allow_inf_nan=False)

    @field_validator("model", mode="before")
    @classmethod
    def validate_model(cls, value: object) -> object:
        if isinstance(value, str):
            trimmed = value.strip()
            if not trimmed or any(not (0x21 <= ord(c) <= 0x7E) for c in trimmed):
                raise ValueError("Invalid image model")
            return trimmed
        return value

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value()
        if not raw.strip() or any(not (0x21 <= ord(c) <= 0x7E) for c in raw):
            raise ValueError("Invalid image API key")
        return value


@dataclass(frozen=True, slots=True)
class RasterInfo:
    width: int
    height: int
    has_alpha: bool


def inspect_raster_image(image: RasterImage, *, max_bytes: int, max_pixels: int) -> RasterInfo:
    """Decode one bounded still raster; callers should run this off the event loop.

    Does not change Pillow's global decoder or decompression-bomb settings.
    The returned bytes are never rewritten, preserving original provenance metadata.
    """
    invalid = False
    try:
        if type(image.data) is not bytes or not 0 < len(image.data) <= max_bytes:
            raise ValueError("Invalid raster")
        with Image.open(io.BytesIO(image.data), formats=list(_MIME_TYPES)) as raster:
            width, height = raster.size
            if (
                width <= 0
                or height <= 0
                or width * height > max_pixels
                or _MIME_TYPES.get(raster.format or "") != image.media_type
                or getattr(raster, "n_frames", 1) != 1
            ):
                raise ValueError("Invalid raster")
            has_alpha = "A" in raster.getbands() or "transparency" in raster.info
            raster.verify()
        with Image.open(io.BytesIO(image.data), formats=list(_MIME_TYPES)) as raster:
            raster.load()
        return RasterInfo(width, height, has_alpha)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        invalid = True
    if invalid:
        raise ValueError("Invalid raster image")
    raise AssertionError("Raster inspection must finish")


def _reject(category: ImageErrorCategory = ImageErrorCategory.INVALID_RESPONSE) -> NoReturn:
    raise ImageProviderError(category=category)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise ValueError("Invalid image JSON")
        result[name] = value
    return result


def _reject_constant(_: str) -> NoReturn:
    raise ValueError("Invalid image JSON")


def _decode_json(body: bytes) -> dict[str, object]:
    try:
        value: object = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
        if isinstance(value, dict):
            return value
    except (ValueError, UnicodeError, RecursionError):
        pass
    _reject()


def _request_id(headers: httpx.Headers) -> str | None:
    values = headers.get_list("x-request-id")
    return values[0] if len(values) == 1 and valid_provider_request_id(values[0]) else None


def _usage(value: object) -> ImageUsage | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        return None
    details = value.get("input_tokens_details", {})
    if not isinstance(details, dict):
        return None
    try:
        return ImageUsage.model_validate(
            {
                "input_tokens": value.get("input_tokens"),
                "output_tokens": value.get("output_tokens"),
                "total_tokens": value.get("total_tokens"),
                "image_input_tokens": details.get("image_tokens"),
                "text_input_tokens": details.get("text_tokens"),
            }
        )
    except ValueError:
        return None


class OpenAIImagesProvider:
    """One HTTP call per invocation, with a caller-owned client and no retry policy."""

    def __init__(self, *, client: httpx.AsyncClient, options: OpenAIImagesOptions) -> None:
        self._client = client
        self._options = options
        self._work = BoundedBlockingWork(2)

    async def generate(self, request: ImageGenerateRequest) -> ImageResult:
        return await self._invoke("generate", request)

    async def edit(self, request: ImageEditRequest) -> ImageResult:
        return await self._invoke("edit", request)

    async def _invoke(
        self,
        operation: Literal["generate", "edit"],
        request: ImageGenerateRequest,
    ) -> ImageResult:
        failure: tuple[ImageErrorCategory, bool, int | None, str | None]
        try:
            async with asyncio.timeout(self._options.timeout_seconds):
                body = await self._work.run(self._request_body, operation, request)
                return await self._send(operation, body, request)
        except asyncio.CancelledError:
            raise
        except AssetError:
            failure = (ImageErrorCategory.RATE_LIMIT, True, None, None)
        except ImageProviderError as error:
            failure = (
                error.category,
                error.retryable,
                error.http_status,
                error.provider_request_id,
            )
        except (httpx.TimeoutException, TimeoutError):
            failure = (ImageErrorCategory.TIMEOUT, False, None, None)
        except httpx.TransportError:
            # A transport loss after dispatch has an unknown charging outcome.
            failure = (ImageErrorCategory.TRANSPORT_ERROR, False, None, None)
        # Raise outside the caught exception context: no HTTP request/body retained in the cause.
        raise ImageProviderError(
            category=failure[0],
            retryable=failure[1],
            http_status=failure[2],
            provider_request_id=failure[3],
        )

    def _request_body(self, operation: str, request: ImageGenerateRequest) -> bytes:
        try:
            expected = ImageEditRequest if operation == "edit" else ImageGenerateRequest
            if type(request) is not expected:
                _reject(ImageErrorCategory.INVALID_REQUEST)
            # Revalidate even when an internal caller used model_construct/model_copy.
            validated = expected.model_validate(request.model_dump())
            payload: dict[str, object] = {
                "prompt": validated.prompt,
                "size": validated.size,
                "quality": validated.quality,
                "output_format": validated.output_format,
                "background": validated.background,
                "model": self._options.model,
                "n": 1,
                "moderation": "auto",
                "stream": False,
            }
            if isinstance(validated, ImageEditRequest):
                self._edit_payload(payload, validated)
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if len(body) > self._options.max_request_bytes:
                _reject(ImageErrorCategory.INVALID_REQUEST)
            return body
        except (ValueError, TypeError, AttributeError):
            pass
        _reject(ImageErrorCategory.INVALID_REQUEST)

    def _edit_payload(self, payload: dict[str, object], request: ImageEditRequest) -> None:
        inputs = request.images + ((request.mask,) if request.mask is not None else ())
        if (
            len(request.images) > self._options.max_input_images
            or sum(len(image.data) for image in inputs) > self._options.max_total_input_bytes
        ):
            _reject(ImageErrorCategory.INVALID_REQUEST)
        infos = [
            inspect_raster_image(
                image,
                max_bytes=self._options.max_input_bytes,
                max_pixels=self._options.max_pixels,
            )
            for image in inputs
        ]
        if request.mask is not None and (
            request.mask.media_type != "image/png"
            or request.images[0].media_type != "image/png"
            or not infos[-1].has_alpha
            or (infos[0].width, infos[0].height) != (infos[-1].width, infos[-1].height)
        ):
            _reject(ImageErrorCategory.INVALID_REQUEST)
        references = []
        for image in inputs:
            url = f"data:{image.media_type};base64," + base64.b64encode(image.data).decode("ascii")
            if len(url) > _MAX_DATA_URL_CHARACTERS:
                _reject(ImageErrorCategory.INVALID_REQUEST)
            references.append({"image_url": url})
        payload["images"] = references[: len(request.images)]
        if request.mask is not None:
            payload["mask"] = references[-1]

    async def _send(
        self,
        operation: str,
        body: bytes,
        request: ImageGenerateRequest,
    ) -> ImageResult:
        async with self._client.stream(
            "POST",
            _ENDPOINTS[operation],
            content=body,
            headers={
                "Authorization": f"Bearer {self._options.api_key.get_secret_value()}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Accept-Encoding": "identity",
            },
            follow_redirects=False,
            timeout=httpx.Timeout(connect=5, pool=5, write=30, read=self._options.timeout_seconds),
        ) as response:
            request_id = _request_id(response.headers)
            if not 200 <= response.status_code < 300:
                await self._http_failure(response, request_id)
            try:
                raw = await self._read_body(response)
                return await self._work.run(self._parse_result, raw, request, request_id)
            except AssetError:
                raise ImageProviderError(
                    category=ImageErrorCategory.INVALID_RESPONSE,
                    provider_request_id=request_id,
                ) from None
            except ImageProviderError as error:
                raise ImageProviderError(
                    category=error.category,
                    provider_request_id=request_id,
                ) from None

    async def _read_body(self, response: httpx.Response) -> bytes:
        headers = response.headers
        for encoding in headers.get_list("content-encoding"):
            if encoding.strip().lower() != "identity":
                _reject()
        content_type = headers.get("content-type")
        if (
            content_type is not None
            and content_type.split(";", 1)[0].strip().lower() != "application/json"
        ):
            _reject()
        values = headers.get_list("content-length")
        length: int | None = None
        if values:
            if (
                len(values) != 1
                or not values[0].isascii()
                or not values[0].isdecimal()
                or len(values[0]) > 20
            ):
                _reject()
            length = int(values[0])
            if length > self._options.max_response_bytes:
                _reject(ImageErrorCategory.RESPONSE_TOO_LARGE)
        accumulator = bytearray()
        # Identity encoding is required above, so byte iteration cannot decompress an
        # unbounded payload and also supports caller transports that already buffered it.
        async for chunk in response.aiter_bytes():
            remaining = self._options.max_response_bytes + 1 - len(accumulator)
            accumulator.extend(chunk[:remaining])
            if len(accumulator) > self._options.max_response_bytes:
                _reject(ImageErrorCategory.RESPONSE_TOO_LARGE)
        if length is not None and len(accumulator) != length:
            _reject()
        return bytes(accumulator)

    async def _http_failure(self, response: httpx.Response, request_id: str | None) -> NoReturn:
        status = response.status_code
        if not 100 <= status <= 599:
            raise ImageProviderError(
                category=ImageErrorCategory.INVALID_RESPONSE,
                provider_request_id=request_id,
            )
        code: object = None
        error_type: object = None
        if status in {400, 403, 422, 429}:
            try:
                value = _decode_json(await self._read_body(response)).get("error")
                if isinstance(value, dict):
                    code, error_type = value.get("code"), value.get("type")
            except ImageProviderError:
                pass
        category, retryable = ImageErrorCategory.HTTP_ERROR, 500 <= status <= 599
        if code == "moderation_blocked" or code == "content_policy_violation":
            category, retryable = ImageErrorCategory.REFUSED, False
        elif status in {401, 403}:
            category, retryable = ImageErrorCategory.AUTHENTICATION, False
        elif code == "insufficient_quota" or error_type == "insufficient_quota":
            category, retryable = ImageErrorCategory.QUOTA, False
        elif error_type == "image_generation_user_error":
            category, retryable = ImageErrorCategory.INVALID_REQUEST, False
        elif status == 429:
            category, retryable = ImageErrorCategory.RATE_LIMIT, True
        elif status in {400, 422}:
            category, retryable = ImageErrorCategory.INVALID_REQUEST, False
        raise ImageProviderError(
            category=category,
            retryable=retryable,
            http_status=status,
            provider_request_id=request_id,
        )

    def _parse_result(
        self,
        body: bytes,
        request: ImageGenerateRequest,
        request_id: str | None,
    ) -> ImageResult:
        decoded = _decode_json(body)
        outputs = decoded.get("data")
        if not isinstance(outputs, list) or len(outputs) != 1 or not isinstance(outputs[0], dict):
            _reject()
        encoded = outputs[0].get("b64_json")
        if (
            not isinstance(encoded, str)
            or not encoded
            or not encoded.isascii()
            or len(encoded) > 4 * ((self._options.max_output_bytes + 2) // 3)
        ):
            _reject()
        try:
            data = base64.b64decode(encoded, validate=True)
            if base64.b64encode(data).decode("ascii") != encoded:
                _reject()
            image = RasterImage(
                data=data,
                media_type=cast(ImageMediaType, f"image/{request.output_format}"),
            )
            info = inspect_raster_image(
                image,
                max_bytes=self._options.max_output_bytes,
                max_pixels=self._options.max_pixels,
            )
            width, height = (int(part) for part in request.size.split("x"))
            if (info.width, info.height) != (width, height):
                _reject()
            if request.background == "transparent" and not info.has_alpha:
                _reject()
            if decoded.get("output_format", request.output_format) != request.output_format:
                _reject()
            return ImageResult(
                image=image,
                width=info.width,
                height=info.height,
                model=self._options.model,
                provider_request_id=request_id,
                usage=_usage(decoded.get("usage")),
            )
        except (ValueError, binascii.Error):
            pass
        _reject()
