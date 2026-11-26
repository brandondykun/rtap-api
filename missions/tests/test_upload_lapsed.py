import uuid
from datetime import timedelta

import pytest
from django.utils import timezone

from missions.models import MapItem, SetAsideOperation
from subscriptions.models import Subscription
from subscriptions.tests.helpers import subscribe

from .conftest import client_for, make_mission, make_user, upload
from .test_upload_map_data import item_data, overlay_data

pytestmark = pytest.mark.django_db

HOUR_MS = 3_600_000


def ms(dt):
    return int(dt.timestamp() * 1000)


def gap_setup():
    """A member whose subscription ran from 10 h ago to 5 h ago, and a new one from 2 h ago."""
    now = timezone.now().replace(microsecond=0)  # whole ms, so edits can sit on a boundary
    owner = make_user("owner@example.com")
    member = make_user("member@example.com", subscribed=False)
    subscribe(member, starts_at=now - timedelta(hours=10), minutes=5 * 60)
    subscribe(member, starts_at=now - timedelta(hours=2), minutes=24 * 60)
    mission = make_mission(owner, members=[member])
    return now, owner, member, mission


def test_edit_made_while_lapsed_is_set_aside():
    now, owner, member, mission = gap_setup()
    own = make_mission(member, name="Mine")
    lapsed_id, ok_id, own_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    gap = ms(now - timedelta(hours=3))
    response = upload(
        client_for(member),
        [
            {
                "op": "PUT",
                "type": "map_items",
                "id": str(lapsed_id),
                "data": item_data(mission, gap),
            },
            {
                "op": "PUT",
                "type": "map_items",
                "id": str(ok_id),
                "data": item_data(mission, ms(now - timedelta(hours=1))),
            },
            {"op": "PUT", "type": "map_items", "id": str(own_id), "data": item_data(own, gap)},
        ],
    )
    assert response.status_code == 200
    assert response.json()["set_aside"] == [{"index": 0, "reason": "edited_while_lapsed"}]
    assert not MapItem.objects.filter(pk=lapsed_id).exists()
    assert MapItem.objects.filter(pk=ok_id).exists()
    assert MapItem.objects.filter(pk=own_id).exists()
    stored = SetAsideOperation.objects.get()
    assert stored.reason == "edited_while_lapsed"
    assert stored.mission_id == mission.pk


def test_lapsed_patch_and_delete_are_set_aside():
    now, owner, member, mission = gap_setup()
    t = ms(now - timedelta(hours=1))
    item = MapItem.objects.create(
        id=uuid.uuid4(),
        mission=mission,
        kind="point",
        geometry="{}",
        sidc="1",
        name="Bridge",
        created_by="x",
        created_at=t,
        updated_at=t,
    )
    gap = ms(now - timedelta(hours=3))
    response = upload(
        client_for(member),
        [
            {
                "op": "PATCH",
                "type": "map_items",
                "id": str(item.id),
                "data": {"name": "Changed", "updated_at": gap},
            },
            {"op": "DELETE", "type": "map_items", "id": str(item.id), "data": {"updated_at": gap}},
        ],
    )
    assert response.status_code == 200
    assert [s["reason"] for s in response.json()["set_aside"]] == ["edited_while_lapsed"] * 2
    item.refresh_from_db()
    assert item.name == "Bridge"


def test_edit_at_subscription_start_applies():
    now, owner, member, mission = gap_setup()
    start = Subscription.objects.filter(user=member).order_by("-starts_at").first().starts_at
    item_id = uuid.uuid4()
    response = upload(
        client_for(member),
        [
            {
                "op": "PUT",
                "type": "map_items",
                "id": str(item_id),
                "data": item_data(mission, ms(start)),
            }
        ],
    )
    assert response.json()["set_aside"] == []
    assert MapItem.objects.filter(pk=item_id).exists()


def test_edit_at_expiry_is_set_aside():
    now, owner, member, mission = gap_setup()
    end = Subscription.objects.filter(user=member).order_by("starts_at").first().expires_at
    response = upload(
        client_for(member),
        [
            {
                "op": "PUT",
                "type": "map_items",
                "id": str(uuid.uuid4()),
                "data": item_data(mission, ms(end)),
            }
        ],
    )
    assert response.json()["set_aside"] == [{"index": 0, "reason": "edited_while_lapsed"}]


def test_owner_edit_while_lapsed_applies():
    now, owner, member, mission = gap_setup()
    own = make_mission(member, name="Mine")
    item_id = uuid.uuid4()
    response = upload(
        client_for(member),
        [
            {
                "op": "PUT",
                "type": "overlays",
                "id": str(item_id),
                "data": overlay_data(own, t=ms(now - timedelta(hours=3))),
            }
        ],
    )
    assert response.json()["set_aside"] == []


def test_new_mission_edited_while_lapsed_applies():
    now, owner, member, mission = gap_setup()
    t = ms(now - timedelta(hours=3))
    data = {"name": "New", "created_at": t, "updated_at": t}
    mission_id = uuid.uuid4()
    response = upload(
        client_for(member), [{"op": "PUT", "type": "missions", "id": str(mission_id), "data": data}]
    )
    assert response.status_code == 200
    assert response.json()["set_aside"] == []


def test_departing_still_wins_over_lapsed():
    from missions.models import MissionMember

    now, owner, member, mission = gap_setup()
    MissionMember.objects.filter(mission=mission, user=member).update(
        state=MissionMember.State.DEPARTING
    )
    response = upload(
        client_for(member),
        [
            {
                "op": "PUT",
                "type": "map_items",
                "id": str(uuid.uuid4()),
                "data": item_data(mission, ms(now - timedelta(hours=3))),
            }
        ],
    )
    assert response.status_code == 422
    assert response.json()["code"] == "mission_departing"
