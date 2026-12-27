"""Compatibility exports for the bounded recommendation memory owned by run state."""

from ecommerce_agent.agent.runtime.state import (
    MAX_HISTORY_BYTES,
    MAX_HISTORY_SOURCES,
    bounded_recommendation_history,
    complete_recommendation,
    history_context,
    resolve_explanation_source,
)

__all__ = [
    "MAX_HISTORY_BYTES", "MAX_HISTORY_SOURCES",
    "bounded_recommendation_history", "complete_recommendation", "history_context",
    "resolve_explanation_source",
]
