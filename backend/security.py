"""Authentication for the two kinds of callers.

- Professor (Flutter app): username + password -> bearer token (JWT).
- AI pipeline (same PC):   fixed service key in the X-API-Key header.

Settings come from environment variables and are read on every call, so they
can be changed without editing code (and tests can override them):

    COMPROCTOR_SECRET_KEY    signs login tokens. If unset, a random key is
                             made at startup and every login ends on restart.
    COMPROCTOR_PIPELINE_KEY  the pipeline's service key. If unset, every
                             pipeline-only endpoint answers 503.
    COMPROCTOR_TOKEN_TTL     token lifetime in seconds (default 8 hours).
"""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import (
    APIKeyHeader,
    HTTPAuthorizationCredentials,
    HTTPBearer,
)
from sqlalchemy.orm import Session

from database import get_db
from models import User

ALGORITHM = "HS256"
DEFAULT_TOKEN_TTL = 8 * 60 * 60
PBKDF2_ITERATIONS = 200_000

_fallback_secret = secrets.token_urlsafe(32)
_bearer = HTTPBearer(auto_error=False, description="Professor token from POST /auth/login")
# Declared as a security scheme so Swagger shows it in the Authorize popup
_api_key = APIKeyHeader(name="X-API-Key", auto_error=False,
                        description="AI pipeline service key (COMPROCTOR_PIPELINE_KEY)")


# ---------- settings ----------

def secret_key() -> str:
    return os.getenv("COMPROCTOR_SECRET_KEY") or _fallback_secret


def pipeline_key() -> str | None:
    return os.getenv("COMPROCTOR_PIPELINE_KEY") or None


def token_ttl() -> int:
    return int(os.getenv("COMPROCTOR_TOKEN_TTL", DEFAULT_TOKEN_TTL))


# ---------- passwords (PBKDF2-SHA256, standard library only) ----------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt, PBKDF2_ITERATIONS
    )
    return f"pbkdf2_sha256${PBKDF2_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode(), bytes.fromhex(salt_hex),
            int(iterations),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


# ---------- tokens ----------

def create_access_token(user: User) -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user.id),
        "role": user.role,
        "iat": now,
        "exp": now + timedelta(seconds=token_ttl()),
    }
    return jwt.encode(payload, secret_key(), algorithm=ALGORITHM)


def _user_from_token(token: str, db: Session) -> User | None:
    try:
        payload = jwt.decode(token, secret_key(), algorithms=[ALGORITHM])
        user_id = int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user


def user_from_token(token: str, db: Session) -> User | None:
    """Public helper for the WebSocket endpoint."""
    return _user_from_token(token, db)


def _is_pipeline(api_key: str | None) -> bool:
    expected = pipeline_key()
    return (
        expected is not None
        and api_key is not None
        and hmac.compare_digest(api_key, expected)
    )


_UNAUTHORIZED = HTTPException(
    401, "Not authenticated.", headers={"WWW-Authenticate": "Bearer"}
)


# ---------- dependencies used by the endpoints ----------

def require_professor(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    x_api_key: str | None = Depends(_api_key),
    db: Session = Depends(get_db),
) -> User:
    if creds is not None:
        user = _user_from_token(creds.credentials, db)
        if user is not None:
            return user
        raise _UNAUTHORIZED
    if _is_pipeline(x_api_key):
        raise HTTPException(403, "The AI pipeline cannot use this endpoint.")
    raise _UNAUTHORIZED


def require_pipeline(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    x_api_key: str | None = Depends(_api_key),
    db: Session = Depends(get_db),
) -> None:
    if pipeline_key() is None:
        raise HTTPException(
            503, "Pipeline key is not configured on the server "
                 "(set COMPROCTOR_PIPELINE_KEY)."
        )
    if _is_pipeline(x_api_key):
        return None
    if creds is not None and _user_from_token(creds.credentials, db):
        raise HTTPException(403, "Only the AI pipeline can use this endpoint.")
    raise _UNAUTHORIZED


def require_any(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    x_api_key: str | None = Depends(_api_key),
    db: Session = Depends(get_db),
) -> User | None:
    """Professor token or pipeline key. Returns the user, or None for the
    pipeline."""
    if _is_pipeline(x_api_key):
        return None
    if creds is not None:
        user = _user_from_token(creds.credentials, db)
        if user is not None:
            return user
    raise _UNAUTHORIZED
