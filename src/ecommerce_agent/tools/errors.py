from pydantic import ValidationError


class DuplicateToolRegistrationError(Exception):
    def __init__(self, tool_name: str) -> None:
        self.tool_name = tool_name
        super().__init__(f"Duplicate tool registration: {tool_name}")


class ToolArgumentValidationError(Exception):
    """A concrete Tool's argument-model validation failed."""

    def __init__(self, validation_error: ValidationError) -> None:
        self.validation_error = validation_error
        super().__init__("Tool arguments failed validation")


class ToolRejectedError(Exception):
    """A sanitized, expected refusal translated by a concrete Tool adapter."""

    def __init__(
        self,
        *,
        code: str,
        message: str,
        retryable: bool = False,
    ) -> None:
        self.code = code
        self.message = message
        self.retryable = retryable
        super().__init__(message)
