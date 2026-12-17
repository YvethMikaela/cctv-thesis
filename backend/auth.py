"""Week 10: authentication and access control.

Two kinds of callers:
  * Professor (mobile app): username + password -> JWT bearer token.
  * AI pipeline (processing computer): shared secret in the X-API-Key header.

Passwords are stored only as salted scrypt hashes.
"""
import base64
import hashlib
import hmac
import os
import time
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import APIKeyHeader, OAuth2PasswordBearer
from sqlalchemy.orm import Session

from config import settings
from database import get_db
from models import User

ALGORITHM = "HS256"
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login", auto_error=False)
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


# ---------- passwords ----------

def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(
        password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P
    )
    b64 = lambda b: base64.b64encode(b).decode()
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${b64(salt)}${b64(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(dk_b64)
        dk = hashlib.scrypt(
            password.encode(), salt=salt, n=int(n), r=int(r), p=int(p)
        )
        return hmac.compare_digest(dk, expected)
    except (ValueError, TypeError):
        return False


# Used so a wrong username takes about as long as a wrong password.
DUMMY_HASH = hash_password("not-a-real-password")


# ---------- tokens ----------

def create_access_token(user_id: int, minutes: int | None = None) -> str:
    minutes = settings.access_token_minutes if minutes is None else minutes
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=minutes),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


# ---------- login throttling (in-memory, resets when the server restarts) ----------

MAX_FAILED_LOGINS = 5
LOCKOUT_SECONDS = 300
_failures: dict[str, list[float]] = {}


def reset_login_limiter() -> None:
    _failures.clear()


def _recent_failures(username: str) -> list[float]:
    cutoff = time.monotonic() - LOCKOUT_SECONDS
    recent = [t for t in _failures.get(username, []) if t > cutoff]
    _failures[username] = recent
    return recent


def check_login_allowed(username: str) -> None:
    if len(_recent_failures(username)) >= MAX_FAILED_LOGINS:
        raise HTTPException(
            429, "Too many failed logins. Try again in a few minutes."
        )


def record_failed_login(username: str) -> None:
    _recent_failures(username).append(time.monotonic())


def clear_failed_logins(username: str) -> None:
    _failures.pop(username, None)


# ---------- dependencies ----------

def _unauthorized(message: str = "Not authenticated.") -> HTTPException:
    return HTTPException(
        401, message, headers={"WWW-Authenticate": "Bearer"}
    )


def get_current_user_optional(
    token: str | None = Depends(oauth2_scheme),
    db: Session = Depends(get_db),
) -> User | None:
    if not token:
        return None
    try:
        payload = jwt.decode(
            token, settings.jwt_secret, algorithms=[ALGORITHM],
            options={"require": ["exp", "sub"]},
        )
        user = db.get(User, int(payload["sub"]))
    except (jwt.PyJWTError, ValueError):
        return None
    return user if user is not None and user.is_active else None


def _key_ok(key: str | None) -> bool:
    return bool(key) and hmac.compare_digest(
        key.encode(), settings.pipeline_api_key.encode()
    )


def require_professor(
    user: User | None = Depends(get_current_user_optional),
) -> User:
    if user is None:
        raise _unauthorized("Login required (professor).")
    return user


def require_pipeline(key: str | None = Depends(api_key_header)) -> None:
    if not _key_ok(key):
        raise _unauthorized("Valid X-API-Key required (AI pipeline).")


def require_any(
    user: User | None = Depends(get_current_user_optional),
    key: str | None = Depends(api_key_header),
) -> None:
    if user is None and not _key_ok(key):
        raise _unauthorized("Login or X-API-Key required.")
