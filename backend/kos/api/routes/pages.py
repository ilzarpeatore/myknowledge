"""A concept's written page: read it, have the AI write one from the concept's claims
(a proposal), accept it (as is or edited), write or edit your own, bring back an
earlier version."""

import uuid

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from kos.ai.calibration import note_estimate
from kos.api.deps import DbDep, UserDep
from kos.knowledge import pages
from kos.models import ConceptPageRevision, Entity

router = APIRouter(prefix="/api", tags=["pages"])


async def _entity(db, entity_id: uuid.UUID) -> Entity:
    e = await db.get(Entity, entity_id)
    if e is None or e.status == "merged":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "concepto no encontrado")
    return e


async def _revision(db, e: Entity, revision_id: uuid.UUID) -> ConceptPageRevision:
    r = await db.get(ConceptPageRevision, revision_id)
    if r is None or r.entity_id != e.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "versión no encontrada")
    return r


@router.get("/entities/{entity_id}/page")
async def overview(entity_id: uuid.UUID, db: DbDep, _: UserDep):
    return await pages.overview(db, await _entity(db, entity_id))


@router.get("/entities/{entity_id}/page/estimate")
async def estimate(entity_id: uuid.UUID, db: DbDep, _: UserDep):
    return await pages.estimate(db, await _entity(db, entity_id))


class PageIn(BaseModel):
    body: str = Field(max_length=pages.BODY_MAX)
    # the version you edited: its citations are what the [n] marks refer to
    base_id: uuid.UUID | None = None


@router.put("/entities/{entity_id}/page")
async def write(entity_id: uuid.UUID, body: PageIn, db: DbDep, _: UserDep):
    e = await _entity(db, entity_id)
    base = await _revision(db, e, body.base_id) if body.base_id else None
    try:
        r = await pages.write(db, e, body.body, base)
    except pages.PageError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await db.commit()
    return pages.out(r)


@router.post("/entities/{entity_id}/page/generate", status_code=status.HTTP_202_ACCEPTED)
async def generate(entity_id: uuid.UUID, db: DbDep, _: UserDep):
    e = await _entity(db, entity_id)
    if await pages.generating(db, e.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "ya se está redactando la página")
    data = await pages.overview(db, e)
    if not data["can_generate"]:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"hacen falta al menos {pages.MIN_CLAIMS} afirmaciones del concepto para redactar"
            " su página",
        )
    if len(data["proposals"]) >= pages.MAX_PROPOSALS:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "revisa o descarta las propuestas que ya tienes antes de pedir otra",
        )
    est = await pages.estimate(db, e)
    job = pages.page_job(e.id)
    note_estimate(job, est)
    db.add(job)
    await db.commit()
    return {"job_id": str(job.id), "estimate": est}


class AcceptIn(BaseModel):
    body: str | None = Field(default=None, max_length=pages.BODY_MAX)


@router.post("/entities/{entity_id}/page/{revision_id}/accept")
async def accept(
    entity_id: uuid.UUID, revision_id: uuid.UUID, body: AcceptIn, db: DbDep, _: UserDep
):
    e = await _entity(db, entity_id)
    r = await _revision(db, e, revision_id)
    try:
        await pages.accept(db, r, body.body)
    except pages.PageError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await db.commit()
    return pages.out(r)


@router.post("/entities/{entity_id}/page/{revision_id}/reject")
async def reject(entity_id: uuid.UUID, revision_id: uuid.UUID, db: DbDep, _: UserDep):
    e = await _entity(db, entity_id)
    r = await _revision(db, e, revision_id)
    try:
        await pages.reject(db, r)
    except pages.PageError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await db.commit()
    return pages.out(r)
