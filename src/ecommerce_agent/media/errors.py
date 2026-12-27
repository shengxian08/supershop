"""Finite, payload-free failures safe for image job persistence and API mapping."""

from enum import StrEnum


class ImageErrorCategory(StrEnum):
    INVALID_REQUEST = "invalid_request"
    INVALID_RESPONSE = "invalid_response"
    RESPONSE_TOO_LARGE = "response_too_large"
    AUTHENTICATION = "authentication"
    QUOTA = "quota"
    RATE_LIMIT = "rate_limit"
    REFUSED = "refused"
    HTTP_ERROR = "http_error"
    TRANSPORT_ERROR = "transport_error"
    TIMEOUT = "timeout"


def valid_provider_request_id(value: object) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= 512
        and bool(value.strip())
        and all(0x20 <= ord(character) <= 0x7E for character in value)
    )


class ImageProviderError(Exception):
    """Retryability is advice to the job owner; the adapter never retries a call."""

    def __init__(
        self,
        *,
        category: ImageErrorCategory,
        retryable: bool = False,
        http_status: int | None = None,
        provider_request_id: str | None = None,
    ) -> None:
        if not isinstance(category, ImageErrorCategory) or type(retryable) is not bool:
            raise TypeError("Invalid image failure metadata")
        if http_status is not None and (
            type(http_status) is not int or not 100 <= http_status <= 599
        ):
            raise TypeError("Invalid image failure metadata")
        if provider_request_id is not None and not valid_provider_request_id(provider_request_id):
            raise TypeError("Invalid image failure metadata")
        self.category = category
        self.retryable = retryable
        self.http_status = http_status
        self.provider_request_id = provider_request_id
        super().__init__("Image provider failed")

    def __repr__(self) -> str:
        return (
            f"ImageProviderError(category={self.category.value!r},retryable={self.retryable!r},"
            f"http_status={self.http_status!r},provider_request_id={self.provider_request_id!r})"
        )
