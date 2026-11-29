"""Account lifecycle: scheduled deletion, restore, purge and deactivation."""

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from live import hooks as live_hooks
from missions.models import MissionMember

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


def restore(user: User) -> bool:
    """Cancel a scheduled deletion. False if the account is not pending (or no longer exists).

    A conditional UPDATE, so Postgres orders it against a concurrent purge: the row lock makes
    one wait for the other, and the loser sees the winner's result (no row, or not pending).
    Called inside an atomic block, the row stays locked until commit, so a purge can't delete
    it while the caller is still writing (e.g. starting a session).
    """
    restored = User.objects.filter(pk=user.pk, deletion_requested_at__isnull=False).update(
        deletion_requested_at=None, deletion_due_at=None
    )
    user.deletion_requested_at = None
    user.deletion_due_at = None
    return restored == 1


def deactivate(user: User) -> None:
    with transaction.atomic():
        user.is_active = False
        user.save(update_fields=["is_active"])
        sessions.revoke_all(user, Session.RevokeReason.DEACTIVATED)


def reactivate(user: User) -> None:
    user.is_active = True
    user.save(update_fields=["is_active"])


def purge(user: User, *, due_by=None) -> bool:
    """Retire the public ID, then delete the user (sessions and codes cascade).

    The row is re-read under a lock, so a stale ``user`` can't delete an account that changed
    since it was loaded. With ``due_by`` (the scheduled purge), only an account still due by
    then is deleted, so one restored in the meantime survives. Without it (admin "Delete now")
    the account is deleted whatever its deletion state. Returns False if nothing was deleted.
    """
    with transaction.atomic():
        rows = User.objects.select_for_update().filter(pk=user.pk)
        if due_by is not None:
            rows = rows.filter(deletion_due_at__lte=due_by)
        locked = rows.first()
        if locked is None:
            return False
        RetiredPublicId.objects.get_or_create(public_id=locked.public_id)
        # The delete cascades past revoke_all, so clear live positions here.
        live_hooks.sessions_ended(list(locked.sessions.values_list("pk", flat=True)))
        for mission_id in MissionMember.objects.filter(
            user=locked, state=MissionMember.State.ACTIVE
        ).values_list("mission_id", flat=True):
            live_hooks.member_left(mission_id, locked.public_id)
        locked.delete()
    return True


def purge_due(now=None) -> int:
    """Purge every account past its deletion date. A failing purge is logged and skipped."""
    now = now or timezone.now()
    count = 0
    for user in User.objects.filter(deletion_due_at__lte=now):
        try:
            if purge(user, due_by=now):
                count += 1
        except Exception:
            logger.exception("Failed to purge account %s.", user.pk)
    logger.info("Purged %d accounts past their deletion date.", count)
    return count
