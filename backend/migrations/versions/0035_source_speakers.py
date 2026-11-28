"""who speaks in a recording with several voices

Revision ID: 0035
Revises: 0034
Create Date: 2026-11-28 16:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "source_speakers",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("source_version_id", sa.UUID(), nullable=False),
        sa.Column("label", sa.String(length=40), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("role", sa.Text(), nullable=True),
        sa.Column("person_id", sa.UUID(), nullable=True),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("lines", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(length=10), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["person_id"],
            ["persons.id"],
            name=op.f("fk_source_speakers_person_id_persons"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["source_version_id"],
            ["source_versions.id"],
            name=op.f("fk_source_speakers_source_version_id_source_versions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_source_speakers")),
        sa.UniqueConstraint(
            "source_version_id", "label", name=op.f("uq_source_speakers_source_version_id")
        ),
    )
    op.create_index(
        op.f("ix_source_speakers_source_version_id"), "source_speakers", ["source_version_id"]
    )
    # Telling speakers apart is reading a transcript, not analysing it: the cheap
    # model does it well and nothing it says is accepted without the user naming them.
    op.execute(
        """
        INSERT INTO ai_task_routes (task, model_name, effort, max_tokens)
        SELECT 'speakers', model_name, 'low', 8000 FROM ai_task_routes WHERE task = 'classify'
        ON CONFLICT (task) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM ai_task_routes WHERE task = 'speakers'")
    op.drop_index(op.f("ix_source_speakers_source_version_id"), table_name="source_speakers")
    op.drop_table("source_speakers")
