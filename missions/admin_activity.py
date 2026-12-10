"""How busy the app is, for the admin dashboard's Activity row: a rough guide to when PowerSync
Cloud's plan or the servers may need to grow. Nothing new is recorded: it reads sign-in
sessions, missions and live positions the server already keeps."""

from datetime import timedelta

from django.urls import reverse
from django.utils import timezone
from redis.exceptions import RedisError

from accounts.models import Session
from core.site_settings import get_site_settings
from live.store import SILENT_MS, LiveUnavailable, get_store

from .models import Mission, MissionMember

# The app refreshes its sign-in every 15 minutes while open (and asks for a sync pass every 5),
# so a session refreshed this recently belongs to a device with the app open: one PowerSync
# Cloud client each (what its plans count).
ONLINE_WINDOW = timedelta(minutes=20)


def running_missions(now):
    """Missions running at `now` (as missions.sharing.running_mission_of counts them)."""
    return Mission.objects.filter(
        deleted_at__isnull=True,
        started_at__isnull=False,
        ended_at__isnull=True,
        runs_until__gt=now,
    )


def devices_online(now) -> int:
    return Session.objects.filter(
        revoked_at__isnull=True, last_refreshed_at__gte=now - ONLINE_WINDOW
    ).count()


def devices_active_since(since) -> int:
    return Session.objects.filter(last_refreshed_at__gte=since).count()


def sharing_locations_now(mission_ids, now) -> int | None:
    """People whose live position in a running mission is under a minute old; None when live
    locations can't be read (no Redis)."""
    now_ms = int(now.timestamp() * 1000)
    try:
        store = get_store()
        return sum(
            1
            for mission_id in mission_ids
            for shown in store.snapshot(str(mission_id), now_ms)
            if now_ms - shown.position.received_ms < SILENT_MS
        )
    except (LiveUnavailable, RedisError):
        return None


def scaling_warning(online: int, threshold: int) -> str | None:
    """What to do when the devices online reach the site setting (0 turns it off)."""
    if threshold and online >= threshold:
        return (
            f"At or over {threshold:,}: check PowerSync Cloud's usage page. Pro includes 1,000 "
            "devices at once; past that each 1,000 more costs extra, and 3,000 needs the Team "
            "plan. Also check web and live in DigitalOcean."
        )
    return None


def activity_dashboard(now=None):
    now = now or timezone.now()
    running = running_missions(now)
    mission_ids = list(running.values_list("pk", flat=True))
    players = MissionMember.objects.filter(
        mission_id__in=mission_ids, state=MissionMember.State.ACTIVE
    ).count()
    online = devices_online(now)
    sharing = sharing_locations_now(mission_ids, now)
    threshold = get_site_settings().scaling_check_devices
    sessions_url = reverse("admin:accounts_session_changelist")
    missions_url = reverse("admin:missions_mission_changelist")
    cards = [
        {
            "title": "Devices online now",
            "icon": "sensors",
            "value": f"{online:,}",
            "help": "App open in the last 20 minutes: one PowerSync client each.",
            "warning": scaling_warning(online, threshold),
            "href": sessions_url,
        },
        {
            "title": "Devices active, last 24 hours",
            "icon": "today",
            "value": f"{devices_active_since(now - timedelta(hours=24)):,}",
            "href": sessions_url,
        },
        {
            "title": "Devices active, last 7 days",
            "icon": "date_range",
            "value": f"{devices_active_since(now - timedelta(days=7)):,}",
            "href": sessions_url,
        },
        {
            "title": "Missions running now",
            "icon": "play_circle",
            "value": f"{len(mission_ids):,}",
            "help": f"{players:,} players in them",
            "href": missions_url,
        },
        {
            "title": "Sharing locations now",
            "icon": "my_location",
            "value": "-" if sharing is None else f"{sharing:,}",
            "help": "Live position in the last minute"
            if sharing is not None
            else "Live locations unavailable",
        },
    ]
    return {"activity_cards": cards, "scaling_check_devices": threshold}
