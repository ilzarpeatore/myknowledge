"""The written page of a course module: what the module teaches as a whole.

The lists already say which concepts a module touches and how many claims support
each (``kos.study.knowledge_view``), but a list is not an explanation. This page is
connected prose built **from the claims of its lessons' materials** — not from the
transcripts again: the claims are already extracted, already cited and far shorter, so
a module costs cents instead of re-reading gigabytes, and every paragraph can name the
exact fragment it rests on.

The mechanics are the concept page's (``kos.knowledge.pages``) and the pure parts are
reused from it: Markdown with ``[n]`` marks, quotes verified in their fragment, the AI
proposes and the user accepts (as is or edited) or writes their own, and earlier
versions stay as history. What changes is the subject: a module, whose claims come
from several sources across several lessons.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.knowledge.pages import (
    CHARS_PER_TOKEN,
    MAX_PROPOSALS,
    OUTPUT_TOKENS,
    PROMPT_OVERHEAD_CHARS,
    PageError,
    renumber,
)
from kos.models import (
    AIModel,
    AITaskRoute,
    AuditLog,
    Claim,
    CourseMaterial,
    CourseModule,
    Entity,
    Evidence,
    Job,
    JobStatus,
    Lesson,
    ModulePageRevision,
    SourceVersion,
)

PAGE_KIND = "module.page"
# Its own route, not `synthesize`: that one is Haiku with effort "high", and on a
# module (16,800 input tokens of concept sheets) the thinking ate the whole 16,000
# output budget and came back with stop_reason=max_tokens and no page at all.
TASK = "module_page"
# A page out of two claims would say less than the list of concepts it came from.
MIN_CLAIMS = 5
# Sheets are per concept; past this the page stops being about the module.
MAX_CONCEPTS = 25

__all__ = [
    "MAX_CONCEPTS",
    "MIN_CLAIMS",
    "PAGE_KIND",
    "PageError",
    "accept",
    "current",
    "estimate",
    "generating",
    "live_claim_ids",
    "out",
    "overview",
    "page_job",
    "propose",
    "reject",
    "source_ids",
    "write",
]


async def source_ids(db: AsyncSession, module_id: uuid.UUID) -> list[uuid.UUID]:
    """The sources of every lesson of the module, once each: those attached to a
    lesson, and the document a lesson built from a chapter reads a piece of."""
    from kos.study import lessons as ls

    rows = await db.scalars(
        select(CourseMaterial.source_id)
        .join(Lesson, Lesson.id == CourseMaterial.lesson_id)
        .where(Lesson.module_id == module_id)
    )
    out = list(dict.fromkeys(rows.all()))
    lessons = (await db.scalars(select(Lesson).where(Lesson.module_id == module_id))).all()
    for lsn in lessons:
        for part in await ls.parts_of(db, lsn.id):
            version = await db.get(SourceVersion, part.source_version_id)
            if version is not None and version.source_id not in out:
                out.append(version.source_id)
    return out


async def module_lessons(db: AsyncSession, module_id: uuid.UUID) -> list[Lesson]:
    return list(
        (
            await db.scalars(
                select(Lesson).where(Lesson.module_id == module_id).order_by(Lesson.position)
            )
        ).all()
    )


async def live_claim_ids(db: AsyncSession, module_id: uuid.UUID) -> list[str]:
    """Claims cited from the fragments the module's lessons cover, oldest first.

    By fragment and not by material, for the same reason as the knowledge view: a
    course built from the chapters of one document hangs that document from the
    **course**, and each lesson is a page range. Counting materials per lesson left
    those modules with zero claims, and the page refused to be written.
    """
    from kos.study import knowledge_view as kv

    fragments = await kv.lesson_fragments(db, await module_lessons(db, module_id))
    segments: set[uuid.UUID] = set()
    for segs in fragments.values():
        segments |= segs
    if not segments:
        return []
    rows = await db.scalars(
        select(Claim.id)
        .join(Evidence, Evidence.claim_id == Claim.id)
        .where(Evidence.segment_id.in_(segments), Claim.review_status != "rejected")
        .order_by(Claim.created_at)
    )
    return [str(i) for i in dict.fromkeys(rows.all())]


def out(r: ModulePageRevision) -> dict[str, Any]:
    return {
        "id": str(r.id),
        "body": r.body,
        "citations": r.citations or [],
        "claims": len(r.claim_ids or []),
        "origin": r.origin,
        "status": r.status,
        "note": r.note,
        "edited": r.edited,
        "ai_run_id": str(r.ai_run_id) if r.ai_run_id else None,
        "created_at": r.created_at,
        "decided_at": r.decided_at,
    }


async def current(db: AsyncSession, module_id: uuid.UUID) -> ModulePageRevision | None:
    return await db.scalar(
        select(ModulePageRevision).where(
            ModulePageRevision.module_id == module_id, ModulePageRevision.status == "current"
        )
    )


def _audit(db, actor: str, action: str, r: ModulePageRevision, before=None) -> None:
    db.add(
        AuditLog(
            actor=actor,
            action=action,
            subject_table="module_page_revisions",
            subject_id=str(r.id),
            before=before,
            after={"module_id": str(r.module_id), "origin": r.origin, "chars": len(r.body)},
        )
    )


async def _make_current(db: AsyncSession, r: ModulePageRevision) -> None:
    old = await current(db, r.module_id)
    now = datetime.now(UTC)
    if old is not None and old.id != r.id:
        old.status, old.decided_at = "replaced", now
        await db.flush()  # one current page at a time (unique index)
    r.status, r.decided_at = "current", now


async def write(
    db: AsyncSession, module: CourseModule, body: str, base: ModulePageRevision | None = None
) -> ModulePageRevision:
    """Your own text (or your edit of the current page). Marks refer to ``base``."""
    if base is not None and base.module_id != module.id:
        raise PageError("esa versión es de otro módulo")
    body, citations = renumber(body, list(base.citations or []) if base else [])
    old = await current(db, module.id)
    if old is not None and old.body == body and old.citations == citations:
        return old
    r = ModulePageRevision(
        module_id=module.id,
        body=body,
        citations=citations,
        claim_ids=list(base.claim_ids or []) if base else await live_claim_ids(db, module.id),
        origin="user",
        edited=base is not None,
    )
    db.add(r)
    await db.flush()
    await _make_current(db, r)
    _audit(db, "user", "module_page.written", r)
    return r


async def propose(
    db: AsyncSession,
    module: CourseModule,
    *,
    body: str,
    citations: list[dict[str, Any]],
    claim_ids: list[str],
    origin: str,
    note: str | None = None,
    ai_run_id: uuid.UUID | None = None,
    actor: str = "ai",
) -> ModulePageRevision:
    body, citations = renumber(body, citations)
    waiting = (
        await db.scalars(
            select(ModulePageRevision.id).where(
                ModulePageRevision.module_id == module.id,
                ModulePageRevision.status == "proposed",
            )
        )
    ).all()
    if len(waiting) >= MAX_PROPOSALS:
        raise PageError(f"ya hay {MAX_PROPOSALS} propuestas de página sin revisar")
    r = ModulePageRevision(
        module_id=module.id,
        body=body,
        citations=citations,
        claim_ids=claim_ids,
        origin=origin,
        status="proposed",
        note=(note or "").strip() or None,
        ai_run_id=ai_run_id,
    )
    db.add(r)
    await db.flush()
    _audit(db, actor, "module_page.proposed", r)
    return r


async def accept(
    db: AsyncSession, r: ModulePageRevision, body: str | None = None
) -> ModulePageRevision:
    """Accept a proposal (as is or edited), or bring back an earlier version."""
    if r.status not in ("proposed", "replaced", "rejected"):
        raise PageError("esta versión ya es la página actual")
    if body is not None:
        new_body, citations = renumber(body, list(r.citations or []))
        if new_body != r.body:
            r.body, r.citations, r.edited = new_body, citations, True
    before = r.status
    await _make_current(db, r)
    _audit(
        db,
        "user",
        "module_page.accepted" if before == "proposed" else "module_page.restored",
        r,
        before={"status": before},
    )
    return r


async def reject(db: AsyncSession, r: ModulePageRevision) -> None:
    if r.status != "proposed":
        raise PageError("solo se descarta una propuesta")
    r.status, r.decided_at = "rejected", datetime.now(UTC)
    _audit(db, "user", "module_page.rejected", r, before={"status": "proposed"})


async def generating(db: AsyncSession, module_id: uuid.UUID) -> Job | None:
    return await db.scalar(
        select(Job)
        .where(
            Job.kind == PAGE_KIND,
            Job.payload["module_id"].astext == str(module_id),
            Job.status.in_([JobStatus.pending, JobStatus.processing]),
        )
        .limit(1)
    )


async def last_failure(db: AsyncSession, module_id: uuid.UUID) -> str | None:
    job = await db.scalar(
        select(Job)
        .where(Job.kind == PAGE_KIND, Job.payload["module_id"].astext == str(module_id))
        .order_by(Job.created_at.desc())
        .limit(1)
    )
    if job is None or job.status != JobStatus.failed:
        return None
    return job.last_error or "la redacción falló"


async def sheet(db: AsyncSession, module: CourseModule, ctx) -> str:
    """What the model is sent: the module, its lessons in order, and the sheet of each
    of its most-cited concepts restricted to the module's own materials."""
    from kos.ai import query as aq
    from kos.study import knowledge_view as kv

    lessons = await module_lessons(db, module.id)
    concepts, _split = await kv.concepts_in(db, await kv.lesson_fragments(db, lessons))
    concepts = concepts[:MAX_CONCEPTS]
    sources = await source_ids(db, module.id)

    lines = [f"Módulo: {module.title}"]
    if module.description:
        lines.append(f"Descripción: {module.description}")
    lines.append("Lecciones, en orden: " + ", ".join(lsn.title for lsn in lessons))
    lines.append(
        f"Conceptos del módulo ({len(concepts)}), del más citado al menos: "
        + ", ".join(f"{k['name']} ({k['claims']})" for k in concepts)
    )
    for k in concepts:
        entity = await db.get(Entity, uuid.UUID(k["id"]))
        if entity is None:
            continue
        lines.append("")
        lines.append(await aq.concept_sheet(db, entity, ctx, sources=sources))
    return "\n".join(lines)


async def estimate(db: AsyncSession, module: CourseModule) -> dict[str, Any]:
    """What «Redactar con IA» would cost for this module."""
    from kos.ai import query as aq

    ctx = aq.Context()
    text = await sheet(db, module, ctx)
    chars = len(text) + ctx.chars + PROMPT_OVERHEAD_CHARS
    route = await db.get(AITaskRoute, TASK)
    model = await db.get(AIModel, route.model_name) if route else None
    in_tokens = int(chars / CHARS_PER_TOKEN)
    cost = None
    if model is not None:
        cost = round(
            (
                in_tokens * float(model.input_usd_per_mtok)
                + OUTPUT_TOKENS * float(model.output_usd_per_mtok)
            )
            / 1_000_000,
            4,
        )
    return {
        "claims": len(await live_claim_ids(db, module.id)),
        "fragments": len(ctx.fragments),
        "input_tokens": in_tokens,
        "output_tokens": OUTPUT_TOKENS,
        "model": model.name if model else None,
        "cost_usd": cost,
    }


async def overview(db: AsyncSession, module: CourseModule) -> dict[str, Any]:
    rows = (
        await db.scalars(
            select(ModulePageRevision)
            .where(
                ModulePageRevision.module_id == module.id,
                ModulePageRevision.status.in_(["current", "proposed", "replaced"]),
            )
            .order_by(ModulePageRevision.created_at.desc())
        )
    ).all()
    cur = next((r for r in rows if r.status == "current"), None)
    claims = await live_claim_ids(db, module.id)
    job = await generating(db, module.id)
    return {
        "current": out(cur) if cur else None,
        "proposals": [out(r) for r in rows if r.status == "proposed"],
        "history": [out(r) for r in rows if r.status == "replaced"][:20],
        "claims": len(claims),
        # claims extracted after the page was written: it is out of date, not wrong
        "new_claims": len(set(claims) - set(cur.claim_ids or [])) if cur else 0,
        "can_generate": len(claims) >= MIN_CLAIMS,
        "min_claims": MIN_CLAIMS,
        "generating": str(job.id) if job else None,
        "failed": None if job else await last_failure(db, module.id),
    }


def page_job(module_id: uuid.UUID) -> Job:
    return Job(
        kind=PAGE_KIND,
        status=JobStatus.pending,
        max_attempts=3,
        payload={"module_id": str(module_id)},
    )
