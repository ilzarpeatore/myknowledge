"""a chapter can be a stretch of time, not only a range of pages

A recorded class has no pages, so it could have no chapters, so it could have no
summary either: 77 video sources in the library and 0 chapters between them. The
range becomes one of two kinds — pages for a document, milliseconds for a video or an
audio — and a row carries exactly one of them.

``page_start``/``page_end`` stop being NOT NULL for that reason. Every row that
exists today is a document and keeps its pages, so nothing is rewritten.

Revision ID: 0044
Revises: 0043
Create Date: 2026-11-30 13:10:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("source_chapters", sa.Column("t_start_ms", sa.BigInteger(), nullable=True))
    op.add_column("source_chapters", sa.Column("t_end_ms", sa.BigInteger(), nullable=True))
    op.alter_column("source_chapters", "page_start", existing_type=sa.Integer(), nullable=True)
    op.alter_column("source_chapters", "page_end", existing_type=sa.Integer(), nullable=True)
    # One range or the other, never both and never neither: a chapter that covers
    # nothing would silently summarise the whole file.
    op.create_check_constraint(
        "ck_source_chapters_one_range",
        "source_chapters",
        "(page_start IS NOT NULL AND page_end IS NOT NULL"
        " AND t_start_ms IS NULL AND t_end_ms IS NULL)"
        " OR (t_start_ms IS NOT NULL AND t_end_ms IS NOT NULL"
        " AND page_start IS NULL AND page_end IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_source_chapters_one_range", "source_chapters", type_="check")
    op.execute("DELETE FROM source_chapters WHERE page_start IS NULL")
    op.alter_column("source_chapters", "page_end", existing_type=sa.Integer(), nullable=False)
    op.alter_column("source_chapters", "page_start", existing_type=sa.Integer(), nullable=False)
    op.drop_column("source_chapters", "t_end_ms")
    op.drop_column("source_chapters", "t_start_ms")
