import time
import uuid
from datetime import UTC, datetime

from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.sessions import start_session
from accounts.tests.helpers import agree_to_current
from missions.models import Mission, MissionMember
from subscriptions import entitlements
from subscriptions.tests.helpers import subscribe

PASSWORD = "correct horse 42"


def make_user(email, confirmed=True, subscribed=True, callsign=None):
    """A user with a callsign (default: the part of the email before the @, upper-cased)."""
    user = User.objects.create_user(
        email,
        PASSWORD,
        email_confirmed_at=timezone.now() if confirmed else None,
        preferred_callsign=email.split("@")[0].upper() if callsign is None else callsign,
    )
    agree_to_current(user)
    if subscribed:
        # Subscribed since the epoch: edits stamped at any past time count as made while subscribed.
        subscribe(user, starts_at=datetime.fromtimestamp(0, tz=UTC), minutes=60 * 24 * 365 * 200)
    return user


def client_for(user):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {start_session(user).access}")
    return client


def make_mission(owner, *, members=(), name="Op", started=True):
    """A mission, running unless `started` is False (running also needs the owner covered:
    make_user subscribes by default)."""
    now = int(time.time() * 1000)
    at = timezone.now() if started else None
    mission = Mission.objects.create(
        id=uuid.uuid4(),
        name=name,
        owner=owner,
        created_by=owner.public_id,
        created_at=now,
        updated_at=now,
        started_at=at,
        last_activity_at=at,
    )
    if started:
        mission.runs_until = entitlements.compute_runs_until(mission, at)
        mission.save(update_fields=["runs_until"])
    MissionMember.objects.create(mission=mission, user=owner)
    for member in members:
        MissionMember.objects.create(mission=mission, user=member)
    return mission


def upload(client, operations):
    return client.post("/api/v1/sync/upload/", {"operations": operations}, format="json")


def leave(user, mission, *, keep_copy=True, token=None):
    """POST the leave with the phone's departure token and copy choice."""
    return client_for(user).post(
        f"/api/v1/missions/{mission.id}/leave/",
        {"token": str(token or uuid.uuid4()), "keep_copy": keep_copy},
        format="json",
    )
