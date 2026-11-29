"""Second factor: time-based one-time codes (RFC 6238, the 6 digits of Google
Authenticator, Aegis, 1Password…) and single-use recovery codes.

The secret is stored encrypted with ``KOS_SECRET_KEY`` (the same key that protects the
Anthropic key saved from the web). A code is accepted within ±1 step (30 s) for clock
drift, and only once: the last step used is remembered, so a code seen over someone's
shoulder cannot be replayed. Wrong codes count as failed logins, so the usual login
throttling applies.
"""

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote

from cryptography.fernet import InvalidToken

from kos.ai.credentials import CredentialsError, _fernet

STEP = 30
DIGITS = 6
WINDOW = 1
RECOVERY_CODES = 10
ISSUER = "myknowledge"


class TotpError(Exception):
    pass


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def code_at(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10**DIGITS).zfill(DIGITS)


def current_step(now: float | None = None) -> int:
    return int((time.time() if now is None else now) // STEP)


def verify(secret: str, code: str, last_step: int | None, now: float | None = None) -> int | None:
    """The step the code belongs to, or None. A step already used is refused."""
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if len(code) != DIGITS:
        return None
    here = current_step(now)
    for step in range(here - WINDOW, here + WINDOW + 1):
        if last_step is not None and step <= last_step:
            continue
        if hmac.compare_digest(code_at(secret, step), code):
            return step
    return None


def uri(secret: str, username: str) -> str:
    label = quote(f"{ISSUER}:{username}", safe=":@")
    return f"otpauth://totp/{label}?secret={secret}&issuer={ISSUER}&digits={DIGITS}&period={STEP}"


def encrypt(secret: str) -> str:
    try:
        return _fernet().encrypt(secret.encode()).decode()
    except CredentialsError as exc:
        raise TotpError(str(exc).replace("la clave", "el segundo factor")) from None


def decrypt(token: str) -> str:
    try:
        return _fernet().decrypt(token.encode()).decode()
    except (CredentialsError, InvalidToken):
        raise TotpError(
            "no se puede leer el segundo factor: falta KOS_SECRET_KEY o ha cambiado"
        ) from None


def _normal_recovery(code: str) -> str:
    return "".join(ch for ch in (code or "").lower() if ch.isalnum())


def new_recovery_codes() -> tuple[list[str], list[str]]:
    """(codes to show once, their hashes to store)."""
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    codes = []
    for _ in range(RECOVERY_CODES):
        raw = "".join(secrets.choice(alphabet) for _ in range(10))
        codes.append(f"{raw[:5]}-{raw[5:]}")
    return codes, [hash_recovery(c) for c in codes]


def hash_recovery(code: str) -> str:
    return hashlib.sha256(_normal_recovery(code).encode()).hexdigest()
