"""Settings you change from the web instead of editing the server's .env.

Today: the contact address that Crossref, PubMed and Unpaywall ask for. It is never
taken from your account — you type it yourself — and it is only sent to those three.
If the server's .env already sets one, it wins and this cannot change it.
"""

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field

from kos import app_settings
from kos.api.deps import DbDep, UserDep

router = APIRouter(prefix="/api/settings", tags=["settings"])


@router.get("/contact")
async def contact(db: DbDep, _: UserDep):
    return await app_settings.contact_status(db)


class ContactIn(BaseModel):
    email: str = Field(min_length=5, max_length=254)


@router.put("/contact")
async def set_contact(body: ContactIn, db: DbDep, _: UserDep):
    try:
        return await app_settings.set_contact(db, body.email)
    except app_settings.SettingError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None


@router.delete("/contact")
async def clear_contact(db: DbDep, _: UserDep):
    return await app_settings.clear_contact(db)
