from enum import StrEnum


class SessionStoreErrorCode(StrEnum):
    RESOURCE_LIMIT_REACHED = "RESOURCE_LIMIT_REACHED"
    SESSION_NOT_FOUND = "SESSION_NOT_FOUND"
    SESSION_BUSY = "SESSION_BUSY"
    REQUEST_IN_PROGRESS = "REQUEST_IN_PROGRESS"
    REQUEST_CONFLICT = "REQUEST_CONFLICT"
    SESSION_CLOSED = "SESSION_CLOSED"
    SESSION_LIMIT_REACHED = "SESSION_LIMIT_REACHED"
    ACTOR_NOT_PROVISIONED = "ACTOR_NOT_PROVISIONED"
    STORAGE_UNAVAILABLE = "STORAGE_UNAVAILABLE"


_MESSAGES: dict[SessionStoreErrorCode, str] = {
    SessionStoreErrorCode.RESOURCE_LIMIT_REACHED: (
        "The request resource limit has been reached; retry later."
    ),
    SessionStoreErrorCode.SESSION_NOT_FOUND: "The requested session was not found.",
    SessionStoreErrorCode.SESSION_BUSY: "The session already has an active request.",
    SessionStoreErrorCode.REQUEST_IN_PROGRESS: "The request is already in progress.",
    SessionStoreErrorCode.REQUEST_CONFLICT: "The request conflicts with an existing request.",
    SessionStoreErrorCode.SESSION_CLOSED: "The requested session is closed.",
    SessionStoreErrorCode.SESSION_LIMIT_REACHED: "The session has reached its request limit.",
    SessionStoreErrorCode.ACTOR_NOT_PROVISIONED: "The authenticated actor is not provisioned.",
    SessionStoreErrorCode.STORAGE_UNAVAILABLE: "Session storage is temporarily unavailable.",
}


class SessionStoreError(RuntimeError):
    """A fixed, safe storage failure suitable for mapping at the API boundary."""

    def __init__(self, code: SessionStoreErrorCode) -> None:
        self.code = code
        super().__init__(_MESSAGES[code])
        self.__suppress_context__ = True
