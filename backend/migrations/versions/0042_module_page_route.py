"""module pages get their own AI route: `synthesize` burned its budget thinking

The page of a module failed twice in production with
``stop_reason=max_tokens; output missing or not valid``: 16,830 input tokens and
exactly 16,000 output, with no page. `synthesize` is Haiku with effort "high", and on
an input that size the thinking spent the whole output budget before writing a word.
A concept page survives it because its input is small; a module's is not.

So: its own route, a model that writes long syntheses well (the one `teach` and
`summarize` already use) and **medium** effort, which is what the task needs.

Revision ID: 0042
Revises: 0041
Create Date: 2026-11-29 17:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | None = "0041"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROUTE = {
    "task": "module_page",
    "model_name": "claude-sonnet-5-5",
    "effort": "medium",
    "max_tokens": 16000,
}


def upgrade() -> None:
    routes = sa.table(
        "ai_task_routes",
        sa.column("task", sa.String),
        sa.column("model_name", sa.String),
        sa.column("effort", sa.String),
        sa.column("max_tokens", sa.Integer),
    )
    op.bulk_insert(routes, [ROUTE])


def downgrade() -> None:
    op.execute("DELETE FROM ai_task_routes WHERE task = 'module_page'")
