"""Only the host pays: members need no subscription, and a mission is shared while it runs."""

import time
import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from django.utils import timezone

from core.models import SiteSettings
from core.site_settings import get_site_settings
from missions.models import MapItem, Mission, MissionInvite, MissionMember, SetAsideOperation
from subscriptions.entitlements import is_running
from subscriptions.models import Subscription

from .conftest import client_for, make_mission, make_user, upload
from .test_upload_map_data import item_data, overlay_data

pytestmark = pytest.mark.django_db


def ms(dt):
    return int(dt.timestamp() * 1000)


def _put_item(mission, at):
    return {
        "op": "PUT",
        "type": "map_items",
        "id": str(uuid.uuid4()),
        "data": item_data(mission, at),
    }


def _ran_and_ended():
    """A mission that ran from 10 h ago until it was ended 5 h ago, with a free member."""
    now = timezone.now().replace(microsecond=0)  # whole ms, so edits can sit on a boundary
    owner = make_user("owner@example.com")
    member = make_user("member@example.com", subscribed=False)
    mission = make_mission(owner, members=[member])
    Mission.objects.filter(pk=mission.pk).update(
        started_at=now - timedelta(hours=10),
        last_activity_at=now - timedelta(hours=5),
        ended_at=now - timedelta(hours=5),
    )
    mission.refresh_from_db()
    return now, owner, member, mission


def _new_mission_op():
    now = int(time.time() * 1000)
    return {
        "op": "PUT",
        "type": "missions",
        "id": str(uuid.uuid4()),
        "data": {"name": "Op", "created_at": now, "updated_at": now},
    }


def test_a_free_user_cannot_put_a_new_mission_on_the_server():
    """Sharing needs something to start with; the app checks first, the server enforces it."""
    user = make_user("a@x.com", subscribed=False)
    mission_op = _new_mission_op()
    item = {
        "op": "PUT",
        "type": "map_items",
        "id": str(uuid.uuid4()),
        "data": item_data(SimpleNamespace(id=mission_op["id"]), mission_op["data"]["created_at"]),
    }
    rename = {"op": "PATCH", "type": "missions", "id": mission_op["id"], "data": {"name": "B"}}
    response = upload(client_for(user), [mission_op, item, rename])
    assert response.status_code == 200
    # Every operation of the mission, set aside with the one reason: the phone keeps it.
    assert response.json()["set_aside"] == [
        {"index": i, "reason": "no_entitlement"} for i in range(3)
    ]
    assert not Mission.objects.filter(owner=user).exists()
    assert set(SetAsideOperation.objects.values_list("reason", flat=True)) == {"no_entitlement"}


def test_an_unused_op_pass_lets_a_free_user_share_a_new_mission():
    user = make_user("a@x.com", subscribed=False)
    Subscription.objects.create(
        user=user, plan="squad", kind=Subscription.Kind.OP_PASS, starts_at=timezone.now()
    )
    assert upload(client_for(user), [_new_mission_op()]).status_code == 200
    assert Mission.objects.filter(owner=user).exists()


def test_a_subscriber_shares_a_new_mission():
    user = make_user("a@x.com")
    assert upload(client_for(user), [_new_mission_op()]).status_code == 200
    assert Mission.objects.filter(owner=user).exists()


def _set_mission_limit(limit):
    site = get_site_settings()
    site.max_hosted_missions = limit
    site.save()


def test_a_host_at_the_mission_limit_cannot_put_another_on_the_server():
    """`max_hosted_missions` caps the missions one host keeps on the server, running or
    stopped; a deleted one frees a place."""
    _set_mission_limit(2)
    user = make_user("a@x.com")
    make_mission(user, started=False)
    kept = make_mission(user, started=False)
    mission_op = _new_mission_op()
    rename = {"op": "PATCH", "type": "missions", "id": mission_op["id"], "data": {"name": "B"}}
    response = upload(client_for(user), [mission_op, rename])
    assert response.status_code == 200
    assert response.json()["set_aside"] == [
        {"index": i, "reason": "mission_limit"} for i in range(2)
    ]
    assert Mission.objects.filter(owner=user).count() == 2
    # Missions joined don't count; deleting one of theirs makes room.
    make_mission(make_user("b@x.com"), members=[user])
    kept.deleted_at = timezone.now()
    kept.save()
    assert upload(client_for(user), [_new_mission_op()]).json()["set_aside"] == []
    assert Mission.objects.filter(owner=user, deleted_at__isnull=True).count() == 2


def test_a_free_user_at_the_limit_is_told_about_the_plan_first():
    _set_mission_limit(1)
    user = make_user("a@x.com", subscribed=False)
    make_mission(user, started=False)
    response = upload(client_for(user), [_new_mission_op()])
    assert response.json()["set_aside"] == [{"index": 0, "reason": "no_entitlement"}]


def test_a_covered_host_edits_their_existing_mission():
    owner = make_user("o@x.com")
    mission = make_mission(owner, started=False)
    now = int(time.time() * 1000)
    op = {
        "op": "PUT",
        "type": "missions",
        "id": str(mission.pk),
        "data": {"name": "Renamed", "created_at": now, "updated_at": now},
    }
    assert upload(client_for(owner), [op]).json()["set_aside"] == []
    mission.refresh_from_db()
    assert mission.name == "Renamed"


def _lapse(user):
    Subscription.objects.filter(user=user).update(expires_at=timezone.now() - timedelta(days=1))


def test_owner_edit_set_aside_when_not_covered():
    now, owner, member, mission = _ran_and_ended()
    _lapse(owner)
    t = ms(now - timedelta(hours=7))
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
    patch = {
        "op": "PATCH",
        "type": "map_items",
        "id": str(item.id),
        "data": {"name": "Changed", "updated_at": ms(now)},
    }
    response = upload(client_for(owner), [patch])
    assert response.status_code == 200
    assert response.json()["set_aside"] == [{"index": 0, "reason": "not_covered"}]
    item.refresh_from_db()
    assert item.name == "Bridge"
    stored = SetAsideOperation.objects.get()
    assert (stored.reason, stored.mission_id) == ("not_covered", mission.pk)


def test_owner_mission_put_set_aside_when_not_covered():
    now, owner, member, mission = _ran_and_ended()
    _lapse(owner)
    op = {
        "op": "PUT",
        "type": "missions",
        "id": str(mission.pk),
        "data": {"name": "Renamed", "created_at": ms(now), "updated_at": ms(now)},
    }
    response = upload(client_for(owner), [op])
    assert response.json()["set_aside"] == [{"index": 0, "reason": "not_covered"}]
    mission.refresh_from_db()
    assert mission.name == "Op"


def test_owner_mission_patch_and_new_rows_set_aside_when_not_covered():
    now, owner, member, mission = _ran_and_ended()
    _lapse(owner)
    rename = {"op": "PATCH", "type": "missions", "id": str(mission.pk), "data": {"name": "B"}}
    response = upload(client_for(owner), [rename, _put_item(mission, ms(now))])
    assert response.json()["set_aside"] == [
        {"index": 0, "reason": "not_covered"},
        {"index": 1, "reason": "not_covered"},
    ]
    assert not MapItem.objects.filter(mission=mission).exists()


def test_member_edit_reason_unchanged():
    now, owner, member, mission = _ran_and_ended()
    _lapse(owner)
    response = upload(client_for(member), [_put_item(mission, ms(now))])
    assert response.json()["set_aside"] == [{"index": 0, "reason": "mission_not_running"}]


def _new_mission_with_item():
    mission_op = _new_mission_op()
    item = _put_item(SimpleNamespace(id=mission_op["id"]), mission_op["data"]["created_at"])
    return [mission_op, item]


def test_a_subscribers_new_mission_and_its_rows_land():
    user = make_user("a@x.com")
    response = upload(client_for(user), _new_mission_with_item())
    assert response.json()["set_aside"] == []
    assert MapItem.objects.filter(mission__owner=user).count() == 1


def test_an_unused_pass_holders_new_mission_and_its_rows_land():
    """Start sharing with only a pass uploads the mission and its rows before /start/."""
    user = make_user("a@x.com", subscribed=False)
    Subscription.objects.create(
        user=user, plan="squad", kind=Subscription.Kind.OP_PASS, starts_at=timezone.now()
    )
    response = upload(client_for(user), _new_mission_with_item())
    assert response.json()["set_aside"] == []
    assert MapItem.objects.filter(mission__owner=user).count() == 1


def test_a_free_member_edits_a_running_mission():
    owner = make_user("o@x.com")
    member = make_user("m@x.com", subscribed=False)
    mission = make_mission(owner, members=[member])
    response = upload(client_for(member), [_put_item(mission, ms(timezone.now()))])
    assert response.json()["set_aside"] == []


def test_a_free_member_can_invite_and_a_free_user_accept():
    owner = make_user("o@x.com")
    member = make_user("m@x.com", subscribed=False)
    invitee = make_user("t@x.com", subscribed=False)
    mission = make_mission(owner, members=[member])
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    response = client_for(member).post(
        f"/api/v1/missions/{mission.id}/invites/", {"public_id": invitee.public_id}, format="json"
    )
    assert response.status_code == 201
    invite = MissionInvite.objects.get()
    assert client_for(invitee).post(f"/api/v1/invites/{invite.id}/accept/").status_code == 200
    assert MissionMember.objects.filter(mission=mission, user=invitee).exists()


def test_invites_to_a_stopped_mission_wait_until_it_runs():
    owner = make_user("o@x.com")
    invitee = make_user("t@x.com", subscribed=False)
    mission = make_mission(owner, started=False)
    response = client_for(owner).post(
        f"/api/v1/missions/{mission.id}/invites/", {"public_id": invitee.public_id}, format="json"
    )
    assert response.status_code == 201
    invite = MissionInvite.objects.get()
    response = client_for(invitee).post(f"/api/v1/invites/{invite.id}/accept/")
    assert (response.status_code, response.json()["code"]) == (409, "mission_not_running")
    assert MissionInvite.objects.filter(pk=invite.pk).exists()  # still there
    assert client_for(owner).post(f"/api/v1/missions/{mission.id}/start/").status_code == 200
    assert client_for(invitee).post(f"/api/v1/invites/{invite.id}/accept/").status_code == 200


def test_a_lapsed_host_stops_new_joins():
    owner = make_user("o@x.com", subscribed=False)
    invitee = make_user("t@x.com", subscribed=False)
    mission = make_mission(owner)
    invite = MissionInvite.objects.create(mission=mission, invited_user=invitee, invited_by=owner)
    response = client_for(invitee).post(f"/api/v1/invites/{invite.id}/accept/")
    assert response.json()["code"] == "mission_not_running"


def test_pending_invites_hold_no_seats():
    SiteSettings(squad_seats=2).save()
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    invitees = [make_user(f"t{i}@x.com", subscribed=False) for i in range(3)]
    for invitee in invitees:
        response = client_for(owner).post(
            f"/api/v1/missions/{mission.id}/invites/",
            {"public_id": invitee.public_id},
            format="json",
        )
        assert response.status_code == 201
    first, second, _ = MissionInvite.objects.order_by("created_at")
    assert client_for(invitees[0]).post(f"/api/v1/invites/{first.id}/accept/").status_code == 200
    response = client_for(invitees[1]).post(f"/api/v1/invites/{second.id}/accept/")
    assert response.status_code == 409
    assert response.json()["code"] == "mission_full"
    assert response.json()["data"] == {"players": 2, "seats": 2}


def test_a_downgrade_below_the_players_stops_the_mission_until_some_are_removed():
    from missions import sharing
    from missions.lifecycle import remove_member

    owner = make_user("o@x.com")  # Squad: 9 seats
    subscription = Subscription.objects.get(user=owner)
    subscription.plan = Subscription.Plan.PLATOON
    subscription.save()
    members = [make_user(f"m{i}@x.com", subscribed=False) for i in range(11)]
    mission = make_mission(owner, members=members)  # 12 players on Platoon's 30
    sharing.host_cover_changed(owner.pk)
    assert is_running(Mission.objects.get(pk=mission.pk))
    # Down to Squad (the subscription's signal moves the mission's runs_until): it stops.
    subscription.plan = Subscription.Plan.SQUAD
    subscription.save()
    mission.refresh_from_db()
    assert not is_running(mission)
    response = upload(client_for(members[0]), [_put_item(mission, ms(timezone.now()))])
    assert response.json()["set_aside"] == [{"index": 0, "reason": "mission_not_running"}]
    start = client_for(owner).post(f"/api/v1/missions/{mission.id}/start/")
    assert start.json()["code"] == "over_seat_cap"
    for member in members[:3]:
        remove_member(mission, mission.members.get(user=member), force=True)
    assert client_for(owner).post(f"/api/v1/missions/{mission.id}/start/").json()["running"]


def test_member_edit_after_the_mission_ended_is_set_aside():
    now, owner, member, mission = _ran_and_ended()
    late, during = ms(now - timedelta(hours=3)), ms(now - timedelta(hours=7))
    response = upload(client_for(member), [_put_item(mission, late), _put_item(mission, during)])
    assert response.status_code == 200
    assert response.json()["set_aside"] == [{"index": 0, "reason": "mission_not_running"}]
    stored = SetAsideOperation.objects.get()
    assert (stored.reason, stored.mission_id) == ("mission_not_running", mission.pk)
    assert MapItem.objects.filter(mission=mission).count() == 1


def test_edits_on_the_run_boundaries():
    now, owner, member, mission = _ran_and_ended()
    start, end = ms(mission.started_at), ms(mission.ended_at)
    response = upload(
        client_for(member),
        [_put_item(mission, start), _put_item(mission, end), _put_item(mission, end + 1)],
    )
    assert response.json()["set_aside"] == [{"index": 2, "reason": "mission_not_running"}]


def test_member_patch_and_delete_after_the_end_are_set_aside():
    now, owner, member, mission = _ran_and_ended()
    t = ms(now - timedelta(hours=7))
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
    late = ms(now - timedelta(hours=1))
    response = upload(
        client_for(member),
        [
            {
                "op": "PATCH",
                "type": "map_items",
                "id": str(item.id),
                "data": {"name": "Changed", "updated_at": late},
            },
            {"op": "DELETE", "type": "map_items", "id": str(item.id), "data": {"updated_at": late}},
        ],
    )
    assert [s["reason"] for s in response.json()["set_aside"]] == ["mission_not_running"] * 2
    item.refresh_from_db()
    assert item.name == "Bridge"


def test_the_owner_edits_a_stopped_mission():
    now, owner, member, mission = _ran_and_ended()
    operation = {
        "op": "PUT",
        "type": "overlays",
        "id": str(uuid.uuid4()),
        "data": overlay_data(mission, t=ms(now)),
    }
    assert upload(client_for(owner), [operation]).json()["set_aside"] == []


def test_departing_still_wins_over_not_running():
    now, owner, member, mission = _ran_and_ended()
    MissionMember.objects.filter(mission=mission, user=member).update(
        state=MissionMember.State.DEPARTING
    )
    response = upload(client_for(member), [_put_item(mission, ms(now))])
    assert response.status_code == 422
    assert response.json()["code"] == "mission_departing"
