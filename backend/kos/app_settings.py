"""Settings the user changes from the web, kept in the database.

They are not secrets (those live in ``kos.ai.credentials``, encrypted) and they are
not server configuration either: they are choices that would otherwise mean editing
the ``.env`` and restarting, which on a server means opening a terminal.

The server's environment always wins: if the ``.env`` sets a value, the web shows it
as «la pone el servidor» and does not let it be changed from the app.

For now there is one: the **contact address** that Crossref, PubMed and Unpaywall ask
for. It is never taken from your account: you type it yourself, knowing that those
three services receive it, and you can remove it whenever you want.
"""

import contextvars
import re
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from kos.config import get_settings
from kos.models import AppSetting, AuditLog

CONTACT = "contact_email"
# Deliberately simple: one «@», no spaces, something on each side, a dot in the host.
EMAIL = re.compile(r"^[^@\s,;<>()\[\]]{1,64}@[A-Za-z0-9.\-]{3,180}\.[A-Za-z]{2,24}$")

# The address to use in the call running in this request or job (see contact_now).
current_contact: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "kos_contact_email", default=None
)


class SettingError(Exception):
    pass


async def get(db: AsyncSession, name: str) -> str | None:
    row = await db.get(AppSetting, name)
    return row.value if row else None


async def put(db: AsyncSession, name: str, value: str) -> None:
    row = await db.get(AppSetting, name)
    if row is None:
        db.add(AppSetting(name=name, value=value, updated_at=datetime.now(UTC)))
    else:
        row.value, row.updated_at = value, datetime.now(UTC)
    db.add(
        AuditLog(
            actor="user",
            action="setting.changed",
            subject_table="app_settings",
            subject_id=name,
            after={"value": value},
        )
    )


async def remove(db: AsyncSession, name: str) -> None:
    row = await db.get(AppSetting, name)
    if row is not None:
        await db.delete(row)
        db.add(
            AuditLog(
                actor="user",
                action="setting.removed",
                subject_table="app_settings",
                subject_id=name,
            )
        )


# ---- the contact address -----------------------------------------------------------


def env_contact() -> str | None:
    s = get_settings()
    return ((s.unpaywall_email or s.crossref_mailto) or "").strip() or None


async def contact_for_call(db: AsyncSession) -> str | None:
    """The address to send, or None to send none. The server's .env wins."""
    return env_contact() or await get(db, CONTACT)


def contact_now() -> str | None:
    """The address resolved for this request or job (set by the API dependency or by
    the job), falling back to the server's environment."""
    return current_contact.get() or env_contact()


async def use_contact(db: AsyncSession) -> str | None:
    value = await contact_for_call(db)
    current_contact.set(value)
    return value


async def contact_status(db: AsyncSession) -> dict[str, Any]:
    from_env = env_contact()
    stored = await get(db, CONTACT)
    row = await db.get(AppSetting, CONTACT)
    return {
        "email": from_env or stored,
        # environment: set in the server's .env | app: set from this page | None
        "source": "environment" if from_env else ("app" if stored else None),
        "editable": not from_env,
        "updated_at": row.updated_at.isoformat() if row else None,
    }


async def set_contact(db: AsyncSession, email: str) -> dict[str, Any]:
    email = " ".join(email.split())
    if not EMAIL.match(email) or len(email) > 254:
        raise SettingError("esa dirección de correo no parece válida")
    if env_contact():
        raise SettingError(
            "la dirección ya viene del .env del servidor: cámbiala allí (KOS_CROSSREF_MAILTO)"
        )
    await put(db, CONTACT, email)
    await db.commit()
    return await contact_status(db)


async def clear_contact(db: AsyncSession) -> dict[str, Any]:
    await remove(db, CONTACT)
    await db.commit()
    return await contact_status(db)
