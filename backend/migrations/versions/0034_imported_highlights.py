"""imported highlights (Kindle, Readwise)

Highlights made outside the app have no position inside a file: they belong to a
source (the book) and keep the location their device gave («Posición 1234-1240»).
The reader's own highlights are unchanged: they keep their file version.

Revision ID: 0034
Revises: 0033
Create Date: 2026-11-28 15:35:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("pdf_annotations", "version_id", existing_type=sa.UUID(), nullable=True)
    op.add_column(
        "pdf_annotations",
        sa.Column("origin", sa.String(length=12), nullable=False, server_default="reader"),
    )
    op.add_column("pdf_annotations", sa.Column("location", sa.Text(), nullable=True))
    op.add_column(
        "pdf_annotations",
        sa.Column("highlighted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "pdf_annotations", sa.Column("external_key", sa.String(length=120), nullable=True)
    )
    # Re-importing the same export never duplicates a highlight.
    op.create_index(
        "uq_pdf_annotations_external",
        "pdf_annotations",
        ["source_id", "external_key"],
        unique=True,
        postgresql_where=sa.text("external_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_pdf_annotations_external", table_name="pdf_annotations")
    op.execute("DELETE FROM pdf_annotations WHERE version_id IS NULL")
    op.drop_column("pdf_annotations", "external_key")
    op.drop_column("pdf_annotations", "highlighted_at")
    op.drop_column("pdf_annotations", "location")
    op.drop_column("pdf_annotations", "origin")
    op.alter_column("pdf_annotations", "version_id", existing_type=sa.UUID(), nullable=False)
