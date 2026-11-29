"""Sources that are the same work (same study, same DOI) and joining them."""

import uuid

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel

from kos.api.deps import DbDep, UserDep
from kos.library import same_work as sw
from kos.library import service as library

router = APIRouter(prefix="/api", tags=["library"])


@router.get("/same-work")
async def all_groups(db: DbDep, _: UserDep):
    """Every group of sources that look like the same article."""
    return await sw.groups(db)


@router.get("/sources/{source_id}/same-work")
async def groups_of(source_id: uuid.UUID, db: DbDep, _: UserDep):
    if await library.get_source(db, source_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "fuente no encontrada")
    return await sw.groups(db, source_id)


class JoinIn(BaseModel):
    other_id: uuid.UUID


@router.post("/sources/{source_id}/join")
async def join(source_id: uuid.UUID, body: JoinIn, db: DbDep, _: UserDep):
    """Keep this source and archive ``other_id``, moving to this one what you made on it."""
    keep = await library.get_source(db, source_id)
    other = await library.get_source(db, body.other_id)
    if keep is None or other is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "fuente no encontrada")
    try:
        return {"moved": await sw.join(db, keep, other)}
    except sw.SameWorkError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
