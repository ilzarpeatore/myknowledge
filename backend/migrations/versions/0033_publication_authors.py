"""publication authors

Revision ID: 0033
Revises: 0032
Create Date: 2026-11-28 15:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "publication_authors",
        sa.Column("publication_id", sa.UUID(), nullable=False),
        sa.Column("person_id", sa.UUID(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["person_id"],
            ["persons.id"],
            name=op.f("fk_publication_authors_person_id_persons"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["publication_id"],
            ["publications.id"],
            name=op.f("fk_publication_authors_publication_id_publications"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("publication_id", "person_id", name=op.f("pk_publication_authors")),
    )
    op.create_index(op.f("ix_publication_authors_person_id"), "publication_authors", ["person_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_publication_authors_person_id"), table_name="publication_authors")
    op.drop_table("publication_authors")
