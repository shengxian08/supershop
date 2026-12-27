"""Bounded, caller-owned HTTPX adapter for the OpenAI Responses API."""

import asyncio
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, NoReturn

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from ecommerce_agent.agent.models.contracts import ModelRequest, ModelResponse
from ecommerce_agent.agent.models.errors import ModelProviderError
from ecommerce_agent.agent.models.usage import ModelUsage
from ecommerce_agent.infrastructure.models.openai_responses_protocol import (
    OpenAIResponsesProtocolError,
    build_openai_responses_request,
    decode_openai_responses_body,
    parse_openai_responses_response,
    parse_openai_usage,
)

logger = logging.getLogger(__name__)

_ENDPOINT: Literal["https://api.openai.com/v1/responses"] = (
    "https://api.openai.com/v1/responses"
)
_DEEPSEEK_ENDPOINT = "https://api.deepseek.com/responses"
DASHSCOPE_BEIJING_ENDPOINT: Literal[
    "https://dashscope.aliyuncs.com/compatible-mode/v1/responses"
] = "https://dashscope.aliyuncs.com/compatible-mode/v1/responses"
DASHSCOPE_SINGAPORE_ENDPOINT: Literal[
    "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/responses"
] = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/responses"
_DASHSCOPE_ENDPOINTS = {DASHSCOPE_BEIJING_ENDPOINT, DASHSCOPE_SINGAPORE_ENDPOINT}
_DEEPSEEK_REASONING_EFFORTS = {
    "low": "none", "medium": "low", "high": "high", "xhigh": "max",
}
_MAX_CONTENT_LENGTH_DIGITS = 20
_CONNECT_POOL_WRITE_TIMEOUT_SECONDS = 5.0


class OpenAIResponsesOptions(BaseModel):
    """The bounded settings owned by the caller until Task 4 composes them."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    api_key: SecretStr
    endpoint: Literal[
        "https://api.openai.com/v1/responses", "https://api.deepseek.com/responses",
        "https://dashscope.aliyuncs.com/compatible-mode/v1/responses",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/responses",
    ] = _ENDPOINT
    model: str = Field(min_length=1, max_length=256, strict=True)
    max_output_tokens: int = Field(gt=0, strict=True)
    max_response_bytes: int = Field(gt=0, strict=True)
    max_input_bytes: int = Field(default=262_144, gt=0, le=1_000_000, strict=True)
    compact_shopping_payload: bool = Field(default=False, strict=True)

    @field_validator("model", mode="before")
    @classmethod
    def _trim_and_require_model(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("model must be nonblank")
        return trimmed

    @field_validator("api_key")
    @classmethod
    def _require_nonblank_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("api_key must not be blank")
        return value


class OpenAIResponsesProviderErrorCategory(StrEnum):
    TRANSPORT_ERROR = "transport_error"
    HTTP_ERROR = "http_error"
    RATE_LIMIT = "rate_limit"
    INSUFFICIENT_QUOTA = "insufficient_quota"
    INVALID_CONTENT_LENGTH = "invalid_content_length"
    BODY_TOO_LARGE = "body_too_large"
    UNSUPPORTED_CONTENT_ENCODING = "unsupported_content_encoding"
    INVALID_REQUEST = "invalid_request"
    INVALID_RESPONSE = "invalid_response"
    INVALID_JSON = "invalid_json"


class OpenAIResponsesModelProviderError(ModelProviderError):
    """Payload-free, bounded metadata for one provider invocation failure."""

    provider = "openai_responses"

    def __init__(
        self,
        *,
        category: OpenAIResponsesProviderErrorCategory,
        retryable: bool,
        http_status: int | None = None,
        provider_request_id: str | None = None,
        usage: ModelUsage | None = None,
        format_regenerable: bool = False,
        format_regeneration_shopping_only: bool = False,
        output_limit_reached: bool = False,
    ) -> None:
        if http_status is not None and (
            isinstance(http_status, bool) or not isinstance(http_status, int)
        ):
            raise TypeError("http_status must be an integer or None")
        if provider_request_id is not None and not _is_valid_request_id(provider_request_id):
            raise TypeError("provider_request_id must be a valid provider request ID")
        super().__init__(
            retryable=retryable, usage=usage, format_regenerable=format_regenerable,
            format_regeneration_shopping_only=format_regeneration_shopping_only,
            output_limit_reached=output_limit_reached,
        )
        self.category = category
        self.http_status = http_status
        self.provider_request_id = provider_request_id

    def __repr__(self) -> str:
        return (
            "OpenAIResponsesModelProviderError("
            f"category={self.category.value!r},retryable={self.retryable!r},"
            f"http_status={self.http_status!r},"
            f"provider_request_id={self.provider_request_id!r})"
        )


def _is_valid_request_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and len(value) <= 512
        and all(0x20 <= ord(character) <= 0x7E for character in value)
    )


def _validated_provider_request_id(headers: httpx.Headers) -> str | None:
    values = headers.get_list("x-request-id")
    if len(values) != 1 or not _is_valid_request_id(values[0]):
        return None
    return values[0]


def _content_length(headers: httpx.Headers) -> int | None:
    values = headers.get_list("content-length")
    if not values:
        return None
    if len(set(values)) != 1:
        _raise_category(OpenAIResponsesProviderErrorCategory.INVALID_CONTENT_LENGTH)
    value = values[0]
    if (
        not value
        or len(value) > _MAX_CONTENT_LENGTH_DIGITS
        or not value.isascii()
        or not value.isdecimal()
    ):
        _raise_category(OpenAIResponsesProviderErrorCategory.INVALID_CONTENT_LENGTH)
    return int(value)


def _requires_identity_encoding(headers: httpx.Headers) -> None:
    for value in headers.get_list("content-encoding"):
        if value.strip().lower() != "identity":
            _raise_category(OpenAIResponsesProviderErrorCategory.UNSUPPORTED_CONTENT_ENCODING)


def _raise_category(category: OpenAIResponsesProviderErrorCategory) -> NoReturn:
    raise OpenAIResponsesModelProviderError(category=category, retryable=False)


@dataclass(frozen=True)
class _ProviderFailure:
    category: OpenAIResponsesProviderErrorCategory
    retryable: bool
    usage: ModelUsage | None = None
    http_status: int | None = None
    provider_request_id: str | None = None
    format_regenerable: bool = False
    format_regeneration_shopping_only: bool = False
    output_limit_reached: bool = False

    @classmethod
    def from_provider_error(cls, error: OpenAIResponsesModelProviderError) -> "_ProviderFailure":
        return cls(
            usage=error.usage,
            category=error.category,
            retryable=error.retryable,
            http_status=error.http_status,
            provider_request_id=error.provider_request_id,
            format_regenerable=error.format_regenerable,
            format_regeneration_shopping_only=error.format_regeneration_shopping_only,
            output_limit_reached=error.output_limit_reached,
        )

    def to_error(self) -> OpenAIResponsesModelProviderError:
        return OpenAIResponsesModelProviderError(
            usage=self.usage,
            category=self.category,
            retryable=self.retryable,
            http_status=self.http_status,
            provider_request_id=self.provider_request_id,
            format_regenerable=self.format_regenerable,
            format_regeneration_shopping_only=self.format_regeneration_shopping_only,
            output_limit_reached=self.output_limit_reached,
        )


class OpenAIResponsesModelProvider:
    """A stateless provider that borrows (and never closes) an AsyncClient."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient,
        options: OpenAIResponsesOptions,
    ) -> None:
        self._client = client
        self._options = options

    async def generate(self, request: ModelRequest) -> ModelResponse:
        failure: _ProviderFailure | None = None
        try:
            return await self._generate(request)
        except asyncio.CancelledError:
            raise
        except OpenAIResponsesProtocolError as error:
            failure = _ProviderFailure(
                category=OpenAIResponsesProviderErrorCategory(error.category.value),
                retryable=False,
                format_regenerable=error.format_regenerable,
                format_regeneration_shopping_only=error.format_regeneration_shopping_only,
                output_limit_reached=error.output_limit_reached,
            )
        except OpenAIResponsesModelProviderError as error:
            failure = _ProviderFailure.from_provider_error(error)
        except httpx.TransportError:
            failure = _ProviderFailure(
                category=OpenAIResponsesProviderErrorCategory.TRANSPORT_ERROR,
                retryable=True,
            )
        if failure is not None:
            self._raise_logged(failure.to_error())
        raise AssertionError("expected provider invocation to return or fail")

    async def _generate(self, request: ModelRequest) -> ModelResponse:
        payload = build_openai_responses_request(
            request,
            model=self._options.model,
            max_output_tokens=self._options.max_output_tokens,
            compact_shopping_payload=(
                self._options.compact_shopping_payload
                and self._options.endpoint in _DASHSCOPE_ENDPOINTS
            ),
        )
        if self._options.endpoint == _DEEPSEEK_ENDPOINT and request.reasoning_effort is not None:
            payload["reasoning"] = {
                "effort": _DEEPSEEK_REASONING_EFFORTS[request.reasoning_effort],
            }
        if self._options.endpoint in _DASHSCOPE_ENDPOINTS:
            payload.pop("include", None)
            payload["reasoning"] = {"effort": "none"}
            if request.output_format == "json_schema":
                text_options = payload["text"]
                assert isinstance(text_options, dict)
                current_format = text_options["format"]
                assert isinstance(current_format, dict)
                payload["text"] = {"format": {
                    "type": "json_schema",
                    "json_schema": {
                        key: value for key, value in current_format.items() if key != "type"
                    },
                }}
        if (
            len(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            > self._options.max_input_bytes
        ):
            _raise_category(OpenAIResponsesProviderErrorCategory.INVALID_REQUEST)
        headers = {
            "Authorization": f"Bearer {self._options.api_key.get_secret_value()}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Accept-Encoding": "identity",
        }
        timeout = httpx.Timeout(
            connect=_CONNECT_POOL_WRITE_TIMEOUT_SECONDS,
            pool=_CONNECT_POOL_WRITE_TIMEOUT_SECONDS,
            write=_CONNECT_POOL_WRITE_TIMEOUT_SECONDS,
            read=None,
        )
        async with self._client.stream(
            "POST",
            self._options.endpoint,
            headers=headers,
            json=payload,
            follow_redirects=False,
            timeout=timeout,
        ) as response:
            request_id = _validated_provider_request_id(response.headers)
            if response.status_code == 429:
                await self._raise_429(response, request_id)
            if not 200 <= response.status_code < 300:
                self._raise_status(response.status_code, request_id)
            body = await self._read_bounded_body(response)
            decoded = decode_openai_responses_body(body)
            try:
                return parse_openai_responses_response(
                    decoded,
                    # Compatibility endpoints can ignore parallel_tool_calls=False.
                    # Replay only the call this runtime executes.
                    serialize_parallel_tool_calls=self._options.endpoint != _ENDPOINT,
                )
            except OpenAIResponsesProtocolError as error:
                raise OpenAIResponsesModelProviderError(
                    category=OpenAIResponsesProviderErrorCategory.INVALID_RESPONSE,
                    retryable=False,
                    usage=parse_openai_usage(decoded.get("usage")),
                    format_regenerable=error.format_regenerable,
                    format_regeneration_shopping_only=error.format_regeneration_shopping_only,
                    output_limit_reached=error.output_limit_reached,
                ) from None

    async def _read_bounded_body(self, response: httpx.Response) -> bytes:
        _requires_identity_encoding(response.headers)
        advertised_length = _content_length(response.headers)
        if advertised_length is not None and advertised_length > self._options.max_response_bytes:
            _raise_category(OpenAIResponsesProviderErrorCategory.BODY_TOO_LARGE)

        accumulator = bytearray()
        sentinel = self._options.max_response_bytes + 1
        async for chunk in response.aiter_raw():
            remaining = sentinel - len(accumulator)
            if remaining <= 0:
                _raise_category(OpenAIResponsesProviderErrorCategory.BODY_TOO_LARGE)
            accumulator.extend(chunk[:remaining])
            if len(accumulator) == sentinel:
                _raise_category(OpenAIResponsesProviderErrorCategory.BODY_TOO_LARGE)
        return bytes(accumulator)

    async def _raise_429(self, response: httpx.Response, request_id: str | None) -> NoReturn:
        try:
            body = await self._read_bounded_body(response)
            decoded = decode_openai_responses_body(body)
        except OpenAIResponsesModelProviderError:
            pass
        except OpenAIResponsesProtocolError:
            pass
        else:
            error = decoded.get("error")
            if isinstance(error, Mapping) and (
                error.get("code") == "insufficient_quota"
                or error.get("type") == "insufficient_quota"
            ):
                raise OpenAIResponsesModelProviderError(
                    category=OpenAIResponsesProviderErrorCategory.INSUFFICIENT_QUOTA,
                    retryable=False,
                    http_status=429,
                    provider_request_id=request_id,
                )
        raise OpenAIResponsesModelProviderError(
            category=OpenAIResponsesProviderErrorCategory.RATE_LIMIT,
            retryable=True,
            http_status=429,
            provider_request_id=request_id,
        )

    def _raise_status(self, status: int, request_id: str | None) -> NoReturn:
        raise OpenAIResponsesModelProviderError(
            category=OpenAIResponsesProviderErrorCategory.HTTP_ERROR,
            retryable=status in {408, 409} or 500 <= status <= 599,
            http_status=status,
            provider_request_id=request_id,
        )

    @staticmethod
    def _raise_logged(error: OpenAIResponsesModelProviderError) -> NoReturn:
        logger.error(
            "model_provider_failed",
            extra={
                "provider": error.provider,
                "provider_error_category": error.category.value,
                "retryable": error.retryable,
                "provider_request_id": error.provider_request_id,
                "http_status": error.http_status,
            },
        )
        raise error from None
