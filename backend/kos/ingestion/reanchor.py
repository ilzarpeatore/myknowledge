"""Reprocessing a source that knowledge already cites, without losing a citation.

Extracting a version again (a better extractor, OCR, a fixed PDF) replaces its
fragments. Until now that was refused as soon as one fragment was cited, because the
citations would have been deleted with it. Here the new fragments are written next to
the old ones and every citation is moved to where its text is now:

* an **evidence** (a claim's quote), a **study card** and a **quiz question** carry
  their exact quote: it is looked for in the new text (same page first) and the
  citation moves there with its new offsets;
* a **relationship's evidence**, an **alias's origin** and the citations stored inside
  AI texts (definitions, chapter summaries, lesson readings) carry only the fragment:
  they follow the new fragment that holds the old one's text.

Whatever is not found in the new text is **never deleted**: its old fragment stays,
marked ``superseded_at`` and moved after the new ones, so the claim keeps its exact
quote and the reader shows it as «texto anterior». Old fragments nobody cites any more
are removed, as before.
"""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Text, cast, delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from kos.knowledge.extraction import locate_quote
from kos.models import (
    ChapterSummary,
    ConceptPageRevision,
    EntityAlias,
    EntityDefinition,
    Evidence,
    Flashcard,
    LessonReading,
    QuizQuestion,
    RelationshipEvidence,
    SourceSegment,
)

OFFSET_NEW = 1_000_000
OFFSET_KEPT = 2_000_000
# JSON columns of AI texts that may hold fragment ids.
JSON_COLUMNS = (
    (EntityDefinition, EntityDefinition.citations),
    (ConceptPageRevision, ConceptPageRevision.citations),
    (ChapterSummary, ChapterSummary.content),
    (LessonReading, LessonReading.content),
)
QUOTED = (
    (Evidence, Evidence.segment_id),
    (Flashcard, Flashcard.segment_id),
    (QuizQuestion, QuizQuestion.segment_id),
)
UNQUOTED = (
    (RelationshipEvidence, RelationshipEvidence.segment_id),
    (EntityAlias, EntityAlias.source_segment_id),
)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip().lower()


async def referenced(db: AsyncSession, seg_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """The fragments of this list that something points at (rows or AI texts)."""
    if not seg_ids:
        return set()
    found: set[uuid.UUID] = set()
    for _model, col in (*QUOTED, *UNQUOTED):
        found |= set((await db.scalars(select(col).where(col.in_(seg_ids)).distinct())).all())
    pattern = "|".join(str(i) for i in seg_ids)
    for _model, col in JSON_COLUMNS:
        rows = (await db.scalars(select(col).where(cast(col, Text).op("~")(pattern)))).all()
        text = " ".join(str(r) for r in rows)
        found |= {i for i in seg_ids if str(i) in text}
    return {i for i in found if i is not None}


def match_segment(old: SourceSegment, new: list[SourceSegment]) -> SourceSegment | None:
    """The new fragment that holds the old one's text: one that contains its first
    words (same page first), else the one with most words in common."""
    head = _norm(old.text)[:80]
    if not head:
        return None
    same_page = [s for s in new if s.loc_page_start == old.loc_page_start]
    for group in (same_page, new):
        for s in group:
            if head in _norm(s.text):
                return s
    words = set(_norm(old.text).split())
    best, score = None, 0.0
    for s in same_page or new:
        other = set(_norm(s.text).split())
        if not words or not other:
            continue
        j = len(words & other) / len(words | other)
        if j > score:
            best, score = s, j
    return best if score >= 0.6 else None


def find_quote(
    quote: str, near: SourceSegment | None, page: int | None, new: list[SourceSegment]
) -> tuple[SourceSegment, int, str] | None:
    """Where a quote is now: in the matched fragment, then on the same page, then
    anywhere in the document."""
    order: list[SourceSegment] = []
    if near is not None:
        order.append(near)
    order += [s for s in new if s.loc_page_start == page and s is not near]
    order += [s for s in new if s not in order]
    for s in order:
        if found := locate_quote(s.text, quote):
            return s, found[0], found[1]
    return None


def _replace_ids(value: Any, mapping: dict[str, str]) -> tuple[Any, bool]:
    """A JSON value with every old fragment id replaced by its new one."""
    if isinstance(value, str):
        return (mapping[value], True) if value in mapping else (value, False)
    if isinstance(value, list):
        changed = False
        out = []
        for v in value:
            nv, c = _replace_ids(v, mapping)
            out.append(nv)
            changed |= c
        return out, changed
    if isinstance(value, dict):
        changed = False
        out_d = {}
        for k, v in value.items():
            nv, c = _replace_ids(v, mapping)
            out_d[k] = nv
            changed |= c
        return out_d, changed
    return value, False


async def replace_segments(
    db: AsyncSession, version_id: uuid.UUID, new_rows: list[dict[str, Any]]
) -> dict[str, int]:
    """Replace the fragments of a version with ``new_rows`` (SourceSegment fields,
    ``ordinal`` from 0), moving every citation to the new text. Runs inside the
    caller's transaction; returns what happened."""
    old = list(
        (
            await db.scalars(
                select(SourceSegment)
                .where(SourceSegment.source_version_id == version_id)
                .order_by(SourceSegment.ordinal)
            )
        ).all()
    )
    cited = await referenced(db, [s.id for s in old])
    if not cited:
        await db.execute(delete(SourceSegment).where(SourceSegment.source_version_id == version_id))
        db.add_all(SourceSegment(source_version_id=version_id, **r) for r in new_rows)
        await db.flush()
        return {"reanchored": 0, "kept_old": 0, "citations_not_found": 0}

    new = [
        SourceSegment(source_version_id=version_id, **{**r, "ordinal": OFFSET_NEW + r["ordinal"]})
        for r in new_rows
    ]
    db.add_all(new)
    await db.flush()
    by_id = {s.id: s for s in old if s.id in cited}
    seg_map: dict[uuid.UUID, SourceSegment] = {}
    for sid, seg in by_id.items():
        if (m := match_segment(seg, new)) is not None:
            seg_map[sid] = m

    moved = lost = 0
    for model, col in QUOTED:
        rows = (await db.scalars(select(model).where(col.in_(list(by_id))))).all()
        for row in rows:
            old_seg = by_id[row.segment_id]
            quote = getattr(row, "quote", None)
            if quote:
                hit = find_quote(quote, seg_map.get(old_seg.id), old_seg.loc_page_start, new)
                if hit is None:
                    lost += 1
                    continue
                seg, start, exact = hit
                row.segment_id = seg.id
                if isinstance(row, Evidence):
                    row.quote, row.quote_char_start = exact, start
                    row.quote_char_end = start + len(exact)
                else:
                    row.quote = exact
                moved += 1
            elif (m := seg_map.get(old_seg.id)) is not None:
                row.segment_id = m.id
                moved += 1
            else:
                lost += 1
    for model, col in UNQUOTED:
        for row in (await db.scalars(select(model).where(col.in_(list(by_id))))).all():
            current = getattr(row, col.key)
            if (m := seg_map.get(current)) is not None:
                setattr(row, col.key, m.id)
                moved += 1
            else:
                lost += 1

    mapping = {str(k): str(v.id) for k, v in seg_map.items()}
    if mapping:
        pattern = "|".join(mapping)
        for model, col in JSON_COLUMNS:
            for row in (
                await db.scalars(select(model).where(cast(col, Text).op("~")(pattern)))
            ).all():
                value, changed = _replace_ids(getattr(row, col.key), mapping)
                if changed:
                    setattr(row, col.key, value)
                    moved += 1
    await db.flush()

    still = await referenced(db, [s.id for s in old])
    gone = [s.id for s in old if s.id not in still]
    if gone:
        await db.execute(delete(SourceSegment).where(SourceSegment.id.in_(gone)))
    kept = [s for s in old if s.id in still]
    for i, s in enumerate(kept):
        await db.execute(
            update(SourceSegment).where(SourceSegment.id == s.id).values(ordinal=OFFSET_KEPT + i)
        )
    for s in new:
        await db.execute(
            update(SourceSegment)
            .where(SourceSegment.id == s.id)
            .values(ordinal=s.ordinal - OFFSET_NEW)
        )
    now = datetime.now(UTC)
    for i, s in enumerate(kept):
        await db.execute(
            update(SourceSegment)
            .where(SourceSegment.id == s.id)
            .values(ordinal=len(new) + i, superseded_at=now)
        )
    await db.flush()
    return {"reanchored": moved, "kept_old": len(kept), "citations_not_found": lost}
