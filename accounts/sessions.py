"""Start, rotate and end sign-in sessions."""

from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import update_last_login
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from live import hooks as live_hooks

from .models import Session
from .tokens import (
    TokenPair,
    decode,
    encode_access,
    encode_refresh,
    session_revoked,
    token_invalid,
)


def user_can_use_sessions(user) -> bool:
    return user.is_active and not user.pending_deletion


def _issue(session: Session) -> TokenPair:
    access, access_expires_at = encode_access(session.user, session)
    refresh_token, refresh_expires_at = encode_refresh(session)
    return TokenPair(
        access=access,
        refresh=refresh_token,
        access_expires_at=access_expires_at,
        refresh_expires_at=refresh_expires_at,
        session=session,
    )


def _rotate(session: Session, now, *, late_retry: bool = False) -> None:
    session.generation += 1
    session.rotated_at = now
    session.last_refreshed_at = now
    session.late_retry_used = late_retry
    session.save(update_fields=["generation", "rotated_at", "last_refreshed_at", "late_retry_used"])


def _locked(**lookup) -> Session:
    return Session.objects.select_for_update(of=("self",)).select_related("user").get(**lookup)


def start_session(user, device_label: str = "") -> TokenPair:
    now = timezone.now()
    session = Session.objects.create(
        user=user, device_label=device_label, created_at=now, last_refreshed_at=now
    )
    update_last_login(None, user)
    return _issue(session)


def refresh(refresh_token: str) -> TokenPair:
    """Rotate a refresh token. The previous token is a retry after a lost reply: within the grace
    window it gets a working pair at the same generation; later, once, it gets a new one a step on
    (a device that was offline when the reply went missing). That once is spent until the device
    refreshes with its newest token again. Any other reuse revokes the whole session: someone
    else's copy then shows up as the older key, from them or from the device."""
    claims = decode(refresh_token, "refresh")
    gen = claims["gen"]
    grace = timedelta(seconds=settings.AUTH_REFRESH_GRACE_SECONDS)
    ended = False
    with transaction.atomic():
        try:
            session = _locked(pk=claims["sid"], user_id=claims["sub"])
        except (Session.DoesNotExist, ValueError, ValidationError):
            raise token_invalid() from None
        now = timezone.now()
        if not session.is_live or not user_can_use_sessions(session.user):
            ended = True
        elif gen == session.generation:
            _rotate(session, now)
        elif (
            gen == session.generation - 1
            and session.rotated_at is not None
            and now - session.rotated_at <= grace
        ):
            pass  # A retry after a lost response: same generation, no bump.
        elif gen == session.generation - 1 and not session.late_retry_used:
            _rotate(session, now, late_retry=True)  # A late retry: once, a step on.
        else:
            revoke(session, Session.RevokeReason.REUSE_DETECTED)
            ended = True
    # Raised outside the atomic block so the reuse revocation is committed.
    if ended:
        raise session_revoked()
    return _issue(session)


def reissue(session: Session) -> TokenPair:
    """Rotate a live session and issue a new pair, e.g. after the email was confirmed."""
    with transaction.atomic():
        locked = _locked(pk=session.pk)
        if not locked.is_live or not user_can_use_sessions(locked.user):
            raise session_revoked()
        _rotate(locked, timezone.now())
    return _issue(locked)


def revoke(session: Session, reason: str) -> None:
    now = timezone.now()
    Session.objects.filter(pk=session.pk, revoked_at__isnull=True).update(
        revoked_at=now, revoke_reason=reason
    )
    if session.revoked_at is None:
        session.revoked_at = now
        session.revoke_reason = reason
    live_hooks.sessions_ended([session.pk])


def revoke_all(user, reason: str, except_session: Session | None = None) -> None:
    sessions = Session.objects.filter(user=user, revoked_at__isnull=True)
    if except_session is not None:
        sessions = sessions.exclude(pk=except_session.pk)
    live_hooks.sessions_ended(list(sessions.values_list("pk", flat=True)))
    sessions.update(revoked_at=timezone.now(), revoke_reason=reason)
