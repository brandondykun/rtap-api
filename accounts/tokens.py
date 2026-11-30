"""Encode and decode the RS256 access and refresh JWTs, and encode the sync pass."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Literal

import jwt
from django.conf import settings
from django.utils import timezone

from core.exceptions import ApiError

from . import keys

if TYPE_CHECKING:
    from .models import Session

REQUIRED_CLAIMS = ["exp", "iat", "sub", "sid", "typ"]


@dataclass
class TokenPair:
    access: str
    refresh: str
    access_expires_at: datetime
    refresh_expires_at: datetime
    session: "Session"


def token_invalid() -> ApiError:
    return ApiError("token_invalid", "The token is invalid or expired.", 401)


def session_revoked() -> ApiError:
    return ApiError("session_revoked", "This session has ended. Sign in again.", 401)


def audience(typ: Literal["access", "refresh"]) -> str:
    """Access tokens carry JWT_AUDIENCE, for this API only; PowerSync accepts only the sync
    pass's JWT_SYNC_AUDIENCE (see encode_sync). Refresh tokens get an audience only this API
    uses, so no other verifier accepts one."""
    return settings.JWT_AUDIENCE if typ == "access" else f"{settings.JWT_ISSUER}/refresh"


def _encode(claims: dict, issued_at: datetime, expires_at: datetime) -> str:
    kid, key = keys.signing_key()
    payload = {
        **claims,
        "aud": audience(claims["typ"]),
        "iss": settings.JWT_ISSUER,
        "iat": issued_at,
        "exp": expires_at,
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": kid})


def encode_access(user, session: "Session") -> tuple[str, datetime]:
    now = timezone.now()
    expires_at = now + timedelta(minutes=settings.AUTH_ACCESS_TOKEN_MINUTES)
    claims = {
        "sub": str(user.id),
        "sid": str(session.id),
        "email_confirmed": user.email_confirmed,
        "typ": "access",
    }
    return _encode(claims, now, expires_at), expires_at


def encode_refresh(session: "Session") -> tuple[str, datetime]:
    now = timezone.now()
    expires_at = session.last_refreshed_at + timedelta(days=settings.AUTH_REFRESH_INACTIVITY_DAYS)
    claims = {
        "sub": str(session.user_id),
        "sid": str(session.id),
        "gen": session.generation,
        "typ": "refresh",
    }
    return _encode(claims, now, expires_at), expires_at


def encode_sync(user, cap: datetime | None) -> tuple[str, datetime]:
    """A short sync pass for PowerSync (audience JWT_SYNC_AUDIENCE), expiring no later than
    `cap` (the end of the user's subscription; None when it has no end). This API never
    decodes it."""
    kid, key = keys.signing_key()
    # Whole seconds, as the JWT carries them, so expires_at is exactly the token's exp.
    now = timezone.now().replace(microsecond=0)
    expires_at = now + timedelta(minutes=settings.SYNC_TOKEN_MINUTES)
    if cap is not None:
        expires_at = min(expires_at, cap)
    expires_at = expires_at.replace(microsecond=0)
    payload = {
        "sub": str(user.id),
        "typ": "sync",
        "iat": now,
        "exp": expires_at,
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_SYNC_AUDIENCE,
    }
    return jwt.encode(payload, key, algorithm="RS256", headers={"kid": kid}), expires_at


def _verify(token: str, key, typ: str, verify_exp: bool = True) -> dict:
    return jwt.decode(
        token,
        key,
        algorithms=["RS256"],
        audience=audience(typ),
        issuer=settings.JWT_ISSUER,
        options={"require": REQUIRED_CLAIMS, "verify_exp": verify_exp},
    )


def decode(token: str, typ: Literal["access", "refresh"]) -> dict:
    """Verify a token of the given type. Any failure is a 401 token_invalid, except an
    expired refresh token: its exp is the session's idle deadline, so that is session_revoked."""
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        key = keys.verification_keys().get(kid) if isinstance(kid, str) else None
        if key is None:
            raise token_invalid()
        try:
            claims = _verify(token, key, typ)
        except jwt.ExpiredSignatureError:
            if typ == "refresh" and _verify(token, key, typ, verify_exp=False).get("typ") == typ:
                raise session_revoked() from None
            raise
    except jwt.PyJWTError:
        raise token_invalid() from None
    if claims.get("typ") != typ:
        raise token_invalid()
    if typ == "refresh" and type(claims.get("gen")) is not int:
        raise token_invalid()
    return claims
