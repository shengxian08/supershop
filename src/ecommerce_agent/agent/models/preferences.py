"""Bounded reply preferences; these never grant permission for a business operation."""
# ruff: noqa: RUF001

from typing import Literal

type ResponseMode = Literal["detailed", "concise"]
type ReasoningEffort = Literal["low", "medium", "high", "xhigh"]

RESPONSE_INSTRUCTIONS: dict[ResponseMode, str] = {
    "detailed": "请先核对业务事实，再分步骤说明结果和下一步。",
    "concise": "请简明回答，优先给出结果和下一步。",
}
