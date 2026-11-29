from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from kos.api.deps import DbDep, SettingsDep, UserDep
from kos.auth import service

router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=1024)
    code: str | None = Field(default=None, max_length=32)  # second factor, when enabled


class MeOut(BaseModel):
    username: str


@router.post("/login", response_model=MeOut)
async def login(body: LoginIn, request: Request, response: Response, db: DbDep, s: SettingsDep):
    ip = request.client.host if request.client else None
    try:
        new = await service.login(
            db, s, body.username, body.password, ip, request.headers.get("user-agent"), body.code
        )
    except service.SecondFactorRequired:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "code_required") from None
    except service.TooManyAttempts:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "too many failed attempts; try again later"
        ) from None
    except service.InvalidCredentials:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials") from None
    response.set_cookie(
        s.session_cookie_name,
        new.token,
        max_age=s.session_ttl_hours * 3600,
        httponly=True,
        secure=s.cookie_secure,
        samesite="lax",
        path="/",
    )
    return MeOut(username=body.username.strip().lower())


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(request: Request, response: Response, db: DbDep, s: SettingsDep):
    token = request.cookies.get(s.session_cookie_name)
    if token:
        await service.logout(db, token)
    response.delete_cookie(s.session_cookie_name, path="/")


@router.get("/me", response_model=MeOut)
async def me(user: UserDep):
    return MeOut(username=user.username)


# ---- second factor -------------------------------------------------------------------


class TwoFactorOut(BaseModel):
    enabled: bool
    recovery_left: int
    pending: bool


@router.get("/2fa", response_model=TwoFactorOut)
async def two_factor_status(user: UserDep):
    return TwoFactorOut(
        enabled=user.totp_enabled_at is not None,
        recovery_left=len(user.recovery_codes or []),
        pending=user.totp_pending_enc is not None,
    )


@router.post("/2fa/setup")
async def two_factor_setup(db: DbDep, user: UserDep):
    """A new secret to add to the authenticator app. Nothing changes until a first
    code confirms it (``/2fa/enable``)."""
    from kos.auth import totp

    if user.totp_enabled_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "el segundo factor ya está activado")
    secret = totp.new_secret()
    try:
        user.totp_pending_enc = totp.encrypt(secret)
    except totp.TotpError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    await db.commit()
    return {"secret": secret, "uri": totp.uri(secret, user.username)}


class CodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=32)


@router.post("/2fa/enable")
async def two_factor_enable(
    body: CodeIn, request: Request, db: DbDep, s: SettingsDep, user: UserDep
):
    """Confirm the secret with a code from the app. Returns the recovery codes (shown
    only now) and closes every other open session."""
    from datetime import UTC, datetime

    from sqlalchemy import delete

    from kos.auth import totp
    from kos.models import AuditLog, UserSession

    if user.totp_enabled_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "el segundo factor ya está activado")
    if not user.totp_pending_enc:
        raise HTTPException(status.HTTP_409_CONFLICT, "empieza la configuración de nuevo")
    try:
        secret = totp.decrypt(user.totp_pending_enc)
    except totp.TotpError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    step = totp.verify(secret, body.code, None)
    if step is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "el código no es correcto: comprueba la hora del móvil y escribe el actual",
        )
    codes, hashes = totp.new_recovery_codes()
    user.totp_secret_enc, user.totp_pending_enc = user.totp_pending_enc, None
    user.totp_enabled_at, user.totp_last_step, user.recovery_codes = (
        datetime.now(UTC),
        step,
        hashes,
    )
    token = request.cookies.get(s.session_cookie_name)
    await db.execute(
        delete(UserSession).where(
            UserSession.user_id == user.id,
            UserSession.token_hash != service.hash_token(token or ""),
        )
    )
    db.add(
        AuditLog(
            actor="user", action="auth.2fa_enabled", subject_table="users", subject_id=str(user.id)
        )
    )
    await db.commit()
    return {"recovery_codes": codes}


class DisableIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=6, max_length=32)


@router.post("/2fa/disable", status_code=status.HTTP_204_NO_CONTENT)
async def two_factor_disable(body: DisableIn, db: DbDep, user: UserDep):
    """Needs the password and a current code (or a recovery code)."""
    from kos.auth import totp
    from kos.models import AuditLog

    if not user.totp_enabled_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "el segundo factor no está activado")
    try:
        ok = service._verify(user.password_hash, body.password) and (
            service.check_second_factor(user, body.code) is not None
        )
    except totp.TotpError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    if not ok:
        await db.rollback()
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "contraseña o código incorrectos")
    service.clear_second_factor(user)
    db.add(
        AuditLog(
            actor="user", action="auth.2fa_disabled", subject_table="users", subject_id=str(user.id)
        )
    )
    await db.commit()


@router.post("/2fa/recovery-codes")
async def new_recovery_codes(body: CodeIn, db: DbDep, user: UserDep):
    """Replace the recovery codes (the old ones stop working). Needs a current code."""
    from kos.auth import totp

    if not user.totp_enabled_at:
        raise HTTPException(status.HTTP_409_CONFLICT, "el segundo factor no está activado")
    step = totp.verify(totp.decrypt(user.totp_secret_enc), body.code, user.totp_last_step)
    if step is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "el código no es correcto")
    codes, hashes = totp.new_recovery_codes()
    user.totp_last_step, user.recovery_codes = step, hashes
    await db.commit()
    return {"recovery_codes": codes}


# ---- open sessions --------------------------------------------------------------------


@router.get("/sessions")
async def sessions(request: Request, db: DbDep, s: SettingsDep, user: UserDep):
    """Where your account is signed in (device and address of each open session)."""
    from datetime import UTC, datetime

    from sqlalchemy import select

    from kos.models import UserSession

    mine = service.hash_token(request.cookies.get(s.session_cookie_name) or "")
    rows = (
        await db.scalars(
            select(UserSession)
            .where(UserSession.user_id == user.id, UserSession.expires_at > datetime.now(UTC))
            .order_by(UserSession.last_seen_at.desc().nulls_last())
        )
    ).all()
    return [
        {
            "id": str(r.id),
            "current": r.token_hash == mine,
            "created_at": r.created_at,
            "last_seen_at": r.last_seen_at,
            "user_agent": r.user_agent,
            "ip": str(r.ip) if r.ip else None,
        }
        for r in rows
    ]


@router.post("/sessions/close-others")
async def close_other_sessions(request: Request, db: DbDep, s: SettingsDep, user: UserDep):
    from sqlalchemy import delete

    from kos.models import AuditLog, UserSession

    mine = service.hash_token(request.cookies.get(s.session_cookie_name) or "")
    n = (
        await db.execute(
            delete(UserSession).where(
                UserSession.user_id == user.id, UserSession.token_hash != mine
            )
        )
    ).rowcount
    db.add(AuditLog(actor="user", action="auth.sessions_closed", after={"closed": n}))
    await db.commit()
    return {"closed": n}
