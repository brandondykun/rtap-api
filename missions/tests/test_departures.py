import uuid
from datetime import timedelta

import pytest
from django.core.management import call_command
from django.utils import timezone

from accounts.lifecycle import purge
from missions.lifecycle import delete_mission
from missions.models import MapItem, Mission, MissionDeparture, MissionInvite, MissionMember

from .conftest import client_for, leave, make_mission, make_user, upload

pytestmark = pytest.mark.django_db


def add_item(mission, created_by):
    return MapItem.objects.create(
        id=uuid.uuid4(),
        mission=mission,
        kind="point",
        geometry="{}",
        created_by=created_by,
        updated_by=created_by,
        created_at=1,
        updated_at=1,
    )


def upload_item(user, mission):
    op = {"op": "PATCH", "type": "missions", "id": str(mission.id), "data": {"name": "New"}}
    return upload(client_for(user), [op])


def ack(user, mission):
    return client_for(user).post(f"/api/v1/departures/{mission.id}/ack/")


def test_delete_mission_with_members():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(owner, members=[a, b])
    item = add_item(mission, owner.public_id)
    MissionInvite.objects.create(mission=mission, invited_user=make_user("i@x.com"), invited_by=a)
    delete_mission(mission)
    mission.refresh_from_db()
    assert mission.deleted_at is not None
    assert MapItem.objects.filter(pk=item.pk).exists()
    assert not MissionInvite.objects.filter(mission=mission).exists()
    assert not MissionMember.objects.filter(mission=mission, user=owner).exists()
    rows = MissionMember.objects.filter(mission=mission)
    assert {r.state for r in rows} == {"departing"}
    assert {r.departure_reason for r in rows} == {"mission_deleted"}
    assert all(r.departed_at for r in rows)
    assert client_for(a).get(f"/api/v1/missions/{mission.id}/members/").status_code == 404
    departures = client_for(a).get("/api/v1/departures/").json()
    assert [d["reason"] for d in departures] == ["mission_deleted"]


def test_delete_mission_alone():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    add_item(mission, owner.public_id)
    delete_mission(mission)
    assert not Mission.objects.filter(pk=mission.pk).exists()
    assert not MapItem.objects.exists()


def test_delete_mission_keeps_earlier_departure_reason():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(owner, members=[a, b])
    MissionMember.objects.filter(user=a).update(
        state="departing", departure_reason="removed", departed_at=timezone.now()
    )
    delete_mission(mission)
    assert MissionMember.objects.get(user=a).departure_reason == "removed"
    assert MissionMember.objects.get(user=b).departure_reason == "mission_deleted"


def test_delete_mission_with_only_departing_member_soft_deletes():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    MissionMember.objects.filter(user=a).update(
        state="departing", departure_reason="removed", departed_at=timezone.now()
    )
    delete_mission(mission)
    mission.refresh_from_db()
    assert mission.deleted_at is not None
    assert MissionMember.objects.filter(user=a).exists()


def test_last_ack_hard_deletes():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(owner, members=[a, b])
    add_item(mission, a.public_id)
    delete_mission(mission)
    assert ack(a, mission).status_code == 204
    assert Mission.objects.filter(pk=mission.pk).exists()
    assert ack(b, mission).status_code == 204
    assert Mission.objects.filter(pk=mission.pk).exists()  # kept for the accounts' other phones
    MissionDeparture.objects.update(at=timezone.now() - timedelta(days=31))
    call_command("prune_deleted_rows")
    assert not Mission.objects.filter(pk=mission.pk).exists()
    assert not MapItem.objects.exists()


def test_ack_is_idempotent():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    client_for(owner).post(
        f"/api/v1/missions/{mission.id}/members/{a.public_id}/remove/", {}, format="json"
    )
    assert ack(a, mission).status_code == 204
    assert ack(a, mission).status_code == 204
    assert ack(a, make_mission(owner)).status_code == 204  # never a member


def test_ack_of_active_membership_is_a_no_op():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    assert ack(a, mission).status_code == 204
    assert MissionMember.objects.get(user=a).state == "active"


def test_late_ack_after_rejoin():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    owner_client = client_for(owner)
    owner_client.post(
        f"/api/v1/missions/{mission.id}/members/{a.public_id}/remove/", {}, format="json"
    )
    invite = MissionInvite.objects.create(mission=mission, invited_user=a, invited_by=owner)
    assert client_for(a).post(f"/api/v1/invites/{invite.id}/accept/").status_code == 200
    assert ack(a, mission).status_code == 204
    row = MissionMember.objects.get(mission=mission, user=a)
    assert row.state == "active"


def test_owner_purge_ends_missions():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    alone = make_mission(owner, name="Solo")
    add_item(mission, owner.public_id)
    assert purge(owner) is True
    mission.refresh_from_db()
    assert mission.deleted_at is not None
    assert mission.owner is None
    assert MapItem.objects.filter(mission=mission).exists()
    row = MissionMember.objects.get(mission=mission)
    assert row.user_id == a.pk
    assert row.state == "departing"
    assert row.departure_reason == "mission_deleted"
    assert not Mission.objects.filter(pk=alone.pk).exists()


def test_member_purge_keeps_items():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    pid = a.public_id
    item = add_item(mission, pid)
    assert purge(a) is True
    item.refresh_from_db()
    assert item.created_by == pid
    assert not MissionMember.objects.filter(mission=mission, user_id=a.pk).exists()


def test_purge_of_last_departing_member_hard_deletes_mission():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    add_item(mission, a.public_id)
    delete_mission(mission)
    assert Mission.objects.filter(pk=mission.pk).exists()
    assert purge(a) is True
    assert not Mission.objects.filter(pk=mission.pk).exists()
    assert not MapItem.objects.exists()


def test_purge_of_one_of_two_departing_members_keeps_mission():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(owner, members=[a, b])
    item = add_item(mission, a.public_id)
    delete_mission(mission)
    assert purge(a) is True
    mission.refresh_from_db()
    assert mission.deleted_at is not None
    assert MapItem.objects.filter(pk=item.pk).exists()
    assert MissionMember.objects.get(mission=mission).user_id == b.pk


def test_member_purge_logs_departure_and_invite_cancellations():
    from missions.models import MissionEvent

    owner, a, b, c = (make_user(f"{n}@x.com") for n in "oabc")
    joined = make_mission(owner, members=[a], name="Joined")
    departed = make_mission(owner, members=[a], name="Departed")
    MissionMember.objects.filter(mission=departed, user=a).update(state="departing")
    invited = make_mission(b, name="Invited")
    to_a = MissionInvite.objects.create(mission=invited, invited_user=a, invited_by=b)
    by_a = MissionInvite.objects.create(mission=joined, invited_user=c, invited_by=a)
    pid = a.public_id
    assert purge(a) is True

    rows = list(MissionEvent.objects.order_by("id"))
    got = {(e.mission_id, e.subject, e.action, e.subject_id) for e in rows}
    assert got == {
        (joined.id, "member", "account_deleted", pid),
        (invited.id, "invite", "cancelled", str(to_a.pk)),
        (joined.id, "invite", "cancelled", str(by_a.pk)),
    }
    assert all(e.actor_public_id == pid for e in rows)
    member_event = next(e for e in rows if e.subject == "member")
    assert member_event.target_public_id == pid
    invite_targets = {e.subject_id: e.target_public_id for e in rows if e.subject == "invite"}
    assert invite_targets == {str(to_a.pk): pid, str(by_a.pk): c.public_id}


def test_owner_purge_logs_only_the_mission_deletion():
    from missions.models import MissionEvent

    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    MissionInvite.objects.create(
        mission=mission, invited_user=make_user("c@x.com"), invited_by=owner
    )
    assert purge(owner) is True
    assert [(e.subject, e.action) for e in MissionEvent.objects.filter(mission=mission)] == [
        ("mission", "deleted")
    ]


def departures(user):
    return client_for(user).get("/api/v1/departures/").json()


def test_leave_records_departure():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    assert leave(a, mission).status_code == 204
    assert MissionDeparture.objects.get(mission=mission, user=a).reason == "left"


def test_force_remove_records_departure():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    url = f"/api/v1/missions/{mission.id}/members/{a.public_id}/remove/"
    assert client_for(owner).post(url, {"force": True}, format="json").status_code == 204
    assert MissionDeparture.objects.get(mission=mission, user=a).reason == "force_removed"


def test_departures_list_includes_ended_with_pending_false():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    c = make_user("c@x.com")
    mission = make_mission(owner, members=[a, b, c])  # c keeps the mission alive after b's ack
    leave(a, mission)
    delete_mission(mission)
    (left,) = departures(a)
    assert (left["mission_id"], left["reason"], left["pending"]) == (str(mission.id), "left", False)
    assert left["mission_name"] == "Op"
    (deleted,) = departures(b)
    assert (deleted["reason"], deleted["pending"]) == ("mission_deleted", True)
    assert ack(b, mission).status_code == 204
    (deleted,) = departures(b)
    assert (deleted["reason"], deleted["pending"]) == ("mission_deleted", False)
    MissionDeparture.objects.filter(user=a).update(at=timezone.now() - timedelta(days=31))
    assert departures(a) == []


def test_removed_member_is_listed_once():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    url = f"/api/v1/missions/{mission.id}/members/{a.public_id}/remove/"
    client_for(owner).post(url, {}, format="json")
    (item,) = departures(a)
    assert (item["reason"], item["pending"]) == ("removed", True)


def test_upload_after_ack_answers_mission_departing():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    url = f"/api/v1/missions/{mission.id}/members/{a.public_id}/remove/"
    client_for(owner).post(url, {}, format="json")
    assert ack(a, mission).status_code == 204
    assert not MissionMember.objects.filter(mission=mission, user=a).exists()
    assert upload_item(a, mission).json()["code"] == "mission_departing"


def test_upload_after_leave_answers_mission_departing():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    leave(a, mission)
    response = upload_item(a, mission)
    assert response.status_code == 422
    assert response.json()["code"] == "mission_departing"


@pytest.mark.parametrize(
    ("how", "reason"),
    [("remove", "removed"), ("ack", "removed"), ("leave", "left"), ("force", "force_removed")],
)
def test_mission_departing_says_why(how, reason):
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    remove = f"/api/v1/missions/{mission.id}/members/{a.public_id}/remove/"
    token = uuid.uuid4()
    if how == "leave":
        leave(a, mission, token=token)
    else:
        client_for(owner).post(remove, {"force": how == "force"}, format="json")
    if how == "ack":
        assert ack(a, mission).status_code == 204
    body = upload_item(a, mission).json()
    assert body["code"] == "mission_departing"
    data = body["data"]
    assert (data["index"], data["reason"], data["keep_copy"]) == (0, reason, True)
    assert uuid.UUID(data["token"])
    if how == "leave":
        assert data["token"] == str(token)


def test_mission_departing_after_delete_says_mission_deleted():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    delete_mission(mission)
    body = upload_item(a, mission).json()
    assert body["data"]["reason"] == "mission_deleted"
    assert uuid.UUID(body["data"]["token"])


def make_departing_without_token(owner, a):
    """A departing member row from before tokens (backfill should prevent it)."""
    mission = make_mission(owner, members=[a])
    MissionMember.objects.filter(mission=mission, user=a).update(
        state="departing", departure_reason="removed", departure_token=None
    )
    return mission


def test_mission_departing_without_a_token_leaves_it_out():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_departing_without_token(owner, a)
    first, second = upload_item(a, mission).json(), upload_item(a, mission).json()
    assert first["code"] == second["code"] == "mission_departing"
    assert "token" not in first["data"] and "token" not in second["data"]
    assert first["data"]["reason"] == "removed"


def test_mission_departing_falls_back_to_the_departure_token():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_departing_without_token(owner, a)
    ended = MissionDeparture.objects.create(mission=mission, user=a, reason="removed")
    data = upload_item(a, mission).json()["data"]
    assert data["token"] == str(ended.token)


def test_unrelated_mission_still_forbidden():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner)
    response = upload_item(a, mission)
    assert response.json()["code"] == "forbidden_operation"


def test_rejoin_clears_the_departure_record():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    leave(a, mission)
    assert MissionDeparture.objects.filter(mission=mission, user=a).exists()
    invite = client_for(owner).post(
        f"/api/v1/missions/{mission.id}/invites/", {"public_id": a.public_id}, format="json"
    )
    assert invite.status_code == 201, invite.content
    accept = client_for(a).post(f"/api/v1/invites/{invite.json()['id']}/accept/")
    assert accept.status_code in (200, 204), accept.content
    assert not MissionDeparture.objects.filter(mission=mission, user=a).exists()
    assert departures(a) == []


def test_prune_drops_old_records():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    leave(a, mission)
    call_command("prune_deleted_rows")
    assert MissionDeparture.objects.count() == 1
    MissionDeparture.objects.update(at=timezone.now() - timedelta(days=181))
    call_command("prune_deleted_rows")
    assert MissionDeparture.objects.count() == 0


def test_last_ack_keeps_deleted_mission_for_other_phones():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    delete_mission(mission)
    assert ack(a, mission).status_code == 204
    assert Mission.objects.filter(pk=mission.pk).exists()
    response = upload_item(a, mission)
    assert response.status_code == 422
    assert response.json()["code"] == "mission_departing"
    (item,) = departures(a)
    assert (item["reason"], item["pending"]) == ("mission_deleted", False)


def test_prune_hard_deletes_deleted_mission_after_records_age():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    old = make_mission(owner, members=[a])
    fresh = make_mission(owner, members=[b])
    for mission, user in ((old, a), (fresh, b)):
        delete_mission(mission)
        ack(user, mission)
    MissionDeparture.objects.filter(mission=old).update(at=timezone.now() - timedelta(days=31))
    call_command("prune_deleted_rows")
    assert not Mission.objects.filter(pk=old.pk).exists()
    assert Mission.objects.filter(pk=fresh.pk).exists()


def test_leave_stores_token_and_keep_copy():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    token = uuid.uuid4()
    assert leave(a, mission, keep_copy=False, token=token).status_code == 204
    row = MissionDeparture.objects.get(mission=mission, user=a)
    assert (row.token, row.keep_copy) == (token, False)
    (item,) = departures(a)
    assert (item["token"], item["keep_copy"]) == (str(token), False)
    data = upload_item(a, mission).json()["data"]
    assert (data["token"], data["keep_copy"]) == (str(token), False)


@pytest.mark.parametrize(
    "body",
    [{}, {"token": str(uuid.uuid4())}, {"keep_copy": True}, {"token": "x", "keep_copy": True}],
)
def test_leave_needs_token_and_keep_copy(body):
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    url = f"/api/v1/missions/{mission.id}/leave/"
    assert client_for(a).post(url, body, format="json").status_code == 400
    assert MissionMember.objects.filter(mission=mission, user=a).exists()


def test_remove_and_delete_make_distinct_tokens():
    owner, a, b, c = (make_user(f"{n}@x.com") for n in "oabc")
    mission = make_mission(owner, members=[a, b, c])
    url = f"/api/v1/missions/{mission.id}/members/{a.public_id}/remove/"
    client_for(owner).post(url, {}, format="json")
    removed = MissionMember.objects.get(mission=mission, user=a)
    assert removed.departure_token is not None
    assert MissionDeparture.objects.get(mission=mission, user=a).token == removed.departure_token
    delete_mission(mission)
    rows = MissionMember.objects.filter(mission=mission, user__in=[b, c])
    tokens = {r.departure_token for r in rows}
    assert len(tokens) == 2 and None not in tokens
    for r in rows:
        assert MissionDeparture.objects.get(mission=mission, user=r.user).token == r.departure_token
    assert removed.departure_token not in tokens
    (item,) = departures(b)
    assert item["token"] == str(MissionMember.objects.get(mission=mission, user=b).departure_token)
    assert item["keep_copy"] is True


def test_force_remove_makes_a_token():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    url = f"/api/v1/missions/{mission.id}/members/{a.public_id}/remove/"
    client_for(owner).post(url, {"force": True}, format="json")
    assert MissionDeparture.objects.get(mission=mission, user=a).token is not None


def test_rejoin_clears_the_member_token():
    from missions.membership import join_mission

    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    url = f"/api/v1/missions/{mission.id}/members/{a.public_id}/remove/"
    client_for(owner).post(url, {}, format="json")
    join_mission(mission, a, actor=owner)
    assert MissionMember.objects.get(mission=mission, user=a).departure_token is None
    assert not MissionDeparture.objects.filter(mission=mission, user=a).exists()
