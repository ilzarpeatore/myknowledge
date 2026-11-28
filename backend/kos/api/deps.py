from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from kos.auth import service
from kos.config import Settings, get_settings
from kos.db import get_db
from kos.models import User

DbDep = Annotated[AsyncSession, Depends(get_db)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


async def current_user(request: Request, db: DbDep, settings: SettingsDep) -> User:
    token = request.cookies.get(settings.session_cookie_name)
    user = await service.resolve_session(db, token) if token else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not authenticated")
    return user


UserDep = Annotated[User, Depends(current_user)]


async def with_contact(db: DbDep) -> str | None:
    """Resolve, once per request, the contact address sent to Crossref, PubMed and
    Unpaywall (the server's .env wins over the one saved from the web), and leave it
    where those clients read it."""
    from kos.app_settings import use_contact

    return await use_contact(db)


ContactDep = Annotated[str | None, Depends(with_contact)]
