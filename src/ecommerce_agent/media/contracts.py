"""Binary image contracts kept separate from conversational model output."""

from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

type ImageFormat = Literal["png", "jpeg", "webp"]
type ImageMediaType = Literal["image/png", "image/jpeg", "image/webp"]
type ImageSize = Literal["1024x1024", "1536x1024", "1024x1536"]
type TokenCount = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]


class RasterImage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    data: bytes = Field(repr=False, strict=True, min_length=1)
    media_type: ImageMediaType


class ImageGenerateRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    prompt: str = Field(repr=False, strict=True, min_length=1, max_length=32_000)
    size: ImageSize = "1024x1024"
    quality: Literal["low", "medium", "high"] = "medium"
    output_format: ImageFormat = "png"
    background: Literal["opaque", "transparent", "auto"] = "opaque"

    @field_validator("prompt")
    @classmethod
    def validate_prompt(cls, value: str) -> str:
        if not value.strip() or "\x00" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise ValueError("Invalid image prompt")
        return value

    @model_validator(mode="after")
    def validate_transparency(self) -> Self:
        if self.background == "transparent" and self.output_format == "jpeg":
            raise ValueError("Transparent output requires PNG or WebP")
        return self


class ImageEditRequest(ImageGenerateRequest):
    images: tuple[RasterImage, ...] = Field(min_length=1, max_length=16, repr=False)
    mask: RasterImage | None = Field(default=None, repr=False)


class ImageUsage(BaseModel):
    """Known counters only; absent usage remains unknown, never inferred as zero."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    input_tokens: TokenCount
    output_tokens: TokenCount
    total_tokens: TokenCount | None = None
    image_input_tokens: TokenCount | None = None
    text_input_tokens: TokenCount | None = None

    @model_validator(mode="after")
    def validate_counts(self) -> Self:
        if (
            self.total_tokens is not None
            and self.total_tokens != self.input_tokens + self.output_tokens
        ):
            raise ValueError("Invalid image usage counters")
        details = (self.image_input_tokens, self.text_input_tokens)
        if sum(value for value in details if value is not None) > self.input_tokens:
            raise ValueError("Invalid image usage counters")
        return self


class ImageResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    image: RasterImage
    width: int = Field(strict=True, gt=0)
    height: int = Field(strict=True, gt=0)
    model: str = Field(min_length=1, max_length=256)
    provider_request_id: str | None = None
    usage: ImageUsage | None = None


class ImageProvider(Protocol):
    async def generate(self, request: ImageGenerateRequest) -> ImageResult: ...

    async def edit(self, request: ImageEditRequest) -> ImageResult: ...
