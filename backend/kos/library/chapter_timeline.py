"""Chapters of a recorded class: chosen by AI among the fragments of its transcript.

The same shape as ``chapter_index``, and the same guarantee: the model never invents
a minute. It receives the transcript as numbered fragments («f12 · 4:10 · the first
words…»), each with the time it really starts at, and picks which ones open a chapter
(level 1) or a main point (level 2), giving each a title it writes itself — a
transcript has no headings to copy, so the title comes from what is being said.

The time always comes from the fragment it picked, so a chapter can only start where
the recording really says that, and `with_time_ranges` closes each one where the next
begins. A talk with no clear structure returns nothing rather than a guess.
"""

import uuid
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.ai import service as ai
from kos.library.chapters import Detected, is_content_title
from kos.library.locate import clock
from kos.models import SourceSegment

TASK = "extract"
MIN_MS = 8 * 60_000  # under eight minutes a class is one lesson, not a set of chapters
MIN_FRAGMENTS = 6
MAX_FRAGMENTS = 1200
LEAD_CHARS = 220  # enough of each fragment to tell what it is about


class PickOut(BaseModel):
    fragment: str = Field(description="id of the fragment, e.g. f12")
    level: Literal[1, 2]
    title: str


class ChaptersOut(BaseModel):
    chapters: list[PickOut]


def candidates(segs: list[SourceSegment]) -> list[tuple[str, int, str]]:
    """(ref, t_start_ms, opening words) of every fragment that has a time."""
    out: list[tuple[str, int, str]] = []
    for s in segs:
        if s.loc_t_start_ms is None:
            continue
        lead = " ".join((s.text or "").split())[:LEAD_CHARS]
        if not lead:
            continue
        out.append((f"f{len(out) + 1}", s.loc_t_start_ms, lead))
        if len(out) >= MAX_FRAGMENTS:
            break
    return out


def picks_to_items(
    result: ChaptersOut, cands: list[tuple[str, int, str]], duration_ms: int
) -> list[Detected]:
    """Validated: known fragment ids, time never going back, a point only after a
    chapter, and at least two chapters (otherwise the whole class is one lesson)."""
    by_ref = {r: t for r, t, _ in cands}
    order = {r: i for i, (r, _, _) in enumerate(cands)}
    items: list[Detected] = []
    last = -1
    for pick in result.chapters:
        ref = pick.fragment.strip()
        if ref not in by_ref or order[ref] <= last:
            continue
        last = order[ref]
        title = " ".join((pick.title or "").split())[:500]
        if len(title) < 3:
            continue
        level = pick.level if items else 1
        items.append(
            Detected(
                level=level,
                title=title,
                t_start_ms=by_ref[ref],
                is_content=is_content_title(title),
            )
        )
    if sum(1 for i in items if i.level == 1) < 2:
        return []
    # The first chapter opens the recording: a class never starts at minute four.
    if items and items[0].t_start_ms and items[0].t_start_ms > 0:
        items[0].t_start_ms = 0
    return items


async def detect(
    db: AsyncSession, version_id: uuid.UUID, job_id: uuid.UUID | None
) -> tuple[list[Detected], str | None]:
    """(chapters, reason when there are none). The caller closes the ranges."""
    from kos.library.chapter_index import ai_available

    segs = list(
        (
            await db.scalars(
                select(SourceSegment)
                .where(SourceSegment.source_version_id == version_id)
                .order_by(SourceSegment.ordinal)
            )
        ).all()
    )
    cands = candidates(segs)
    if len(cands) < MIN_FRAGMENTS:
        return [], "la transcripción es demasiado corta"
    duration_ms = max((s.loc_t_end_ms or 0) for s in segs)
    if duration_ms < MIN_MS:
        return [], f"grabación corta (menos de {clock(MIN_MS)})"
    if not await ai_available(db):
        return [], "no hay clave de IA para leer la transcripción"
    docs = [
        ai.Document(
            ref="transcript",
            label="transcripción por fragmentos (id · minuto · texto)",
            text="\n".join(f"{r} · {clock(t)} · {lead}" for r, t, lead in cands),
        )
    ]
    try:
        result: ChaptersOut = await ai.run_structured(
            db,
            task=TASK,
            job_id=job_id,
            prompt_key="detect_video_chapters",
            schema=ChaptersOut,
            instructions="Elige los fragmentos donde empieza cada parte de la clase.",
            documents=docs,
            variables={"duration": clock(duration_ms)},
        )
    except ai.AIError as exc:
        return [], f"la IA no pudo leer la transcripción: {exc}"[:300]
    items = picks_to_items(result, cands, duration_ms)
    return items, None if items else "la IA no encontró partes claras"
