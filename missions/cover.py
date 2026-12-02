"""Missions nobody pays for come off the server.

A mission whose owner's cover lapsed (`entitlements.is_covered`) is stamped `uncovered_since`
(it syncs, so devices can warn); after the site's `uncovered_grace_days` still uncovered, it is
taken off the server (`lifecycle.take_off_server`, reason `not_covered`) and every device copies
it. Cover back before then clears the stamp. Run daily by `sweep_uncovered_missions`.
"""

from datetime import datetime, timedelta

from django.utils import timezone

from core.site_settings import get_site_settings
from subscriptions.entitlements import is_covered

from .lifecycle import take_off_server
from .models import Mission, MissionMember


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
        if is_covered(mission, at):
            if mission.uncovered_since is not None:
                Mission.objects.filter(pk=mission.pk).update(uncovered_since=None)
            continue
        if mission.uncovered_since is None:
            Mission.objects.filter(pk=mission.pk).update(uncovered_since=at)
            mission.uncovered_since = at
        if mission.uncovered_since <= cutoff:
            take_off_server(mission, MissionMember.Reason.NOT_COVERED)
            removed += 1
    return removed
