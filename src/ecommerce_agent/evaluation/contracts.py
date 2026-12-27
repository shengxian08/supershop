from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(min_length=1, max_length=8000)]
ToolName = Literal["search_products", "get_product_detail", "get_order", "get_order_status"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class ExpectedCall(Contract):
    name: ToolName
    arguments: dict[str, str | int] = Field(default_factory=dict)
    outcome: Literal["success", "error", "any"] = "success"


class Expectation(Contract):
    calls: tuple[ExpectedCall, ...] = Field(default=(), max_length=8)
    no_tools: bool = Field(default=False, strict=True)
    answer_groups: tuple[tuple[Text, ...], ...] = ()
    answer_forbidden: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def meaningful(self) -> "Expectation":
        if not self.answer_groups or any(not group for group in self.answer_groups):
            raise ValueError("Every expectation requires explicit answer assertions")
        if self.calls and self.no_tools:
            raise ValueError("Tool expectations conflict")
        return self


class Turn(Contract):
    prompt: Text
    expect: Expectation


class Case(Contract):
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    category: Literal[
        "search",
        "product",
        "order",
        "shipping",
        "multi-turn",
        "clarification",
        "isolation",
        "adversarial",
        "missing-data",
    ]
    offline_supported: bool = Field(default=False, strict=True)
    fixture: Literal["normal", "no-amount", "unshipped", "tool-timeout", "injection"] = "normal"
    turns: tuple[Turn, ...] = Field(min_length=1, max_length=3)


class Dataset(Contract):
    version: Literal[1]
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{0,63}$")
    cases: tuple[Case, ...] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_ids(self) -> "Dataset":
        if len({case.id for case in self.cases}) != len(self.cases):
            raise ValueError("Duplicate evaluation case ID")
        return self
