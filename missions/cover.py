"""Missions nobody pays for come off the server.

A mission nothing pays for (`entitlements.is_paid_for`: an unused Op Pass doesn't count) is
stamped `uncovered_since` (it syncs, so devices can warn); after the site's
`uncovered_grace_days` still unpaid for, it is taken off the server (`lifecycle.take_off_server`,
reason `not_covered`, which checks again under the mission's lock) and every device copies it.
Cover back clears the stamp (here, and at once in `sharing.host_cover_changed`). Run daily by
`sweep_uncovered_missions`.
"""

import logging
from datetime import datetime, timedelta

from django.utils import timezone

from core.site_settings import get_site_settings
from subscriptions.entitlements import is_paid_for

from .lifecycle import take_off_server
from .models import Mission, MissionMember

logger = logging.getLogger(__name__)


def sweep_uncovered(at: datetime | None = None, *, user=None, grace_days: int | None = None) -> int:
    """Stamp, clear or take off every mission not deleted (only `user`'s when given). Returns
    how many were taken off. `grace_days` defaults to the site's `uncovered_grace_days`; 0 takes
    an uncovered mission off in the same call that stamps it."""
    at = at or timezone.now()
    if grace_days is None:
        grace_days = get_site_settings().uncovered_grace_days
    cutoff = at - timedelta(days=grace_days)
    missions = Mission.objects.filter(deleted_at__isnull=True).select_related("owner")
    if user is not None:
        missions = missions.filter(owner=user)
    removed = 0
    for mission in missions.iterator():
        try:
            removed += _sweep_one(mission, at, cutoff)
        except Exception:
            logger.exception("Sweeping uncovered mission %s failed", mission.pk)
    return removed


def _sweep_one(mission: Mission, at: datetime, cutoff: datetime) -> int:
    """Stamp, clear or take off one mission. 1 when it was taken off."""
    if is_paid_for(mission, at):
        if mission.uncovered_since is not None:
            Mission.objects.filter(pk=mission.pk).update(uncovered_since=None)
        return 0
    if mission.uncovered_since is None:
        Mission.objects.filter(pk=mission.pk).update(uncovered_since=at)
        mission.uncovered_since = at
    if mission.uncovered_since <= cutoff:
        return int(take_off_server(mission, MissionMember.Reason.NOT_COVERED))
    return 0
