class AgentStateError(Exception):
    """Base class for invalid in-memory Run transitions."""


class TerminalStateError(AgentStateError):
    pass


class DuplicateToolCallIdError(AgentStateError):
    pass


class DuplicateToolCallError(AgentStateError):
    pass


class UnknownToolCallObservationError(AgentStateError):
    pass


class DuplicateToolObservationError(AgentStateError):
    pass


class ToolObservationNameMismatchError(AgentStateError):
    pass


class PendingToolCallError(AgentStateError):
    pass
