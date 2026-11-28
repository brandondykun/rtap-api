import pytest

from missions.models import MissionMember

from .conftest import client_for, leave, make_mission, make_user

pytestmark = pytest.mark.django_db


def members_url(mission):
    return f"/api/v1/missions/{mission.id}/members/"


def remove(client, mission, public_id, **body):
    return client.post(
        f"/api/v1/missions/{mission.id}/members/{public_id}/remove/", body, format="json"
    )


def test_lists_active_members():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(owner, members=[a, b])
    MissionMember.objects.filter(user=b).update(state="departing", departure_reason="removed")
    response = client_for(a).get(members_url(mission))
    assert response.status_code == 200
    rows = response.json()
    assert [r["public_id"] for r in rows] == [owner.public_id, a.public_id]
    assert [r["is_owner"] for r in rows] == [True, False]
    assert set(rows[0]) == {"public_id", "preferred_callsign", "joined_at", "is_owner"}


def test_lists_each_member_by_their_callsign_in_that_mission():
    owner = make_user("o@x.com", callsign="HAWK")
    a = make_user("a@x.com", callsign="HAWK")
    mission = make_mission(owner, members=[a])
    member = MissionMember.objects.get(mission=mission, user=a)
    member.mission_callsign = "HAWK 2"
    member.save()
    rows = client_for(owner).get(members_url(mission)).json()
    assert [r["preferred_callsign"] for r in rows] == ["HAWK", "HAWK 2"]


def test_non_member_gets_404():
    owner, other = make_user("o@x.com"), make_user("t@x.com")
    mission = make_mission(owner)
    response = client_for(other).get(members_url(mission))
    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


def test_member_leaves():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    response = leave(a, mission)
    assert response.status_code == 204
    assert not MissionMember.objects.filter(mission=mission, user=a).exists()
    mission.refresh_from_db()
    assert mission.deleted_at is None


def test_owner_cannot_leave():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    response = leave(owner, mission)
    assert response.status_code == 400
    assert response.json()["code"] == "owner_cannot_leave"
    assert MissionMember.objects.filter(mission=mission, user=owner).exists()


def test_remove_keeps_local():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    assert remove(client_for(owner), mission, a.public_id).status_code == 204
    row = MissionMember.objects.get(mission=mission, user=a)
    assert row.state == "departing"
    assert row.departure_reason == "removed"
    assert row.departed_at is not None
    assert [m["public_id"] for m in client_for(owner).get(members_url(mission)).json()] == [
        owner.public_id
    ]
    departures = client_for(a).get("/api/v1/departures/").json()
    assert len(departures) == 1
    assert departures[0]["mission_id"] == str(mission.id)
    assert departures[0]["mission_name"] == "Op"
    assert departures[0]["reason"] == "removed"
    assert departures[0]["departed_at"]
    assert client_for(a).get(members_url(mission)).status_code == 404


def test_force_remove():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    assert remove(client_for(owner), mission, a.public_id, force=True).status_code == 204
    assert not MissionMember.objects.filter(mission=mission, user=a).exists()
    (item,) = client_for(a).get("/api/v1/departures/").json()
    assert (item["reason"], item["pending"]) == ("force_removed", False)


def test_only_owner_removes():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(owner, members=[a, b])
    response = remove(client_for(a), mission, b.public_id)
    assert response.status_code == 403
    assert response.json()["code"] == "not_mission_owner"


def test_remove_unknown_public_id():
    owner, a, b = make_user("o@x.com"), make_user("a@x.com"), make_user("b@x.com")
    mission = make_mission(owner, members=[a])
    client = client_for(owner)
    assert remove(client, mission, b.public_id).status_code == 404
    assert remove(client, mission, "nonsense").status_code == 404
    remove(client, mission, a.public_id)
    assert remove(client, mission, a.public_id).status_code == 404  # departing


def test_remove_owner_is_refused():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    response = remove(client_for(owner), mission, owner.public_id)
    assert response.status_code == 400
    assert response.json()["code"] == "owner_cannot_leave"
