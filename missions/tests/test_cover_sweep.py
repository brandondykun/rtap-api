from datetime import timedelta
from io import StringIO

import pytest
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from missions.cover import sweep_uncovered
from missions.lifecycle import take_off_server
from missions.models import Mission, MissionDeparture, MissionInvite, MissionMember
from subscriptions.tests.helpers import subscribe

from .conftest import client_for, make_mission, make_user, upload

pytestmark = pytest.mark.django_db


@pytest.fixture
def lapsed():
    return make_user("lapsed@example.com", subscribed=False)


def ended_mission(owner, members=()):
    mission = make_mission(owner, members=members)
    Mission.objects.filter(pk=mission.pk).update(ended_at=timezone.now(), sync_only=False)
    mission.refresh_from_db()
    return mission


def ack(user, mission):
    return client_for(user).post(f"/api/v1/departures/{mission.id}/ack/")


def test_sweep_stamps_then_removes(lapsed):
    a = make_user("a@example.com")
    mission = ended_mission(lapsed, members=[a])
    t = timezone.now()
    assert sweep_uncovered(t) == 0
    mission.refresh_from_db()
    assert mission.uncovered_since == t
    assert mission.deleted_at is None
    assert sweep_uncovered(t + timedelta(days=29)) == 0
    assert sweep_uncovered(t + timedelta(days=31)) == 1
    mission.refresh_from_db()
    assert mission.deleted_at is not None
    rows = MissionMember.objects.filter(mission=mission)
    assert {r.user_id for r in rows} == {lapsed.pk, a.pk}
    assert {(r.state, r.departure_reason) for r in rows} == {("departing", "not_covered")}
    assert all(r.departure_token and r.departed_at for r in rows)
    assert {d.reason for d in MissionDeparture.objects.filter(mission=mission)} == {"not_covered"}
    assert sweep_uncovered(t + timedelta(days=32)) == 0  # deleted missions are skipped


def test_sweep_clears_when_covered_again(lapsed):
    mission = ended_mission(lapsed)
    t = timezone.now()
    sweep_uncovered(t)
    subscribe(lapsed)
    assert sweep_uncovered() == 0
    mission.refresh_from_db()
    assert mission.uncovered_since is None
    assert mission.deleted_at is None


def test_sweep_leaves_covered():
    owner = make_user("o@example.com")
    mission = ended_mission(owner)
    assert sweep_uncovered(timezone.now() + timedelta(days=40)) == 0
    mission.refresh_from_db()
    assert mission.uncovered_since is None
    assert mission.deleted_at is None


def test_sweep_of_one_user_leaves_others(lapsed):
    other = make_user("other@example.com", subscribed=False)
    mine, theirs = ended_mission(lapsed), ended_mission(other)
    assert sweep_uncovered(user=lapsed, grace_days=0) == 1
    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert mine.deleted_at is not None
    assert theirs.uncovered_since is None and theirs.deleted_at is None


def test_take_off_server_never_hard_deletes(lapsed):
    mission = ended_mission(lapsed)  # only the owner is a member
    MissionInvite.objects.create(
        mission=mission, invited_user=make_user("i@example.com"), invited_by=lapsed
    )
    take_off_server(mission, "not_covered")
    mission.refresh_from_db()
    assert mission.deleted_at is not None
    assert not MissionInvite.objects.filter(mission=mission).exists()
    row = MissionMember.objects.get(mission=mission)
    assert (row.user_id, row.state, row.departure_reason) == (lapsed.pk, "departing", "not_covered")


def test_take_off_server_leaves_departing_rows_alone(lapsed):
    from missions.lifecycle import remove_member

    a, b = make_user("a@example.com"), make_user("b@example.com")
    mission = ended_mission(lapsed, members=[a, b])
    remove_member(mission, MissionMember.objects.get(mission=mission, user=a), force=False)
    before = MissionMember.objects.get(mission=mission, user=a)
    departure = MissionDeparture.objects.get(mission=mission, user=a)
    take_off_server(mission, "not_covered")
    row = MissionMember.objects.get(mission=mission, user=a)
    assert (row.state, row.departure_reason, row.departure_token, row.departed_at) == (
        "departing",
        "removed",
        before.departure_token,
        before.departed_at,
    )
    after = MissionDeparture.objects.get(mission=mission, user=a)
    assert (after.reason, after.token, after.at, after.keep_copy) == (
        departure.reason,
        departure.token,
        departure.at,
        departure.keep_copy,
    )
    assert MissionMember.objects.get(mission=mission, user=b).departure_reason == "not_covered"


def test_ack_keeps_row_for_copy_window(lapsed):
    a = make_user("a@example.com")
    mission = ended_mission(lapsed, members=[a])
    take_off_server(mission, "not_covered")
    assert ack(lapsed, mission).status_code == 204
    assert ack(a, mission).status_code == 204
    rows = MissionMember.objects.filter(mission=mission)
    assert {r.state for r in rows} == {"departing"}
    assert rows.count() == 2
    assert Mission.objects.filter(pk=mission.pk).exists()
    (pending,) = client_for(lapsed).get("/api/v1/departures/").json()
    assert pending["reason"] == "not_covered"
    assert pending["pending"] is True


def test_prune_drops_copy_window_rows_after_30_days(lapsed):
    a = make_user("a@example.com")
    mission = ended_mission(lapsed, members=[a])
    take_off_server(mission, "not_covered")
    call_command("prune_deleted_rows", stdout=StringIO())
    assert MissionMember.objects.filter(mission=mission).count() == 2
    assert Mission.objects.filter(pk=mission.pk).exists()
    old = timezone.now() - timedelta(days=31)
    MissionMember.objects.filter(mission=mission).update(departed_at=old)
    MissionDeparture.objects.filter(mission=mission).update(at=old)
    call_command("prune_deleted_rows", stdout=StringIO())
    assert not MissionMember.objects.filter(mission=mission).exists()
    assert not Mission.objects.filter(pk=mission.pk).exists()


def test_prune_keeps_other_departing_rows():
    owner, a = make_user("o@example.com"), make_user("a@example.com")
    make_mission(owner, members=[a])
    old = timezone.now() - timedelta(days=31)
    MissionMember.objects.filter(user=a).update(
        state="departing", departure_reason="removed", departed_at=old
    )
    call_command("prune_deleted_rows", stdout=StringIO())
    assert MissionMember.objects.filter(user=a).exists()


def keep(user, mission):
    return client_for(user).post(f"/api/v1/missions/{mission.id}/keep-on-device/")


def test_keep_on_device():
    owner, a = make_user("o@example.com"), make_user("a@example.com")
    mission = make_mission(owner, members=[a], started=False)
    assert keep(a, mission).status_code == 403
    assert keep(owner, mission).status_code == 204
    mission.refresh_from_db()
    assert mission.deleted_at is not None
    row = MissionMember.objects.get(mission=mission, user=owner)
    assert (row.state, row.departure_reason) == ("departing", "kept_on_device")
    assert ack(owner, mission).status_code == 204
    assert MissionMember.objects.filter(mission=mission, user=owner).exists()


def test_keep_on_device_refused_once_shared():
    owner = make_user("o@example.com")
    mission = make_mission(owner)
    Mission.objects.filter(pk=mission.pk).update(sync_only=False)
    response = keep(owner, mission)
    assert response.status_code == 409
    assert response.json()["code"] == "mission_shared"
    mission.refresh_from_db()
    assert mission.deleted_at is None


@override_settings(SUBSCRIPTION_TEST_GRANTS=False)
def test_dev_sweep_404_without_flag(lapsed):
    mission = ended_mission(lapsed)
    assert client_for(lapsed).post("/api/v1/missions/dev/sweep/").status_code == 404
    mission.refresh_from_db()
    assert mission.deleted_at is None


@override_settings(SUBSCRIPTION_TEST_GRANTS=True)
def test_dev_sweep_removes_now(lapsed):
    other = make_user("other@example.com", subscribed=False)
    mine, theirs = ended_mission(lapsed), ended_mission(other)
    assert client_for(lapsed).post("/api/v1/missions/dev/sweep/").status_code == 204
    mine.refresh_from_db()
    theirs.refresh_from_db()
    assert mine.deleted_at is not None
    assert MissionMember.objects.get(mission=mine).departure_reason == "not_covered"
    assert theirs.deleted_at is None


@override_settings(SUBSCRIPTION_TEST_GRANTS=True)
def test_dev_sweep_with_grace_stamps_and_removes_nothing(lapsed):
    mission = ended_mission(lapsed)
    res = client_for(lapsed).post("/api/v1/missions/dev/sweep/?grace_days=30")
    assert res.status_code == 204
    mission.refresh_from_db()
    assert mission.deleted_at is None
    assert mission.uncovered_since is not None


@override_settings(SUBSCRIPTION_TEST_GRANTS=True)
@pytest.mark.parametrize("grace", ["x", "\u00b2", "-1", "99999999"])
def test_dev_sweep_refuses_a_bad_grace(lapsed, grace):
    assert (
        client_for(lapsed).post(f"/api/v1/missions/dev/sweep/?grace_days={grace}").status_code
        == 400
    )


def test_sweep_command(lapsed):
    ended_mission(lapsed)
    out = StringIO()
    call_command("sweep_uncovered_missions", stdout=out)
    assert "0" in out.getvalue()
    assert Mission.objects.get(owner=lapsed).uncovered_since is not None


@pytest.mark.parametrize("reason", ["not_covered", "kept_on_device"])
def test_upload_after_take_off_says_why(lapsed, reason):
    mission = ended_mission(lapsed)
    take_off_server(mission, reason)
    token = MissionMember.objects.get(mission=mission, user=lapsed).departure_token
    op = {"op": "PATCH", "type": "missions", "id": str(mission.id), "data": {"name": "New"}}
    response = upload(client_for(lapsed), [op])
    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "mission_departing"
    assert (body["data"]["reason"], body["data"]["token"]) == (reason, str(token))


def unused_pass(user):
    from subscriptions.models import Subscription

    return Subscription.objects.create(
        user=user, plan="squad", kind=Subscription.Kind.OP_PASS, starts_at=timezone.now()
    )


def test_sweep_ignores_an_unused_pass(lapsed):
    """An unused Op Pass keeps edits landing but never keeps a mission on the server."""
    mission = make_mission(lapsed, started=False)
    unused_pass(lapsed)
    t = timezone.now()
    assert sweep_uncovered(t) == 0
    mission.refresh_from_db()
    assert mission.uncovered_since == t
    op = {"op": "PATCH", "type": "missions", "id": str(mission.id), "data": {"name": "Still"}}
    response = upload(client_for(lapsed), [op])
    assert response.status_code == 200
    assert response.json()["set_aside"] == []
    assert sweep_uncovered(t + timedelta(days=31)) == 1
    mission.refresh_from_db()
    assert mission.deleted_at is not None


def test_take_off_rechecks_cover_inside_the_lock(lapsed, monkeypatch):
    """A purchase that lands while the sweep runs keeps the mission on the server."""
    mission = ended_mission(lapsed)
    subscribe(lapsed)
    monkeypatch.setattr("missions.cover.is_paid_for", lambda mission, at=None: False)
    assert sweep_uncovered(grace_days=0) == 0
    mission.refresh_from_db()
    assert mission.deleted_at is None
    assert MissionMember.objects.get(mission=mission).state == "active"


def test_cover_back_clears_the_stamp_without_a_sweep(lapsed):
    started = ended_mission(lapsed)
    personal = make_mission(lapsed, started=False)
    sweep_uncovered()
    for mission in (started, personal):
        mission.refresh_from_db()
        assert mission.uncovered_since is not None
    subscribe(lapsed)
    for mission in (started, personal):
        mission.refresh_from_db()
        assert mission.uncovered_since is None


def test_sweep_goes_on_past_a_failing_mission(lapsed, monkeypatch):
    first, second = ended_mission(lapsed), ended_mission(lapsed)
    real = take_off_server
    calls = []

    def flaky(mission, reason):
        calls.append(mission.pk)
        if len(calls) == 1:
            raise RuntimeError("boom")
        return real(mission, reason)

    monkeypatch.setattr("missions.cover.take_off_server", flaky)
    assert sweep_uncovered(grace_days=0) == 1
    deleted = Mission.objects.filter(pk__in=[first.pk, second.pk], deleted_at__isnull=False)
    assert deleted.count() == 1


def test_lapsed_owner_can_still_delete(lapsed):
    mission = ended_mission(lapsed)
    sweep_uncovered()
    op = {"op": "DELETE", "type": "missions", "id": str(mission.id), "data": {}}
    response = upload(client_for(lapsed), [op])
    assert response.status_code == 200
    assert response.json()["set_aside"] == []
    assert not Mission.objects.filter(pk=mission.pk, deleted_at__isnull=True).exists()


def test_keep_on_device_refused_once_started():
    """Started counts as shared even if sync_only was never cleared."""
    owner = make_user("o@example.com")
    mission = make_mission(owner)
    assert Mission.objects.get(pk=mission.pk).sync_only is True
    response = keep(owner, mission)
    assert response.status_code == 409
    assert response.json()["code"] == "mission_shared"
    assert response.json()["detail"] == "This mission has been shared, so it stays in the cloud."
    mission.refresh_from_db()
    assert mission.deleted_at is None
