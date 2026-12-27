from ecommerce_agent.agent.models.usage import ModelUsage


class ModelProviderError(Exception):
    def __init__(
        self,
        *,
        retryable: bool,
        usage: ModelUsage | None = None,
        format_regenerable: bool = False,
        format_regeneration_shopping_only: bool = False,
        output_limit_reached: bool = False,
    ) -> None:
        self.usage = usage
        if type(retryable) is not bool:
            raise TypeError("retryable must be a bool")
        if type(format_regenerable) is not bool:
            raise TypeError("format_regenerable must be a bool")
        if type(format_regeneration_shopping_only) is not bool:
            raise TypeError("format_regeneration_shopping_only must be a bool")
        if type(output_limit_reached) is not bool:
            raise TypeError("output_limit_reached must be a bool")
        self.retryable = retryable
        self.format_regenerable = format_regenerable
        self.format_regeneration_shopping_only = format_regeneration_shopping_only
        self.output_limit_reached = output_limit_reached
        super().__init__("Model provider failed")


class ScriptedModelExhaustedError(ModelProviderError):
    def __init__(self) -> None:
        super().__init__(retryable=False)
        self.args = ("Model provider script exhausted",)
