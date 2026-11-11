"""Account lifecycle: scheduled deletion, restore, purge and deactivation."""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import emails, sessions
from .models import RetiredPublicId, Session, User

logger = logging.getLogger("accounts")


def schedule_deletion(user: User) -> None:
    now = timezone.now()
    with transaction.atomic():
        user.deletion_requested_at = now
        user.deletion_due_at = now + timedelta(days=settings.ACCOUNT_DELETION_DAYS)
        user.save(update_fields=["deletion_requested_at", "deletion_due_at"])
        sessions.revoke_all(user, Session.RevokeReason.DELETION)
    emails.send_deletion_scheduled(user)


def restore(user: User) -> None:
    user.deletion_requested_at = None
    user.deletion_due_at = None
    user.save(update_fields=["deletion_requested_at", "deletion_due_at"])


def deactivate(user: User) -> None:
    with transaction.atomic():
        user.is_active = False
        user.save(update_fields=["is_active"])
        sessions.revoke_all(user, Session.RevokeReason.DEACTIVATED)


def reactivate(user: User) -> None:
    user.is_active = True
    user.save(update_fields=["is_active"])


def purge(user: User) -> None:
    """Retire the public ID, then delete the user (sessions and codes cascade)."""
    with transaction.atomic():
        RetiredPublicId.objects.get_or_create(public_id=user.public_id)
        user.delete()


def purge_due(now=None) -> int:
    now = now or timezone.now()
    count = 0
    for user in User.objects.filter(deletion_due_at__lte=now):
        purge(user)
        count += 1
    logger.info("Purged %d accounts past their deletion date.", count)
    return count
