import pytest

from missions.models import Mission, MissionInvite, MissionMember

from .conftest import client_for, make_mission, make_user

pytestmark = pytest.mark.django_db


def invites_url(mission):
    return f"/api/v1/missions/{mission.id}/invites/"


def invite(client, mission, public_id):
    return client.post(invites_url(mission), {"public_id": public_id}, format="json")


def code_of(response):
    return response.json()["code"]


def test_owner_can_invite_switch_off():
    owner, other = make_user("o@x.com"), make_user("t@x.com")
    mission = make_mission(owner)
    assert mission.members_can_invite is False
    assert invite(client_for(owner), mission, other.public_id).status_code == 201
    assert client_for(owner).get(invites_url(mission)).status_code == 200


def test_switch_off_refuses_member_invite():
    owner, member, other = make_user("o@x.com"), make_user("m@x.com"), make_user("t@x.com")
    mission = make_mission(owner, members=[member])
    response = invite(client_for(member), mission, other.public_id)
    assert response.status_code == 403
    assert code_of(response) == "not_allowed_to_invite"
    assert not MissionInvite.objects.exists()


def test_switch_on_member_can_invite():
    owner, member, other = make_user("o@x.com"), make_user("m@x.com"), make_user("t@x.com")
    mission = make_mission(owner, members=[member])
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    assert invite(client_for(member), mission, other.public_id).status_code == 201


def test_member_can_list_invites_only_when_allowed():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    response = client_for(member).get(invites_url(mission))
    assert response.status_code == 403
    assert code_of(response) == "not_allowed_to_invite"
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    assert client_for(member).get(invites_url(mission)).status_code == 200


def test_non_member_still_gets_404():
    owner, stranger = make_user("o@x.com"), make_user("s@x.com")
    mission = make_mission(owner)
    assert client_for(stranger).get(invites_url(mission)).status_code == 404
    assert invite(client_for(stranger), mission, owner.public_id).status_code == 404


def test_invite_without_callsign_is_callsign_required():
    owner, other = make_user("o@x.com", callsign=""), make_user("t@x.com")
    mission = make_mission(owner)
    response = invite(client_for(owner), mission, other.public_id)
    assert response.status_code == 403
    assert code_of(response) == "callsign_required"
    assert response.json()["detail"] == "Set a callsign so your team can see who you are"


def test_accept_without_callsign_is_callsign_required():
    owner, invitee = make_user("o@x.com"), make_user("t@x.com", callsign="")
    mission = make_mission(owner)
    pending = MissionInvite.objects.create(mission=mission, invited_user=invitee, invited_by=owner)
    response = client_for(invitee).post(f"/api/v1/invites/{pending.id}/accept/")
    assert response.status_code == 403
    assert code_of(response) == "callsign_required"
    assert MissionInvite.objects.filter(pk=pending.pk).exists()


def test_my_invites_listed_without_subscription():
    owner = make_user("o@x.com")
    invitee = make_user("t@x.com", subscribed=False)
    mission = make_mission(owner)
    MissionInvite.objects.create(mission=mission, invited_user=invitee, invited_by=owner)
    response = client_for(invitee).get("/api/v1/invites/")
    assert response.status_code == 200
    body = response.json()
    assert len(body) == 1
    assert body[0]["invited_by_callsign"] == "O"
    assert body[0]["invited_by"]["public_id"] == owner.public_id


def test_settings_owner_only():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    url = f"/api/v1/missions/{mission.id}/settings/"
    response = client_for(member).patch(url, {"members_can_invite": True}, format="json")
    assert response.status_code == 403
    assert code_of(response) == "not_mission_owner"
    response = client_for(owner).patch(url, {"members_can_invite": True}, format="json")
    assert response.status_code == 200
    assert response.json() == {"members_can_invite": True}
    mission.refresh_from_db()
    assert mission.members_can_invite is True
    stranger = make_user("s@x.com")
    assert (
        client_for(stranger).patch(url, {"members_can_invite": False}, format="json").status_code
        == 404
    )
    assert client_for(owner).patch(url, {}, format="json").status_code == 400


def test_join_code_visible_to_member():
    owner, member, stranger = make_user("o@x.com"), make_user("m@x.com"), make_user("s@x.com")
    mission = make_mission(owner, members=[member])
    url = f"/api/v1/missions/{mission.id}/join-code/"
    response = client_for(member).get(url)
    assert response.status_code == 200
    assert response.json() == {"code": mission.join_code}
    assert client_for(stranger).get(url).status_code == 404


def test_reset_code_owner_only_and_changes_code():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    old = mission.join_code
    url = f"/api/v1/missions/{mission.id}/join-code/reset/"
    response = client_for(member).post(url)
    assert response.status_code == 403
    assert code_of(response) == "not_mission_owner"
    response = client_for(owner).post(url)
    assert response.status_code == 200
    new = response.json()["code"]
    assert new != old
    mission.refresh_from_db()
    assert mission.join_code == new


def test_switch_off_keeps_pending_invites():
    owner, member, other = make_user("o@x.com"), make_user("m@x.com"), make_user("t@x.com")
    mission = make_mission(owner, members=[member])
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    assert invite(client_for(member), mission, other.public_id).status_code == 201
    url = f"/api/v1/missions/{mission.id}/settings/"
    assert (
        client_for(owner).patch(url, {"members_can_invite": False}, format="json").status_code
        == 200
    )
    assert MissionInvite.objects.filter(mission=mission, invited_user=other).exists()
    assert MissionMember.objects.filter(mission=mission).count() == 2
