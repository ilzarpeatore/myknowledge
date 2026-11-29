"""Generating definitions in bulk: every concept of a branch that has none.

The cost is shown **before** anything starts, and it is an estimate of the worst
case: for each concept, the model sees its sheet (its claims) plus the fragments the
search finds for its names, and writes a short definition with its citations.

What is queued is one ordinary ``concept.define`` job per concept, so each one keeps
everything a single definition has: verified quotes, a proposal the user accepts or
discards, its own ``ai_runs`` row with the real cost, and the monthly budget check
(a run that would go over it stops there and the rest stay queued).
"""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from kos.ai.calibration import note_estimate
from kos.knowledge import definitions as defs
from kos.knowledge.definitions_ai import SEARCH_FRAGMENTS
from kos.library.disciplines import with_descendants
from kos.models import (
    AIModel,
    AITaskRoute,
    AuditLog,
    Claim,
    ClaimEntity,
    Entity,
    EntityDiscipline,
    Job,
    JobStatus,
    SourceSegment,
)

MAX_PER_RUN = 200
# System prompt plus the instructions of each call (measured on the define prompt).
PROMPT_OVERHEAD_CHARS = 4_000
# A definition answer: the short one, the extended one and its citations.
OUTPUT_TOKENS = 800
CHARS_PER_TOKEN = 3.5
DEFAULT_FRAGMENT_CHARS = 1_500


class BatchError(Exception):
    pass


def _without_definition():
    return (
        (Entity.status != "merged")
        & (Entity.type_key == "concept")
        & (func.coalesce(func.trim(Entity.short_definition), "") == "")
    )


async def candidates(
    db: AsyncSession,
    *,
    discipline_id: uuid.UUID | None = None,
    limit: int = MAX_PER_RUN,
) -> list[Entity]:
    """Concepts with no definition, in a branch (and its sub-areas) or in all of them.
    Concepts whose definition is already being generated, or that already have a
    proposal waiting, are left out: there is nothing to ask for."""
    stmt = select(Entity).where(_without_definition())
    if discipline_id is not None:
        ids = await with_descendants(db, [discipline_id])
        stmt = stmt.where(
            Entity.id.in_(
                select(EntityDiscipline.entity_id).where(EntityDiscipline.discipline_id.in_(ids))
            )
        )
    rows = (await db.scalars(stmt.order_by(Entity.canonical_name).limit(MAX_PER_RUN * 3))).all()
    out: list[Entity] = []
    for entity in rows:
        if await defs.pending_count(db, entity.id) >= 1:
            continue
        if await defs.generating(db, entity.id):
            continue
        out.append(entity)
        if len(out) >= max(1, min(limit, MAX_PER_RUN)):
            break
    return out


async def _avg_fragment_chars(db: AsyncSession) -> float:
    value = await db.scalar(select(func.avg(func.length(SourceSegment.text))))
    return float(value) if value else DEFAULT_FRAGMENT_CHARS


async def _claim_chars(db: AsyncSession, entity_ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not entity_ids:
        return {}
    rows = (
        await db.execute(
            select(ClaimEntity.entity_id, func.coalesce(func.sum(func.length(Claim.text)), 0))
            .join(Claim, Claim.id == ClaimEntity.claim_id)
            .where(ClaimEntity.entity_id.in_(entity_ids))
            .group_by(ClaimEntity.entity_id)
        )
    ).all()
    return {eid: int(chars) for eid, chars in rows}


async def estimate(db: AsyncSession, entities: list[Entity]) -> dict[str, Any]:
    """What generating these definitions would cost, in the worst case."""
    route = await db.get(AITaskRoute, "define")
    model = await db.get(AIModel, route.model_name) if route else None
    avg = await _avg_fragment_chars(db)
    claims = await _claim_chars(db, [e.id for e in entities])
    in_chars = 0.0
    for e in entities:
        # the sheet (its claims and their fragments) plus what the search brings
        in_chars += PROMPT_OVERHEAD_CHARS + min(claims.get(e.id, 0), 20_000)
        in_chars += SEARCH_FRAGMENTS * avg
    in_tokens = in_chars / CHARS_PER_TOKEN
    out_tokens = OUTPUT_TOKENS * len(entities)
    cost = None
    if model is not None:
        cost = round(
            float(
                in_tokens * float(model.input_usd_per_mtok)
                + out_tokens * float(model.output_usd_per_mtok)
            )
            / 1_000_000,
            4,
        )
    return {
        "concepts": len(entities),
        "calls": len(entities),
        "input_tokens": int(in_tokens),
        "output_tokens": int(out_tokens),
        "model": model.name if model else None,
        "cost_usd": cost,
        "note": "estimación del caso peor: una llamada por concepto, con su ficha y"
        f" hasta {SEARCH_FRAGMENTS} fragmentos de tu biblioteca",
    }


async def in_flight(db: AsyncSession) -> dict[str, int]:
    rows = (
        await db.execute(
            select(Job.status, func.count())
            .where(Job.kind == defs.DEFINE_KIND)
            .group_by(Job.status)
        )
    ).all()
    counts = {s.value if hasattr(s, "value") else str(s): int(n) for s, n in rows}
    return {
        "pending": counts.get(JobStatus.pending.value, 0),
        "processing": counts.get(JobStatus.processing.value, 0),
        "failed": counts.get(JobStatus.failed.value, 0),
        "completed": counts.get(JobStatus.completed.value, 0),
    }


async def overview(
    db: AsyncSession, *, discipline_id: uuid.UUID | None = None, limit: int = MAX_PER_RUN
) -> dict[str, Any]:
    chosen = await candidates(db, discipline_id=discipline_id, limit=limit)
    total = (
        await db.scalar(select(func.count()).select_from(Entity).where(_without_definition())) or 0
    )
    return {
        "without_definition_total": total,
        "selected": [{"id": str(e.id), "slug": e.slug, "name": e.canonical_name} for e in chosen],
        "estimate": await estimate(db, chosen),
        "jobs": await in_flight(db),
        "max_per_run": MAX_PER_RUN,
    }


async def start(
    db: AsyncSession,
    *,
    discipline_id: uuid.UUID | None = None,
    entity_ids: list[uuid.UUID] | None = None,
    limit: int = MAX_PER_RUN,
) -> dict[str, Any]:
    """Queue one definition per chosen concept. Returns what was queued and its
    estimate, so the page can show the same figures it showed before confirming."""
    if entity_ids:
        if len(entity_ids) > MAX_PER_RUN:
            raise BatchError(f"máximo {MAX_PER_RUN} conceptos por tanda")
        chosen: list[Entity] = []
        for eid in entity_ids:
            entity = await db.get(Entity, eid)
            if entity is None or entity.status == "merged":
                raise BatchError("algún concepto no existe")
            if await defs.generating(db, entity.id):
                continue
            chosen.append(entity)
    else:
        chosen = await candidates(db, discipline_id=discipline_id, limit=limit)
    if not chosen:
        raise BatchError("no hay conceptos sin definición que pedir")
    plan = await estimate(db, chosen)
    for entity in chosen:
        j = defs.define_job(entity.id)
        if plan.get("cost_usd") is not None:
            note_estimate(j, plan["cost_usd"] / len(chosen))
        db.add(j)
    db.add(
        AuditLog(
            actor="user",
            action="definitions.batch",
            subject_table="entities",
            subject_id=None,
            after={
                "concepts": len(chosen),
                "discipline_id": str(discipline_id) if discipline_id else None,
                "estimated_cost_usd": plan["cost_usd"],
            },
        )
    )
    await db.commit()
    return {"queued": len(chosen), "estimate": plan}
