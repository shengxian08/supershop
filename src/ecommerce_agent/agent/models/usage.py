from pydantic import BaseModel, ConfigDict, Field, model_validator


class ModelUsage(BaseModel):
    """Validated provider counters; cache tokens are a subset of input tokens."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    input_tokens: int = Field(ge=0, le=1_000_000_000, strict=True)
    output_tokens: int = Field(ge=0, le=1_000_000_000, strict=True)
    cached_input_tokens: int | None = Field(default=None, ge=0, le=1_000_000_000, strict=True)

    @model_validator(mode="after")
    def validate_cache(self) -> "ModelUsage":
        if self.cached_input_tokens is not None and self.cached_input_tokens > self.input_tokens:
            raise ValueError("Invalid usage counters")
        return self


class RunUsage(BaseModel):
    """Partial sums are lower bounds. Unknown attempts retain incomplete metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    input_tokens: int | None = Field(default=None, ge=0, le=1_000_000_000_000, strict=True)
    output_tokens: int | None = Field(default=None, ge=0, le=1_000_000_000_000, strict=True)
    cached_input_tokens: int | None = Field(default=None, ge=0, le=1_000_000_000_000, strict=True)
    model_calls: int = Field(default=0, ge=0, le=1000, strict=True)
    reported_calls: int = Field(default=0, ge=0, le=1000, strict=True)
    complete: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def validate_aggregate(self) -> "RunUsage":
        if self.reported_calls > self.model_calls:
            raise ValueError("Invalid usage metadata")
        has_counts = self.input_tokens is not None and self.output_tokens is not None
        if bool(self.reported_calls) != has_counts:
            raise ValueError("Invalid usage metadata")
        if not self.reported_calls and any(
            v is not None for v in (self.input_tokens, self.output_tokens, self.cached_input_tokens)
        ):
            raise ValueError("Invalid usage metadata")
        if self.cached_input_tokens is not None and (
            self.input_tokens is None or self.cached_input_tokens > self.input_tokens
        ):
            raise ValueError("Invalid usage metadata")
        if self.complete and (
            not self.model_calls or self.reported_calls != self.model_calls or not has_counts
        ):
            raise ValueError("Invalid usage metadata")
        return self

    def attempt(self) -> "RunUsage":
        return self.model_copy(update={"model_calls": self.model_calls + 1, "complete": False})

    def report(self, usage: ModelUsage | None) -> "RunUsage":
        if usage is None:
            return self
        calls = self.reported_calls + 1
        cache = None
        if usage.cached_input_tokens is not None and (
            not self.reported_calls or self.cached_input_tokens is not None
        ):
            cache = (self.cached_input_tokens or 0) + usage.cached_input_tokens
        return RunUsage(
            input_tokens=(self.input_tokens or 0) + usage.input_tokens,
            output_tokens=(self.output_tokens or 0) + usage.output_tokens,
            cached_input_tokens=cache,
            model_calls=self.model_calls,
            reported_calls=calls,
            complete=calls == self.model_calls,
        )
