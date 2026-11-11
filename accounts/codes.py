"""Six-digit email codes: issue, verify and rate-limit sending."""

import math
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from core.exceptions import ApiError

from .models import EmailCode

CODE_TTL = timedelta(minutes=15)
MAX_ATTEMPTS = 5
SEND_COOLDOWN = timedelta(seconds=60)
SEND_WINDOW = timedelta(hours=1)
MAX_SENDS_PER_WINDOW = 5


def _hash(user, purpose: str, code: str) -> str:
    return salted_hmac(
        "accounts.email-code", f"{purpose}:{user.pk}:{code}", algorithm="sha256"
    ).hexdigest()


def _error(code: str, detail: str) -> ApiError:
    return ApiError(code, detail, 400)


def issue_code(user, purpose: str) -> str:
    """Cancel the user's unused codes for this purpose, create a new one, return it."""
    now = timezone.now()
    code = f"{secrets.randbelow(10**6):06d}"
    with transaction.atomic():
        EmailCode.objects.filter(user=user, purpose=purpose, used_at__isnull=True).update(
            used_at=now
        )
        EmailCode.objects.create(
            user=user,
            purpose=purpose,
            code_hash=_hash(user, purpose, code),
            created_at=now,
            expires_at=now + CODE_TTL,
        )
    return code


def verify_code(user, purpose: str, code: str) -> None:
    """Consume the newest unused code if it matches, else raise an ApiError.

    Callers must not wrap this in an outer atomic block: a failure would roll back the
    attempt count.
    """
    with transaction.atomic():
        record = (
            EmailCode.objects.select_for_update()
            .filter(user=user, purpose=purpose, used_at__isnull=True)
            .order_by("-created_at")
            .first()
        )
        if record is None:
            raise _error("invalid_code", "Invalid code.")
        now = timezone.now()
        if record.attempts >= MAX_ATTEMPTS:
            raise _error("too_many_attempts", "Too many attempts. Request a new code.")
        if now >= record.expires_at:
            raise _error("code_expired", "This code has expired. Request a new one.")
        if constant_time_compare(record.code_hash, _hash(user, purpose, code)):
            record.used_at = now
            record.save(update_fields=["used_at"])
            return
        record.attempts += 1
        record.save(update_fields=["attempts"])
    if record.attempts >= MAX_ATTEMPTS:
        raise _error("too_many_attempts", "Too many attempts. Request a new code.")
    raise _error("invalid_code", "Invalid code.")


def can_send(user, purpose: str) -> int:
    """0 if a code may be sent now, otherwise the seconds to wait."""
    now = timezone.now()
    recent = list(
        EmailCode.objects.filter(
            user=user, purpose=purpose, created_at__gt=now - SEND_WINDOW
        ).order_by("created_at")
    )
    if not recent:
        return 0
    waits = [(recent[-1].created_at + SEND_COOLDOWN) - now]
    if len(recent) >= MAX_SENDS_PER_WINDOW:
        waits.append((recent[0].created_at + SEND_WINDOW) - now)
    seconds = max(w.total_seconds() for w in waits)
    return max(math.ceil(seconds), 0) if seconds > 0 else 0
