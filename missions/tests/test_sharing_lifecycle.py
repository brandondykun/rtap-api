import uuid
from datetime import timedelta
from io import StringIO

import pytest
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone
from django.utils.dateparse import parse_datetime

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


def _start_with(user, mission, op_pass):
    return client_for(user).post(
        f"/api/v1/missions/{mission.id}/start/", {"op_pass": str(op_pass.pk)}, format="json"
    )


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


def test_start_binds_the_pass_named(free_host):
    op_pass = _give_pass(free_host)
    mission = make_mission(free_host, started=False)
    body = _start_with(free_host, mission, op_pass).json()
    op_pass.refresh_from_db()
    assert body["running"] is True
    assert op_pass.mission_id == mission.id
    assert op_pass.expires_at == op_pass.starts_at + timedelta(hours=72)
    assert body["op_pass_expires_at"] is not None


def test_a_pass_is_never_used_unless_named(free_host, host):
    op_pass = _give_pass(free_host)
    mission = make_mission(free_host, started=False)
    response = _start(free_host, mission)
    assert response.status_code == 409 and response.json()["code"] == "op_pass_needed"
    op_pass.refresh_from_db()
    assert op_pass.mission_id is None and op_pass.expires_at is None
    # Nor to top up a subscription too small for the players.
    _give_pass(host, "platoon")
    crowded = make_mission(host, members=_members(9), started=False)
    assert _start(host, crowded).json()["code"] == "op_pass_needed"


def test_a_bound_pass_never_moves(free_host):
    op_pass = _give_pass(free_host)
    first, second = make_mission(free_host, started=False), make_mission(free_host, started=False)
    _start_with(free_host, first, op_pass)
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
    platoon = _give_pass(host, "platoon")
    mission = make_mission(host, members=_members(9), started=False)  # 10 players, Squad allows 9
    body = _start_with(host, mission, platoon).json()
    platoon.refresh_from_db()
    assert platoon.mission_id == mission.id
    assert body["seats"] == 30


def test_a_spent_pass_stops_the_mission_and_another_pass_restarts_it(free_host):
    op_pass = _give_pass(free_host)
    mission = make_mission(free_host, started=False)
    _start_with(free_host, mission, op_pass)
    Subscription.objects.filter(pk=op_pass.pk).update(
        expires_at=timezone.now() - timedelta(minutes=1)
    )
    sharing.host_cover_changed(free_host.pk)
    mission.refresh_from_db()
    assert entitlements.sharing_state(mission) == entitlements.LAPSED
    response = _start(free_host, mission)
    assert response.json()["code"] == "no_entitlement"
    assert "run out" in response.json()["detail"]
    assert _start_with(free_host, mission, _give_pass(free_host)).json()["running"] is True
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
    assert isinstance(live_access._may_share(host, str(mission.id)), live_access.Allowed)
    mission.refresh_from_db()
    assert timezone.now() - mission.last_activity_at < timedelta(seconds=5)


def _stop_locations(user, mission):
    return client_for(user).post(f"/api/v1/missions/{mission.id}/stop-locations/")


def test_stop_locations_owner_only(host):
    member, stranger = make_user("member@example.com"), make_user("stranger@example.com")
    mission = make_mission(host, members=[member])
    response = _stop_locations(member, mission)
    assert response.status_code == 403
    assert response.json()["code"] == "not_mission_owner"
    assert _stop_locations(stranger, mission).status_code == 404
    mission.refresh_from_db()
    assert mission.location_stopped_at is None


@pytest.mark.parametrize("started", [True, False])
def test_stop_locations_sets_time_and_returns_it(host, started):
    mission = make_mission(host, started=started)
    before = timezone.now()
    response = _stop_locations(host, mission)
    assert response.status_code == 200
    mission.refresh_from_db()
    assert before - timedelta(milliseconds=1) < mission.location_stopped_at <= timezone.now()
    # Whole milliseconds, so an ack echoed through a JS Date still compares equal.
    assert mission.location_stopped_at.microsecond % 1000 == 0
    assert parse_datetime(response.json()["location_stopped_at"]) == mission.location_stopped_at
    # Stopping again stamps it again (the same millisecond at the earliest).
    first = mission.location_stopped_at
    assert _stop_locations(host, mission).status_code == 200
    mission.refresh_from_db()
    assert mission.location_stopped_at >= first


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
    op_pass = _give_pass(free_host)
    mission = make_mission(free_host, started=False)
    _start_with(free_host, mission, op_pass)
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
    op_pass = _give_pass(free_host)
    mission = make_mission(free_host, started=False)
    _start_with(free_host, mission, op_pass)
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


# Picking the Op Pass, adding one while running, and a pass running out with more players than
# the subscription allows.


def _add_pass(user, mission, op_pass):
    return client_for(user).post(
        f"/api/v1/missions/{mission.id}/op-pass/", {"op_pass": str(op_pass.pk)}, format="json"
    )


def _join(mission, users):
    from missions.membership import join_mission

    for user in users:
        join_mission(mission, user, actor=mission.owner)


def test_start_with_the_pass_picked_even_when_the_subscription_covers(host):
    _give_pass(host, "squad")
    platoon = _give_pass(host, "platoon")
    mission = make_mission(host, started=False)
    body = _start_with(host, mission, platoon).json()
    platoon.refresh_from_db()
    assert platoon.mission_id == mission.id
    assert body["seats"] == 30
    assert body["op_pass_plan"] == "platoon"


def test_start_refuses_a_pass_that_is_used_or_not_theirs(host, free_host):
    theirs = _give_pass(free_host, "platoon")
    mission = make_mission(host, started=False)
    response = _start_with(host, mission, theirs)
    assert response.status_code == 409 and response.json()["code"] == "op_pass_unavailable"
    used = _give_pass(host, "platoon")
    first = make_mission(host, started=False)
    _start_with(host, first, used)
    _end(host, first)
    assert _start_with(host, mission, used).json()["code"] == "op_pass_unavailable"


def test_start_refuses_a_pass_too_small_for_the_players(free_host):
    squad = _give_pass(free_host, "squad")
    mission = make_mission(free_host, members=_members(9), started=False)
    response = _start_with(free_host, mission, squad)
    assert response.status_code == 403
    assert response.json()["data"] == {"players": 10, "seats": 9}
    squad.refresh_from_db()
    assert squad.mission_id is None


def test_a_running_mission_takes_a_bigger_pass(host):
    mission = make_mission(host)
    platoon = _give_pass(host, "platoon")
    body = _add_pass(host, mission, platoon).json()
    platoon.refresh_from_db()
    assert body["seats"] == 30 and body["running"] is True
    assert platoon.mission_id == mission.id and platoon.expires_at is not None


def test_adding_a_pass_needs_it_running_bigger_and_unused(host):
    squad, platoon = _give_pass(host, "squad"), _give_pass(host, "platoon")
    mission = make_mission(host)
    response = _add_pass(host, mission, squad)
    assert response.status_code == 409
    assert response.json()["code"] == "op_pass_too_small"
    assert response.json()["data"] == {"pass_seats": 9, "seats": 9}
    stopped = make_mission(host, started=False)
    assert _add_pass(host, stopped, platoon).json()["code"] == "mission_not_running"
    other = make_user("other@example.com")
    assert _add_pass(other, mission, platoon).status_code in (403, 404)


def test_a_pass_running_out_with_more_players_than_the_subscription_stops_the_mission(host):
    platoon = _give_pass(host, "platoon")
    mission = make_mission(host, started=False)
    _start_with(host, mission, platoon)
    mission.refresh_from_db()
    # With Squad's 9 seats the subscription would carry it on; with 12 players it can't.
    _join(mission, _members(11))
    mission.refresh_from_db()
    platoon.refresh_from_db()
    assert entitlements.cover_end(mission) == platoon.expires_at
    Subscription.objects.filter(pk=platoon.pk).update(expires_at=timezone.now())
    sharing.host_cover_changed(host.pk)
    mission.refresh_from_db()
    assert sharing.sharing_status(mission)["state"] == "lapsed"
    response = _start(host, mission)
    assert response.json()["code"] == "over_seat_cap"
    assert response.json()["data"] == {"players": 12, "seats": 9}


def test_removing_players_lets_the_subscription_carry_it_again(host):
    from missions.lifecycle import remove_member

    platoon = _give_pass(host, "platoon")
    mission = make_mission(host, started=False)
    _start_with(host, mission, platoon)
    extra = _members(10)
    _join(mission, extra)
    mission.refresh_from_db()
    platoon.refresh_from_db()
    assert entitlements.cover_end(mission) == platoon.expires_at
    for user in extra[:2]:
        remove_member(mission, mission.members.get(user=user), force=True)
    mission.refresh_from_db()
    assert entitlements.cover_end(mission) > platoon.expires_at  # down to 9: the subscription
    assert mission.runs_until == mission.last_activity_at + entitlements.idle_after()


def test_a_stopped_over_cap_mission_starts_after_removing_players(host):
    from missions.lifecycle import remove_member

    platoon = _give_pass(host, "platoon")
    mission = make_mission(host, started=False)
    _start_with(host, mission, platoon)
    extra = _members(10)
    _join(mission, extra)
    Subscription.objects.filter(pk=platoon.pk).update(expires_at=timezone.now())
    sharing.host_cover_changed(host.pk)
    mission.refresh_from_db()
    for user in extra[:2]:
        remove_member(mission, mission.members.get(user=user), force=True)
    mission.refresh_from_db()
    # Removing players doesn't start it: the host does.
    assert sharing.sharing_status(mission)["state"] == "lapsed"
    assert _start(host, mission).json()["running"] is True


def test_status_says_when_the_pass_ending_stops_sharing(host, free_host):
    # Only a pass: its end stops it.
    op_pass = _give_pass(free_host, "platoon")
    mission = make_mission(free_host, started=False)
    assert _start_with(free_host, mission, op_pass).json()["op_pass_ends_sharing"] is True
    # A subscription that fits the players carries it on after the pass.
    platoon = _give_pass(host, "platoon")
    covered = make_mission(host, started=False)
    assert _start_with(host, covered, platoon).json()["op_pass_ends_sharing"] is False
    # ...until there are more players than it allows.
    _join(covered, _members(11))
    status = client_for(host).get(f"/api/v1/missions/{covered.id}/sharing/").json()
    assert status["op_pass_ends_sharing"] is True
    assert status["op_pass_plan"] == "platoon"


def test_seat_fields_follow_the_plan_and_the_pass(host):
    mission = make_mission(host, started=False)
    _start(host, mission)
    mission.refresh_from_db()
    assert (mission.plan_seats, mission.pass_seats, mission.pass_until) == (9, None, None)
    platoon = _give_pass(host, "platoon")
    _add_pass(host, mission, platoon)
    mission.refresh_from_db()
    platoon.refresh_from_db()
    assert (mission.plan_seats, mission.pass_seats, mission.pass_until) == (
        9,
        30,
        platoon.expires_at,
    )
    # An ended mission's seats still follow the host's plan: members see them.
    _end(host, mission)
    subscription = Subscription.objects.get(user=host, kind=Subscription.Kind.SUBSCRIPTION)
    subscription.plan = Subscription.Plan.COMPANY
    subscription.save()
    mission.refresh_from_db()
    assert mission.plan_seats == 120


def test_start_clears_sync_only(host):
    mission = make_mission(host, started=False)
    assert mission.sync_only is True
    sharing.start_mission(host, mission.pk)
    mission.refresh_from_db()
    assert mission.sync_only is False
    sharing.end_mission(host, mission.pk)
    mission.refresh_from_db()
    assert mission.sync_only is False


@pytest.fixture
def live_store(monkeypatch):
    import fakeredis

    from live import hooks
    from live.store import LiveStore

    store = LiveStore(fakeredis.FakeRedis(decode_responses=True))
    monkeypatch.setattr(hooks, "get_store", lambda: store)
    monkeypatch.setattr(hooks, "_close_mission_phones", lambda *args, **kwargs: None)
    monkeypatch.setattr(hooks, "_broadcast", lambda *args, **kwargs: None)
    with override_settings(LIVE_LOCATIONS_ENABLED=True):
        yield store


def _put_position(store, mission, user):
    from live.store import Position

    now = 1_700_000_000_000
    store.put(
        str(mission.id),
        user.public_id,
        "session-1",
        Position(
            lat=51.5, lon=-0.1, heading=90.0, accuracy=5.0, at=now, received_ms=now, source="live"
        ),
        now,
    )
    assert store.snapshot(str(mission.id), now)


def test_end_mission_wipes_positions(host, live_store, django_capture_on_commit_callbacks):
    mission = make_mission(host, started=False)
    _start(host, mission)
    _put_position(live_store, mission, host)
    with django_capture_on_commit_callbacks(execute=True):
        assert _end(host, mission).status_code == 200
    assert live_store.snapshot(str(mission.id), 1_700_000_000_000) == []


def test_end_idle_missions_wipes_positions(host, live_store, django_capture_on_commit_callbacks):
    mission = make_mission(host, started=False)
    _start(host, mission)
    _put_position(live_store, mission, host)
    _age(mission, hours=30)
    with django_capture_on_commit_callbacks(execute=True):
        assert sharing.end_idle_missions() == 1
    assert live_store.snapshot(str(mission.id), 1_700_000_000_000) == []
