"""Operator-only checkpoint contracts. Never include connection secrets or business rows."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictInt, field_validator

MAX_BYTES = 4 * 1024**3
MAX_FILES = 100000
MAX_MANIFEST_BYTES = 32 * 1024**2
GUARD_TABLE = "operational_recovery_state"


class CheckpointError(Exception):
    def __init__(self, code: str = "CHECKPOINT_INVALID") -> None:
        self.code = code
        super().__init__(code)


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class FileEntry(Closed):
    path: str = Field(min_length=1, max_length=160)
    size: int = Field(strict=True, ge=0, le=MAX_BYTES)
    sha256: str = Field(pattern="^[0-9a-f]{64}$")


class CheckpointManifest(Closed):
    version: Literal[1] = 1
    checkpoint_id: UUID
    created_at: AwareDatetime
    schema_revision: str = Field(pattern="^[0-9]{8}_[0-9]{4}$")
    postgres_major: Literal[16] = 16
    files: tuple[FileEntry, ...] = Field(min_length=1, max_length=MAX_FILES)
    table_counts: dict[str, StrictInt]

    @field_validator("version", "postgres_major", mode="before")
    @classmethod
    def integer_version(cls, value: object) -> object:
        if type(value) is not int:
            raise ValueError("Checkpoint version must be an integer")
        return value


class RecoveryStatus(Closed):
    checkpoint_id: UUID
    state: Literal["restoring", "validated", "released"]
    created_at: datetime
    validated_at: datetime | None
    released_at: datetime | None
    review_note: str | None
    quarantined: dict[str, int]
