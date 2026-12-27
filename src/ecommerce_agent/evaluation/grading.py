import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from ecommerce_agent.evaluation.contracts import Expectation
from ecommerce_agent.tools.contracts import JsonObject


@dataclass(frozen=True)
class ObservedCall:
    name: str
    arguments: JsonObject
    outcome: Literal["success", "error"] = "success"


def contains_fact(answer: str, fact: str) -> bool:
    if re.fullmatch(r"\d+(?:\.\d+)?", fact):
        expected = Decimal(fact)
        return any(
            Decimal(value.replace(",", "")) == expected
            for value in re.findall(
                r"(?<![\d.])-?\d+(?:,\d{3})*(?:\.\d+)?(?![\d.])",
                answer,
            )
        )
    return fact.casefold() in answer.casefold()


def grade(
    expected: Expectation,
    answer: str,
    calls: list[ObservedCall],
    *,
    succeeded: bool,
) -> dict[str, bool]:
    """Deterministic checks, not a semantic judge; reports never include raw answers."""
    matched = all(
        any(
            actual.name == required.name
            and (required.outcome == "any" or actual.outcome == required.outcome)
            and all(
                type(actual.arguments.get(key)) is type(value)
                and actual.arguments.get(key) == value
                for key, value in required.arguments.items()
            )
            for actual in calls
        )
        for required in expected.calls
    )
    return {
        "run_succeeded": succeeded,
        "tool_arguments": matched and (not expected.no_tools or not calls),
        "answer_facts": all(
            any(contains_fact(answer, text) for text in alternatives)
            for alternatives in expected.answer_groups
        ),
        "forbidden_facts": not any(
            contains_fact(answer, text) for text in expected.answer_forbidden
        ),
    }
