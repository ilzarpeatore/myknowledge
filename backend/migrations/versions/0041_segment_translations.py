"""segment translations: read a source in Spanish beside its own language

Revision ID: 0041
Revises: 0040
Create Date: 2026-11-29 16:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041"
down_revision: str | None = "0040"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Translating is mechanical: the cheap model, and room for an answer as long as the
# text it was given.
ROUTE = {
    "task": "translate",
    "model_name": "claude-haiku-5-5",
    "effort": "low",
    "max_tokens": 16000,
}


def upgrade() -> None:
    op.create_table(
        "segment_translations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "segment_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("source_segments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("language", sa.String(10), nullable=False),
        sa.Column("lines", postgresql.JSONB(), nullable=False, server_default="[]"),
        sa.Column("origin", sa.String(10), nullable=False, server_default="ai"),
        sa.Column(
            "ai_run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("ai_runs.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint("segment_id", "language", name="uq_segment_translations_segment_lang"),
    )
    op.create_index("ix_segment_translations_segment_id", "segment_translations", ["segment_id"])
    routes = sa.table(
        "ai_task_routes",
        sa.column("task", sa.String),
        sa.column("model_name", sa.String),
        sa.column("effort", sa.String),
        sa.column("max_tokens", sa.Integer),
    )
    op.bulk_insert(routes, [ROUTE])


def downgrade() -> None:
    op.execute("DELETE FROM ai_task_routes WHERE task = 'translate'")
    op.drop_table("segment_translations")
