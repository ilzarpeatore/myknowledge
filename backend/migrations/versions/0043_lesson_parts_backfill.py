"""the lessons of an imported course get the stretch of material they cover

``course_import`` created the lesson and hung its file from it in
``course_materials``, but never wrote the ``lesson_parts`` row. Three features ask
for the parts and only the parts — the comprehension reading, its cost estimate and
the grading of «Explícalo con tus palabras» — so every lesson of an imported course
reported «No hay texto en este material» while its transcript sat in the database,
read and with its knowledge already extracted. The importer now writes the part; this
fills in the courses imported before it did.

One part per (lesson, source) pair already recorded as a material, pointing at the
newest version of that source and covering the whole of it, in the order the
materials were created. Lessons that already have a part are left alone, so running
it twice changes nothing.

Revision ID: 0043
Revises: 0042
Create Date: 2026-11-30 12:00:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Nothing branches on a part's kind (the reader goes by the version's mime), but it is
# the record of what the lesson is made of. One part per (lesson, source) already
# recorded as a material, pointing at the newest version and covering the whole of it.
BACKFILL = """
INSERT INTO lesson_parts (id, lesson_id, position, source_version_id, kind)
SELECT gen_random_uuid(), m.lesson_id,
       (row_number() OVER (PARTITION BY m.lesson_id ORDER BY v.created_at, m.id))::int - 1,
       v.id,
       CASE
           WHEN v.mime LIKE 'video/%' THEN 'video'
           WHEN v.mime LIKE 'audio/%' THEN 'audio'
           WHEN v.mime IN ('text/vtt', 'application/x-subrip') THEN 'transcript'
           ELSE 'document'
       END
FROM course_materials m
JOIN LATERAL (
    SELECT sv.id, sv.mime, sv.created_at
    FROM source_versions sv
    WHERE sv.source_id = m.source_id
    ORDER BY sv.created_at DESC
    LIMIT 1
) v ON TRUE
WHERE m.lesson_id IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM lesson_parts p WHERE p.lesson_id = m.lesson_id)
"""


def upgrade() -> None:
    op.execute(BACKFILL)


def downgrade() -> None:
    # The parts cannot be told apart from the ones the importer writes from now on,
    # and losing them would only bring back "no text in this material": kept.
    pass
