import uuid
from types import SimpleNamespace

import pytest
from django.db import IntegrityError, transaction

from core.exceptions import ApiError
from core.models import SiteSettings
from missions.access import seats_used, visible_mission_or_404
from missions.models import (
    MapItem,
    MapItemOverlay,
    Mission,
    MissionInvite,
    MissionMember,
    Overlay,
    RefusedUpload,
    SetAsideOperation,
)
from missions.permissions import CanShare

from .conftest import make_mission, make_user

pytestmark = pytest.mark.django_db


def make_item(mission, **extra):
    return MapItem.objects.create(
        id=uuid.uuid4(),
        mission=mission,
        kind="point",
        geometry="{}",
        created_by="AAAAAAAAA",
        updated_by="AAAAAAAAA",
        created_at=1,
        updated_at=1,
        **extra,
    )


def make_overlay(mission):
    return Overlay.objects.create(
        id=uuid.uuid4(),
        mission=mission,
        name="P1",
        sort_order=0,
        created_by="A",
        created_at=1,
        updated_at=1,
    )


def test_tables_use_device_names():
    names = {
        Mission: "missions",
        MapItem: "map_items",
        Overlay: "overlays",
        MapItemOverlay: "map_item_overlays",
        MissionMember: "mission_members",
        MissionInvite: "mission_invites",
        RefusedUpload: "refused_uploads",
        SetAsideOperation: "set_aside_operations",
    }
    for model, name in names.items():
        assert model._meta.db_table == name
    assert MapItem._meta.get_field("mission").column == "mission_id"


def test_unique_constraints():
    owner, other = make_user("o@example.com"), make_user("x@example.com")
    mission = make_mission(owner, members=[other])
    with pytest.raises(IntegrityError), transaction.atomic():
        MissionMember.objects.create(mission=mission, user=other)
    MissionInvite.objects.create(mission=mission, invited_user=other, invited_by=owner)
    with pytest.raises(IntegrityError), transaction.atomic():
        MissionInvite.objects.create(mission=mission, invited_user=other, invited_by=owner)
    item, overlay = make_item(mission), make_overlay(mission)
    MapItemOverlay.objects.create(
        id=uuid.uuid4(), mission=mission, map_item=item, overlay=overlay, created_at=1
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        MapItemOverlay.objects.create(
            id=uuid.uuid4(), mission=mission, map_item=item, overlay=overlay, created_at=1
        )


def test_hard_delete_cascades():
    owner, other = make_user("o@example.com"), make_user("x@example.com")
    mission = make_mission(owner)
    item, overlay = make_item(mission), make_overlay(mission)
    MapItemOverlay.objects.create(
        id=uuid.uuid4(), mission=mission, map_item=item, overlay=overlay, created_at=1
    )
    MissionInvite.objects.create(mission=mission, invited_user=other, invited_by=owner)
    mission.delete()
    for model in (MapItem, Overlay, MapItemOverlay, MissionMember, MissionInvite):
        assert not model.objects.exists()


def test_visible_mission_or_404():
    owner, member, departing, outsider = (make_user(f"{n}@example.com") for n in "abcd")
    mission = make_mission(owner, members=[member, departing])
    MissionMember.objects.filter(user=departing).update(
        state=MissionMember.State.DEPARTING, departure_reason=MissionMember.Reason.REMOVED
    )
    assert visible_mission_or_404(member, mission.id) == mission
    for who in (outsider, departing):
        with pytest.raises(ApiError) as exc:
            visible_mission_or_404(who, mission.id)
        assert exc.value.get_codes() == "not_found" and exc.value.status_code == 404
    with pytest.raises(ApiError):
        visible_mission_or_404(member, uuid.uuid4())
    from django.utils import timezone

    Mission.objects.filter(pk=mission.pk).update(deleted_at=timezone.now())
    with pytest.raises(ApiError):
        visible_mission_or_404(member, mission.id)


def test_seats_used():
    owner, member, departing, invitee = (make_user(f"{n}@example.com") for n in "abcd")
    mission = make_mission(owner, members=[member, departing])
    MissionMember.objects.filter(user=departing).update(
        state=MissionMember.State.DEPARTING, departure_reason=MissionMember.Reason.REMOVED
    )
    MissionInvite.objects.create(mission=mission, invited_user=invitee, invited_by=owner)
    assert seats_used(mission) == 4 - 1


def test_can_share_switch():
    request = SimpleNamespace(user=make_user("o@x.com"))
    assert CanShare().has_permission(request, None) is True
    SiteSettings.objects.create(pk=1, sharing_enabled=False)
    from django.core.cache import cache

    cache.clear()
    with pytest.raises(ApiError) as exc:
        CanShare().has_permission(request, None)
    assert exc.value.get_codes() == "sharing_disabled" and exc.value.status_code == 403
