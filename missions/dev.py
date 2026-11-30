"""Development helpers for testing sharing without many phones or a day's wait.

Only reached through the dev endpoints (404 unless SUBSCRIPTION_TEST_GRANTS) and reset_dev_data.
"""

import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from subscriptions import entitlements

from .models import Mission, MissionMember

# Placeholder players are accounts at this domain, made only by fill_seats.
PLACEHOLDER_DOMAIN = "placeholder.invalid"


def _placeholder_members(mission: Mission):
    return mission.members.filter(user__email__endswith=f"@{PLACEHOLDER_DOMAIN}")


def make_idle(mission: Mission) -> None:
    """Move a running mission's last activity back past the idle limit."""
    if mission.started_at is None or mission.ended_at is not None:
        return
    mission.last_activity_at = timezone.now() - entitlements.idle_after() - timedelta(minutes=1)
    mission.runs_until = entitlements.compute_runs_until(mission)
    mission.save(update_fields=["last_activity_at", "runs_until"])


def fill_seats(mission: Mission, players: int) -> None:
    """Add placeholder players (or remove them) until the mission has `players` active members.
    Real members are never removed."""
    with transaction.atomic():
        current = entitlements.players(mission)
        if current > players:
            extra = _placeholder_members(mission).order_by("-joined_at")[: current - players]
            remove_placeholders(mission, [m.user_id for m in extra])
            return
        for _ in range(players - current):
            tag = uuid.uuid4().hex[:6].upper()
            user = User.objects.create_user(
                f"seat-{tag.lower()}@{PLACEHOLDER_DOMAIN}",
                None,
                email_confirmed_at=timezone.now(),
                preferred_callsign=f"SEAT{tag}",
            )
            MissionMember.objects.create(mission=mission, user=user)


def remove_placeholders(mission: Mission, user_ids=None) -> int:
    """Delete the mission's placeholder players (or just `user_ids`) and their accounts."""
    members = _placeholder_members(mission)
    if user_ids is not None:
        members = members.filter(user_id__in=user_ids)
    ids = list(members.values_list("user_id", flat=True))
    User.objects.filter(pk__in=ids).delete()
    return len(ids)


def delete_all_placeholders() -> int:
    """Every placeholder account, in any mission (reset_dev_data)."""
    count, _ = User.objects.filter(email__endswith=f"@{PLACEHOLDER_DOMAIN}").delete()
    return count
