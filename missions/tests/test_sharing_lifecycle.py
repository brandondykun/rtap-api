import uuid
from datetime import timedelta
from io import StringIO

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from core.models import SiteSettings
from live import access as live_access
from missions import sharing
from missions.dev import PLACEHOLDER_DOMAIN
from missions.models import Mission
from subscriptions import entitlements
from subscriptions.models import Subscription
from subscriptions.tests.helpers import subscribe

from .conftest import client_for, make_mission, make_user, upload
from .test_upload_map_data import item_data

pytestmark = pytest.mark.django_db

grants_on = override_settings(SUBSCRIPTION_TEST_GRANTS=True)


@pytest.fixture
def host():
    return make_user("host@example.com")  # a Squad subscription (9 seats)


@pytest.fixture
def free_host():
    return make_user("freehost@example.com", subscribed=False)


def _start(user, mission):
    return client_for(user).post(f"/api/v1/missions/{mission.id}/start/")


def _end(user, mission):
    return client_for(user).post(f"/api/v1/missions/{mission.id}/end/")


def _members(n):
    return [make_user(f"m{i}@example.com", subscribed=False) for i in range(n)]


def _give_pass(user, plan="squad"):
    return Subscription.objects.create(
        user=user,
        plan=plan,
        kind=Subscription.Kind.OP_PASS,
        starts_at=timezone.now(),
        expires_at=None,
    )


def _age(mission, **delta):
    """Move the mission's last activity back by `delta` (and when it runs until with it)."""
    Mission.objects.filter(pk=mission.pk).update(
        last_activity_at=timezone.now() - timedelta(**delta)
    )
    mission.refresh_from_db()
    mission.runs_until = entitlements.compute_runs_until(mission)
    mission.save(update_fields=["runs_until"])


def test_new_mission_is_not_started(host):
    mission = make_mission(host, started=False)
    assert entitlements.sharing_state(mission) == entitlements.NOT_STARTED


def test_owner_starts_a_mission(host):
    mission = make_mission(host, members=_members(2), started=False)
    response = _start(host, mission)
    assert response.status_code == 200
    body = response.json()
    assert body["state"] == "running"
    assert body["running"] is True
    assert body["players"] == 3
    assert body["seats"] == 9
    assert body["runs_until"] is not None
    mission.refresh_from_db()
    # Squad for a year (make_user): it runs until it goes idle, 24 hours on.
    assert mission.runs_until == mission.last_activity_at + timedelta(hours=24)
    assert body["op_pass_expires_at"] is None


def test_starting_a_running_mission_changes_nothing(host):
    mission = make_mission(host, started=False)
    _start(host, mission)
    first = Mission.objects.get(pk=mission.pk).started_at
    assert _start(host, mission).status_code == 200
    assert Mission.objects.get(pk=mission.pk).started_at == first


def test_only_the_owner_starts_or_ends(host):
    member, stranger = make_user("member@example.com"), make_user("stranger@example.com")
    mission = make_mission(host, members=[member], started=False)
    assert _start(member, mission).json()["code"] == "not_mission_owner"
    assert _end(member, mission).json()["code"] == "not_mission_owner"
    assert _start(stranger, mission).status_code == 404


def test_one_running_mission_per_host(host):
    first = make_mission(host, name="Alpha", started=False)
    second = make_mission(host, name="Bravo", started=False)
    _start(host, first)
    response = _start(host, second)
    assert response.status_code == 409
    body = response.json()
    assert body["code"] == "other_mission_running"
    assert body["data"] == {"mission_id": str(first.id), "name": "Alpha"}
    assert "Alpha" in body["detail"]


def test_an_ended_or_idle_mission_does_not_block_another(host):
    first, second, third = (
        make_mission(host, started=False),
        make_mission(host, started=False),
        make_mission(host, started=False),
    )
    _start(host, first)
    _end(host, first)
    assert _start(host, second).status_code == 200
    _age(second, hours=25)
    assert _start(host, third).status_code == 200


def test_start_needs_a_subscription_or_pass(free_host):
    response = _start(free_host, make_mission(free_host, started=False))
    assert response.status_code == 403
    assert response.json()["code"] == "no_entitlement"


def test_start_refuses_more_players_than_seats(host):
    mission = make_mission(host, members=_members(9), started=False)  # 10 players on Squad's 9
    response = _start(host, mission)
    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "over_seat_cap"
    assert body["data"] == {"players": 10, "seats": 9}
    assert sharing.sharing_status(Mission.objects.get(pk=mission.pk))["state"] == "not_started"


def test_tier_seats_follow_the_subscription(free_host):
    subscription = subscribe(free_host)
    subscription.plan = Subscription.Plan.PLATOON
    subscription.save()
    mission = make_mission(free_host, members=_members(9), started=False)
    assert _start(free_host, mission).json()["seats"] == 30


def test_start_binds_an_unused_pass(free_host):
    op_pass = _give_pass(free_host)
    mission = make_mission(free_host, started=False)
    body = _start(free_host, mission).json()
    op_pass.refresh_from_db()
    assert body["running"] is True
    assert op_pass.mission_id == mission.id
    assert op_pass.expires_at == op_pass.starts_at + timedelta(hours=72)
    assert body["op_pass_expires_at"] is not None


def test_a_bound_pass_never_moves(free_host):
    _give_pass(free_host)
    first, second = make_mission(free_host, started=False), make_mission(free_host, started=False)
    _start(free_host, first)
    _end(free_host, first)
    assert _start(free_host, second).json()["code"] == "no_entitlement"
    # Starting the first again reuses its pass.
    assert _start(free_host, first).json()["running"] is True


def test_a_subscription_that_covers_keeps_the_pass_unused(host):
    op_pass = _give_pass(host)
    _start(host, make_mission(host, started=False))
    op_pass.refresh_from_db()
    assert op_pass.mission_id is None
    assert op_pass.expires_at is None


def test_a_pass_tops_up_a_small_subscription(host):
    _give_pass(host, "company")
    small = _give_pass(host, "platoon")
    mission = make_mission(host, members=_members(9), started=False)  # 10 players, Squad allows 9
    body = _start(host, mission).json()
    small.refresh_from_db()
    assert small.mission_id == mission.id  # the smallest pass that fits
    assert body["seats"] == 30


def test_a_spent_pass_stops_the_mission_and_another_pass_restarts_it(free_host):
    op_pass = _give_pass(free_host)
    mission = make_mission(free_host, started=False)
    _start(free_host, mission)
    Subscription.objects.filter(pk=op_pass.pk).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    sharing.host_cover_changed(free_host.pk)
    mission.refresh_from_db()
    assert entitlements.sharing_state(mission) == entitlements.LAPSED
    response = _start(free_host, mission)
    assert response.json()["code"] == "no_entitlement"
    assert "run out" in response.json()["detail"]
    _give_pass(free_host)
    assert _start(free_host, mission).json()["running"] is True
    assert mission.op_passes.count() == 2


def test_a_lapsed_subscription_stops_the_mission(free_host):
    subscription = subscribe(free_host)
    mission = make_mission(free_host, started=False)
    _start(free_host, mission)
    subscription.expires_at = timezone.now() - timedelta(seconds=1)
    subscription.save()
    mission.refresh_from_db()
    assert entitlements.sharing_state(mission) == entitlements.LAPSED


def test_end_keeps_members_and_restart_picks_up(host):
    members = _members(2)
    mission = make_mission(host, members=members, started=False)
    _start(host, mission)
    body = _end(host, mission).json()
    assert body["state"] == "ended"
    assert body["ended_at"] is not None
    assert _end(host, mission).status_code == 200  # again: nothing changes
    body = _start(host, mission).json()
    assert body["running"] is True
    assert body["players"] == 3
    assert body["ended_at"] is None


def test_end_of_a_mission_never_started_changes_nothing(host):
    mission = make_mission(host, started=False)
    assert _end(host, mission).json()["state"] == "not_started"


def test_a_mission_goes_idle_after_24_hours(host):
    mission = make_mission(host, started=False)
    _start(host, mission)
    _age(mission, hours=23)
    assert entitlements.is_running(mission)
    _age(mission, hours=24)
    assert entitlements.sharing_state(mission) == entitlements.IDLE
    assert _start(host, mission).json()["running"] is True


def test_idle_hours_come_from_site_settings(host):
    SiteSettings(idle_end_hours=2).save()
    mission = make_mission(host, started=False)
    _start(host, mission)
    _age(mission, hours=3)
    assert entitlements.sharing_state(mission) == entitlements.IDLE


def test_activity_keeps_a_running_mission_going(host):
    mission = make_mission(host, started=False)
    _start(host, mission)
    _age(mission, hours=5)
    sharing.note_activity([mission.pk])
    mission.refresh_from_db()
    assert timezone.now() - mission.last_activity_at < timedelta(seconds=5)


def test_activity_is_written_at_most_once_an_hour(host):
    mission = make_mission(host, started=False)
    _start(host, mission)
    _age(mission, minutes=50)
    before = mission.last_activity_at
    sharing.note_activity([mission.pk])
    mission.refresh_from_db()
    assert mission.last_activity_at == before


def test_activity_does_not_revive_an_idle_or_ended_mission(host):
    idle, ended = make_mission(host, started=False), make_mission(host, started=False)
    _start(host, ended)
    _end(host, ended)
    _start(host, idle)
    _age(idle, hours=25)
    _age(ended, hours=2)
    sharing.note_activity([idle.pk, ended.pk])
    idle.refresh_from_db()
    ended.refresh_from_db()
    assert entitlements.sharing_state(idle) == entitlements.IDLE
    assert ended.last_activity_at < timezone.now() - timedelta(hours=1)


def test_an_upload_counts_as_activity(host):
    mission = make_mission(host, started=False)
    _start(host, mission)
    _age(mission, hours=5)
    operation = {
        "op": "PUT",
        "type": "map_items",
        "id": str(uuid.uuid4()),
        "data": item_data(mission),
    }
    assert upload(client_for(host), [operation]).status_code == 200
    mission.refresh_from_db()
    assert timezone.now() - mission.last_activity_at < timedelta(seconds=5)


def test_a_live_connection_counts_as_activity(host):
    mission = make_mission(host, started=False)
    _start(host, mission)
    _age(mission, hours=5)
    assert live_access._may_share(host, str(mission.id)) is None
    mission.refresh_from_db()
    assert timezone.now() - mission.last_activity_at < timedelta(seconds=5)


def test_end_idle_missions_records_when_they_went_idle(host):
    idle, running = make_mission(host, started=False), make_mission(host, started=False)
    _start(host, idle)
    _age(idle, hours=30)
    _start(host, running)
    out = StringIO()
    call_command("end_idle_missions", stdout=out)
    assert "Ended 1 idle missions." in out.getvalue()
    idle.refresh_from_db()
    running.refresh_from_db()
    assert idle.ended_at == idle.runs_until == idle.last_activity_at + timedelta(hours=24)
    assert running.ended_at is None


def test_any_member_reads_the_sharing_state(host):
    member = make_user("member@example.com", subscribed=False)
    mission = make_mission(host, members=[member], started=False)
    _start(host, mission)
    response = client_for(member).get(f"/api/v1/missions/{mission.id}/sharing/")
    assert response.status_code == 200
    assert response.json()["state"] == "running"
    stranger = make_user("stranger@example.com")
    assert client_for(stranger).get(f"/api/v1/missions/{mission.id}/sharing/").status_code == 404


def test_hours_settings_must_be_at_least_one():
    with pytest.raises(ValidationError) as exc:
        SiteSettings(idle_end_hours=0, op_pass_hours=0).full_clean()
    assert {"idle_end_hours", "op_pass_hours"} <= set(exc.value.message_dict)


def test_me_shows_where_a_pass_was_used(free_host):
    _give_pass(free_host)
    mission = make_mission(free_host, started=False)
    _start(free_host, mission)
    (op_pass,) = client_for(free_host).get("/api/v1/me/").json()["op_passes"]
    assert op_pass["mission"] == str(mission.id)
    assert op_pass["expires_at"] is not None


# Development helpers


@override_settings(SUBSCRIPTION_TEST_GRANTS=False)
def test_dev_helpers_are_404_when_switched_off(host):
    mission = make_mission(host, started=False)
    client = client_for(host)
    assert client.post(f"/api/v1/missions/{mission.id}/dev/idle/").status_code == 404
    assert (
        client.post(f"/api/v1/missions/{mission.id}/dev/seats/", {"players": 5}).status_code == 404
    )


@grants_on
def test_dev_idle_stops_a_running_mission(host):
    mission = make_mission(host, started=False)
    _start(host, mission)
    body = client_for(host).post(f"/api/v1/missions/{mission.id}/dev/idle/").json()
    assert body["state"] == "idle"


@grants_on
def test_dev_seats_fill_and_empty(host):
    real = make_user("real@example.com")
    mission = make_mission(host, members=[real], started=False)
    client = client_for(host)
    url = f"/api/v1/missions/{mission.id}/dev/seats/"
    assert client.post(url, {"players": 12}, format="json").json()["players"] == 12
    assert _start(host, mission).json()["code"] == "over_seat_cap"
    assert client.post(url, {"players": 5}, format="json").json()["players"] == 5
    assert client.post(url, {"players": 1}, format="json").json()["players"] == 2  # real stays
    client.post(url, {"players": 4}, format="json")
    assert client.delete(url).status_code == 204
    assert entitlements.players(mission) == 2
    assert not User.objects.filter(email__endswith=f"@{PLACEHOLDER_DOMAIN}").exists()


@grants_on
def test_reset_dev_data_removes_placeholders(host, settings):
    settings.DEBUG = True
    mission = make_mission(host, started=False)
    client_for(host).post(
        f"/api/v1/missions/{mission.id}/dev/seats/", {"players": 4}, format="json"
    )
    call_command("reset_dev_data", yes=True, stdout=StringIO())
    assert not User.objects.filter(email__endswith=f"@{PLACEHOLDER_DOMAIN}").exists()
    assert User.objects.filter(pk=host.pk).exists()


# When it runs until: synced, so members' phones know without asking


def test_activity_moves_runs_until_on(host):
    mission = make_mission(host, started=False)
    _start(host, mission)
    _age(mission, hours=5)
    before = mission.runs_until
    sharing.note_activity([mission.pk])
    mission.refresh_from_db()
    assert mission.runs_until > before + timedelta(hours=4)


def test_runs_until_is_capped_by_the_hosts_subscription(free_host):
    subscription = subscribe(free_host, minutes=60)
    mission = make_mission(free_host, started=False)
    _start(free_host, mission)
    mission.refresh_from_db()
    assert mission.runs_until == subscription.expires_at


def test_ending_the_subscription_brings_runs_until_forward_and_a_new_one_restarts_it(free_host):
    subscription = subscribe(free_host)
    mission = make_mission(free_host, started=False)
    _start(free_host, mission)
    subscription.expires_at = timezone.now() - timedelta(seconds=1)
    subscription.save()
    mission.refresh_from_db()
    assert mission.runs_until <= timezone.now()
    assert entitlements.sharing_state(mission) == entitlements.LAPSED

    subscribe(free_host)
    mission.refresh_from_db()
    assert entitlements.sharing_state(mission) == entitlements.RUNNING


def test_a_lifetime_grant_runs_until_idle(free_host):
    Subscription.objects.create(user=free_host, starts_at=timezone.now(), expires_at=None)
    mission = make_mission(free_host, started=False)
    _start(free_host, mission)
    mission.refresh_from_db()
    assert mission.runs_until == mission.last_activity_at + timedelta(hours=24)


def test_an_op_pass_caps_runs_until_at_its_end(free_host):
    SiteSettings(idle_end_hours=100).save()  # longer than the pass, so the pass's end comes first
    _give_pass(free_host)
    mission = make_mission(free_host, started=False)
    _start(free_host, mission)
    mission.refresh_from_db()
    assert mission.runs_until == mission.op_passes.get().expires_at


@grants_on
def test_turning_the_test_subscription_off_stops_running_missions(host):
    # A bulk end (no signals): the views bring runs_until forward themselves.
    client = client_for(host)
    client.post("/api/v1/subscriptions/test/", {"plan": "squad"}, format="json")
    Subscription.objects.filter(user=host, source=Subscription.Source.ADMIN).delete()
    mission = make_mission(host, started=False)
    _start(host, mission)
    assert client.delete("/api/v1/subscriptions/test/").status_code == 204
    mission.refresh_from_db()
    assert entitlements.sharing_state(mission) == entitlements.LAPSED
