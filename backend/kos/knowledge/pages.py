"""The written page of a concept: what your library says about it, as connected prose,
built from its claims and with every statement cited.

A definition says what a concept is in two sentences; the page explains it: how it
works, how it is measured, where the sources agree and where they do not, what is
still open. «Redactar con IA» sends the model the concept sheet (each claim with who
makes it and the fragment that supports it) and asks for sections of paragraphs, each
paragraph with the fragments it rests on and a literal quote of each. Quotes not found
in their fragment are dropped, a paragraph left without any citation is counted and
said in the note, and the result is a proposal: you accept it (as is or edited),
write your own, or bring back an earlier version. Every version stays as history.

The page is Markdown: ``## `` headings and paragraphs, with ``[n]`` marks pointing at
the n-th citation. When you edit it you can move, delete or repeat marks; on saving
they are renumbered in reading order and unused citations are dropped.
"""

import re
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.models import (
    AIModel,
    AITaskRoute,
    AuditLog,
    Claim,
    ClaimEntity,
    ConceptPageRevision,
    Entity,
    Job,
    JobStatus,
)

PAGE_KIND = "concept.page"
TASK = "synthesize"
BODY_MAX = 40_000
MAX_PROPOSALS = 3
MIN_CLAIMS = 2
OUTPUT_TOKENS = 2_500  # a page of 600-1,200 words, worst case
PROMPT_OVERHEAD_CHARS = 4_000
CHARS_PER_TOKEN = 3.5
MARK = re.compile(r"\[(\d{1,3})\]")


class PageError(Exception):
    pass


async def live_claim_ids(db: AsyncSession, entity_id: uuid.UUID) -> list[str]:
    rows = await db.scalars(
        select(Claim.id)
        .join(ClaimEntity, ClaimEntity.claim_id == Claim.id)
        .where(ClaimEntity.entity_id == entity_id, Claim.review_status != "rejected")
        .order_by(Claim.created_at)
    )
    return [str(i) for i in dict.fromkeys(rows.all())]


def renumber(body: str, citations: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Marks in reading order, 1..n; citations no mark uses are dropped."""
    body = (body or "").strip()
    if not body:
        raise PageError("la página está vacía")
    if len(body) > BODY_MAX:
        raise PageError(f"la página admite hasta {BODY_MAX} caracteres")
    order: dict[int, int] = {}
    for m in MARK.finditer(body):
        n = int(m.group(1))
        if not 1 <= n <= len(citations):
            raise PageError(f"la cita [{n}] no existe")
        order.setdefault(n, len(order) + 1)
    new_body = MARK.sub(lambda m: f"[{order[int(m.group(1))]}]", body)
    kept = [citations[old - 1] for old, _new in sorted(order.items(), key=lambda kv: kv[1])]
    return new_body, kept


def out(r: ConceptPageRevision) -> dict[str, Any]:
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


async def current(db: AsyncSession, entity_id: uuid.UUID) -> ConceptPageRevision | None:
    return await db.scalar(
        select(ConceptPageRevision).where(
            ConceptPageRevision.entity_id == entity_id, ConceptPageRevision.status == "current"
        )
    )


def _audit(db, actor: str, action: str, r: ConceptPageRevision, before=None) -> None:
    db.add(
        AuditLog(
            actor=actor,
            action=action,
            subject_table="concept_page_revisions",
            subject_id=str(r.id),
            before=before,
            after={"entity_id": str(r.entity_id), "origin": r.origin, "chars": len(r.body)},
        )
    )


async def _make_current(db: AsyncSession, r: ConceptPageRevision) -> None:
    old = await current(db, r.entity_id)
    now = datetime.now(UTC)
    if old is not None and old.id != r.id:
        old.status, old.decided_at = "replaced", now
        await db.flush()  # one current page at a time (unique index)
    r.status, r.decided_at = "current", now


async def write(
    db: AsyncSession, entity: Entity, body: str, base: ConceptPageRevision | None = None
) -> ConceptPageRevision:
    """Your own text (or your edit of the current page): it becomes the page at once.
    Marks refer to the citations of ``base``."""
    if base is not None and base.entity_id != entity.id:
        raise PageError("esa versión es de otro concepto")
    body, citations = renumber(body, list(base.citations or []) if base else [])
    old = await current(db, entity.id)
    if old is not None and old.body == body and old.citations == citations:
        return old
    r = ConceptPageRevision(
        entity_id=entity.id,
        body=body,
        citations=citations,
        claim_ids=list(base.claim_ids or []) if base else await live_claim_ids(db, entity.id),
        origin="user",
        edited=base is not None,
    )
    db.add(r)
    await db.flush()
    await _make_current(db, r)
    _audit(db, "user", "page.written", r)
    return r


async def propose(
    db: AsyncSession,
    entity: Entity,
    *,
    body: str,
    citations: list[dict[str, Any]],
    claim_ids: list[str],
    origin: str,
    note: str | None = None,
    ai_run_id: uuid.UUID | None = None,
    actor: str = "ai",
) -> ConceptPageRevision:
    body, citations = renumber(body, citations)
    waiting = (
        await db.scalars(
            select(ConceptPageRevision.id).where(
                ConceptPageRevision.entity_id == entity.id,
                ConceptPageRevision.status == "proposed",
            )
        )
    ).all()
    if len(waiting) >= MAX_PROPOSALS:
        raise PageError(f"ya hay {MAX_PROPOSALS} propuestas de página sin revisar")
    r = ConceptPageRevision(
        entity_id=entity.id,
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
    _audit(db, actor, "page.proposed", r)
    return r


async def accept(
    db: AsyncSession, r: ConceptPageRevision, body: str | None = None
) -> ConceptPageRevision:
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
        "page.accepted" if before == "proposed" else "page.restored",
        r,
        before={"status": before},
    )
    return r


async def reject(db: AsyncSession, r: ConceptPageRevision) -> None:
    if r.status != "proposed":
        raise PageError("solo se descarta una propuesta")
    r.status, r.decided_at = "rejected", datetime.now(UTC)
    _audit(db, "user", "page.rejected", r, before={"status": "proposed"})


async def generating(db: AsyncSession, entity_id: uuid.UUID) -> Job | None:
    return await db.scalar(
        select(Job)
        .where(
            Job.kind == PAGE_KIND,
            Job.payload["entity_id"].astext == str(entity_id),
            Job.status.in_([JobStatus.pending, JobStatus.processing]),
        )
        .limit(1)
    )


async def last_failure(db: AsyncSession, entity_id: uuid.UUID) -> str | None:
    job = await db.scalar(
        select(Job)
        .where(Job.kind == PAGE_KIND, Job.payload["entity_id"].astext == str(entity_id))
        .order_by(Job.created_at.desc())
        .limit(1)
    )
    if job is None or job.status != JobStatus.failed:
        return None
    return job.last_error or "la redacción falló"


async def estimate(db: AsyncSession, entity: Entity) -> dict[str, Any]:
    """What «Redactar con IA» would cost: the sheet and its fragments, plus the page."""
    from kos.ai import query as aq

    ctx = aq.Context()
    sheet = await aq.concept_sheet(db, entity, ctx)
    chars = len(sheet) + ctx.chars + PROMPT_OVERHEAD_CHARS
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
        "claims": len(await live_claim_ids(db, entity.id)),
        "fragments": len(ctx.fragments),
        "input_tokens": in_tokens,
        "output_tokens": OUTPUT_TOKENS,
        "model": model.name if model else None,
        "cost_usd": cost,
    }


async def overview(db: AsyncSession, entity: Entity) -> dict[str, Any]:
    rows = (
        await db.scalars(
            select(ConceptPageRevision)
            .where(
                ConceptPageRevision.entity_id == entity.id,
                ConceptPageRevision.status.in_(["current", "proposed", "replaced"]),
            )
            .order_by(ConceptPageRevision.created_at.desc())
        )
    ).all()
    cur = next((r for r in rows if r.status == "current"), None)
    claims = await live_claim_ids(db, entity.id)
    job = await generating(db, entity.id)
    new_claims = len(set(claims) - set(cur.claim_ids or [])) if cur else 0
    return {
        "current": out(cur) if cur else None,
        "proposals": [out(r) for r in rows if r.status == "proposed"],
        "history": [out(r) for r in rows if r.status == "replaced"][:20],
        "claims": len(claims),
        "new_claims": new_claims,
        "can_generate": len(claims) >= MIN_CLAIMS,
        "min_claims": MIN_CLAIMS,
        "generating": str(job.id) if job else None,
        "failed": None if job else await last_failure(db, entity.id),
    }


def page_job(entity_id: uuid.UUID) -> Job:
    return Job(
        kind=PAGE_KIND,
        status=JobStatus.pending,
        max_attempts=3,
        payload={"entity_id": str(entity_id)},
    )
