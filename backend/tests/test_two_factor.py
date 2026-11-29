"""Second factor (TOTP): setup confirmed by a code, login asks for it, codes work once,
recovery codes work once, disabling needs password and code, and the server can
disable it when everything is lost."""

from kos.auth import service, totp
from kos.models import User

from .conftest import PASSWORD


def test_rfc6238_vector():
    # RFC 6238 appendix B, SHA-1, T = 59 s -> 94287082 (8 digits; we use the last 6)
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # base32 of "12345678901234567890"
    assert totp.code_at(secret, 59 // 30) == "287082"


def test_a_step_is_accepted_once_and_within_the_window():
    s = totp.new_secret()
    now = 1_800_000_000.0
    here = totp.current_step(now)
    assert totp.verify(s, totp.code_at(s, here - 1), None, now) == here - 1
    assert totp.verify(s, totp.code_at(s, here), here, now) is None  # already used
    assert totp.verify(s, totp.code_at(s, here - 3), None, now) is None  # too old
    assert totp.verify(s, "12 34", None, now) is None


async def login(client, code=None):
    body = {"username": "owner", "password": PASSWORD}
    if code is not None:
        body["code"] = code
    return await client.post("/api/auth/login", json=body)


async def test_enable_then_login_needs_the_code(auth_client, client, db):
    assert (await auth_client.get("/api/auth/2fa")).json() == {
        "enabled": False,
        "recovery_left": 0,
        "pending": False,
    }
    setup = (await auth_client.post("/api/auth/2fa/setup")).json()
    assert setup["uri"].startswith("otpauth://totp/myknowledge:owner?secret=")
    secret = setup["secret"]
    # a wrong code does not enable it
    r = await auth_client.post("/api/auth/2fa/enable", json={"code": "000000"})
    assert r.status_code == 400
    r = await auth_client.post(
        "/api/auth/2fa/enable", json={"code": totp.code_at(secret, totp.current_step())}
    )
    assert r.status_code == 200, r.text
    codes = r.json()["recovery_codes"]
    assert len(codes) == 10
    stored = (await db.execute(User.__table__.select())).first()
    assert secret not in (stored.totp_secret_enc or "")  # stored encrypted
    # this session stays open
    assert (await auth_client.get("/api/auth/me")).status_code == 200

    auth_client.cookies.clear()
    r = await login(auth_client)
    assert r.status_code == 401 and r.json()["detail"] == "code_required"
    assert (await login(auth_client, "123456")).status_code == 401
    # the code used to enable it cannot be used again; the next one can
    nxt = totp.code_at(secret, totp.current_step() + 1)
    assert (await login(auth_client, nxt)).status_code == 200
    assert (await login(auth_client, nxt)).status_code == 401  # replay
    # a recovery code works once
    assert (await login(auth_client, codes[0].upper())).status_code == 200
    assert (await login(auth_client, codes[0])).status_code == 401
    assert (await auth_client.get("/api/auth/2fa")).json()["recovery_left"] == 9

    # disabling needs password and a code
    r = await auth_client.post("/api/auth/2fa/disable", json={"password": "mal", "code": codes[1]})
    assert r.status_code == 400
    r = await auth_client.post(
        "/api/auth/2fa/disable", json={"password": PASSWORD, "code": codes[1]}
    )
    assert r.status_code == 204
    auth_client.cookies.clear()
    assert (await login(auth_client)).status_code == 200


async def test_server_can_disable_it(auth_client, db):
    secret = (await auth_client.post("/api/auth/2fa/setup")).json()["secret"]
    await auth_client.post(
        "/api/auth/2fa/enable", json={"code": totp.code_at(secret, totp.current_step())}
    )
    await service.disable_second_factor(db, "owner")
    assert (await auth_client.get("/api/auth/me")).status_code == 401  # sessions closed
    assert (await login(auth_client)).status_code == 200


async def test_wrong_codes_count_as_failed_logins(auth_client):
    secret = (await auth_client.post("/api/auth/2fa/setup")).json()["secret"]
    await auth_client.post(
        "/api/auth/2fa/enable", json={"code": totp.code_at(secret, totp.current_step())}
    )
    statuses = [(await login(auth_client, "000000")).status_code for _ in range(12)]
    assert statuses[-1] == 429


async def test_open_sessions_and_closing_the_others(auth_client, client):
    import httpx

    from kos.api.main import create_app

    other = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app()), base_url="http://testserver"
    )
    async with other:
        await login(other)
        rows = (await auth_client.get("/api/auth/sessions")).json()
        assert len(rows) == 2 and sum(r["current"] for r in rows) == 1
        r = await auth_client.post("/api/auth/sessions/close-others")
        assert r.json() == {"closed": 1}
        assert (await other.get("/api/auth/me")).status_code == 401
        assert (await auth_client.get("/api/auth/me")).status_code == 200
