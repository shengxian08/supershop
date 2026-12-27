"""Operator recovery quarantine; normal databases begin with no gate row."""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "20260913_0028"
down_revision: str | None = "20260913_0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        sa.text("""
CREATE TABLE operational_recovery_state (
        id INTEGER NOT NULL,
        checkpoint_id UUID NOT NULL,
        state VARCHAR(16) NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE NOT NULL,
        validated_at TIMESTAMP WITH TIME ZONE,
        released_at TIMESTAMP WITH TIME ZONE,
        review_note VARCHAR(2000),
        manifest JSONB NOT NULL,
        quarantined JSONB NOT NULL,
        CONSTRAINT pk_operational_recovery_state PRIMARY KEY (id),
        CONSTRAINT ck_operational_recovery_state_recovery_singleton CHECK (id = 1),
        CONSTRAINT ck_operational_recovery_state_recovery_state CHECK (state IN
('restoring','validated','released')),
        CONSTRAINT ck_operational_recovery_state_recovery_content CHECK
(jsonb_typeof(manifest) = 'object' AND octet_length(manifest::text) <= 67108864 AND
jsonb_typeof(quarantined) = 'object'),
        CONSTRAINT ck_operational_recovery_state_recovery_lifecycle CHECK ((state =
'restoring' AND validated_at IS NULL AND released_at IS NULL AND review_note IS NULL)
OR (state = 'validated' AND validated_at IS NOT NULL AND released_at IS NULL AND
review_note IS NULL) OR (state = 'released' AND validated_at IS NOT NULL AND
released_at IS NOT NULL AND review_note IS NOT NULL AND char_length(review_note)
BETWEEN 1 AND 2000))
)

    """)
    )


def downgrade() -> None:
    op.execute(
        sa.text("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM operational_recovery_state WHERE state <> 'released') THEN
                RAISE EXCEPTION 'RECOVERY_REVIEW_REQUIRED';
            END IF;
        END $$;
    """)
    )
    op.drop_table("operational_recovery_state")
