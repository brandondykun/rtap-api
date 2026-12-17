"""What the test-setup endpoints do (design: docs/superpowers/specs, staging-test-setup)."""

import time
import uuid

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from missions import events
from missions.field_times import apply_fields
from missions.models import Mission, MissionMember
from missions.sharing import host_cover_changed, start_mission
from subscriptions.models import Subscription
from subscriptions.views import TEST_GRANT_LENGTH


def ensure_test_plan(user: User) -> None:
    """Give `user` a test Battalion subscription (source dev, 10 years) unless one is running."""
    now = timezone.now()
    if Subscription.objects.filter(
        user=user,
        kind=Subscription.Kind.SUBSCRIPTION,
        source=Subscription.Source.DEV,
        starts_at__lte=now,
        expires_at__gt=now,
    ).exists():
        return
    Subscription.objects.create(
        user=user,
        plan=Subscription.Plan.BATTALION,
        kind=Subscription.Kind.SUBSCRIPTION,
        source=Subscription.Source.DEV,
        starts_at=now,
        expires_at=now + TEST_GRANT_LENGTH,
        note="Test setup",
    )
    host_cover_changed(user.pk)


def create_mission(owner: User, name: str, *, start: bool) -> Mission:
    """A mission owned by `owner`, made the way a sync upload makes one; started if `start`."""
    now_ms = int(time.time() * 1000)
    with transaction.atomic():
        mission = Mission(
            id=uuid.uuid4(), owner=owner, created_by=owner.public_id, created_at=now_ms
        )
        written = apply_fields(mission, {"name": name, "updated_at": now_ms}, now_ms)
        mission.save(force_insert=True)
        MissionMember.objects.create(mission=mission, user=owner)
        columns = events.changed(written)
        events.record(
            mission,
            owner,
            subject=events.MISSION,
            subject_id=mission.pk,
            action=events.CREATED,
            occurred_at=now_ms,
            fields=columns,
            values=events.snapshot(mission, columns),
            subject_name=mission.name,
        )
        if start:
            ensure_test_plan(owner)
            mission = start_mission(owner, mission.pk)
    return mission
