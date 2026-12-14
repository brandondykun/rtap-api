"""The inbox stamp: who is told (through sync) that their invites or join requests changed."""

from datetime import timedelta

import pytest
from django.utils import timezone

from missions.models import Inbox, Mission, MissionInvite, MissionJoinRequest

from .conftest import client_for, make_mission, make_user

pytestmark = pytest.mark.django_db


def stamped():
    """The users stamped since the last `clear()`."""
    return set(Inbox.objects.values_list("user_id", flat=True))


def clear():
    Inbox.objects.all().delete()


def setup(*, members_can_invite=False):
    owner, member, other = make_user("o@x.com"), make_user("m@x.com"), make_user("t@x.com")
    mission = make_mission(owner, members=[member])
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=members_can_invite)
    mission.refresh_from_db()
    clear()
    return owner, member, other, mission


def send_invite(by, mission, to):
    response = client_for(by).post(
        f"/api/v1/missions/{mission.id}/invites/", {"public_id": to.public_id}, format="json"
    )
    assert response.status_code == 201, response.json()
    return MissionInvite.objects.get(pk=response.json()["id"])


def send_request(user, mission):
    response = client_for(user).post(
        "/api/v1/join-requests/", {"code": mission.join_code}, format="json"
    )
    assert response.status_code == 201, response.json()
    return MissionJoinRequest.objects.get(pk=response.json()["id"])


def test_an_invite_stamps_the_invitee_and_the_owner_not_other_members():
    owner, member, other, mission = setup()
    send_invite(owner, mission, other)
    assert stamped() == {other.id, owner.id}


def test_while_members_can_invite_every_active_member_is_stamped():
    owner, member, other, mission = setup(members_can_invite=True)
    send_invite(member, mission, other)
    assert stamped() == {other.id, owner.id, member.id}


@pytest.mark.parametrize("answer", ["accept", "decline"])
def test_answering_an_invite_stamps_the_invitee_and_the_owner(answer):
    owner, member, other, mission = setup()
    invite = send_invite(owner, mission, other)
    clear()
    response = client_for(other).post(f"/api/v1/invites/{invite.id}/{answer}/")
    assert response.status_code in (200, 204), response.content
    assert {other.id, owner.id} <= stamped()


def test_cancelling_an_invite_stamps_the_invitee_and_the_owner():
    owner, member, other, mission = setup()
    invite = send_invite(owner, mission, other)
    clear()
    response = client_for(owner).delete(f"/api/v1/missions/{mission.id}/invites/{invite.id}/")
    assert response.status_code == 204
    assert stamped() == {other.id, owner.id}


def test_a_join_request_stamps_the_requester_and_the_owner():
    owner, member, other, mission = setup()
    send_request(other, mission)
    assert stamped() == {other.id, owner.id}


@pytest.mark.parametrize("verb", ["approve", "decline"])
def test_answering_a_request_stamps_the_requester_and_the_owner(verb):
    owner, member, other, mission = setup()
    join_request = send_request(other, mission)
    clear()
    response = client_for(owner).post(
        f"/api/v1/missions/{mission.id}/join-requests/{join_request.id}/{verb}/"
    )
    assert response.status_code in (200, 204), response.content
    assert {other.id, owner.id} <= stamped()


def test_cancelling_a_request_stamps_the_requester_and_the_owner():
    owner, member, other, mission = setup()
    join_request = send_request(other, mission)
    clear()
    response = client_for(other).delete(f"/api/v1/join-requests/{join_request.id}/")
    assert response.status_code == 204
    assert stamped() == {other.id, owner.id}


def test_a_later_change_moves_the_stamp_on():
    owner, member, other, mission = setup()
    send_invite(owner, mission, other)
    earlier = timezone.now() - timedelta(minutes=5)
    Inbox.objects.update(changed_at=earlier)
    invite = MissionInvite.objects.get()
    client_for(owner).delete(f"/api/v1/missions/{mission.id}/invites/{invite.id}/")
    assert Inbox.objects.get(user=other).changed_at > earlier


def test_deleting_an_account_with_invites_and_requests_stamps_nobody_and_succeeds():
    owner, member, other, mission = setup()
    send_invite(owner, mission, other)
    second = make_mission(make_user("h@x.com"), name="Op Two")
    send_request(other, second)
    clear()
    other.delete()
    assert stamped() == set()


def test_deleting_a_mission_outright_stamps_nobody_and_succeeds():
    owner, member, other, mission = setup()
    send_invite(owner, mission, other)
    clear()
    Mission.objects.filter(pk=mission.pk).delete()
    assert stamped() == set()


@pytest.mark.parametrize("on", [True, False])
def test_turning_members_can_invite_on_or_off_stamps_the_members(on):
    owner, member, other, mission = setup(members_can_invite=not on)
    response = client_for(owner).patch(
        f"/api/v1/missions/{mission.id}/settings/", {"members_can_invite": on}, format="json"
    )
    assert response.status_code == 200, response.content
    assert {owner.id, member.id} <= stamped()


def test_saving_the_switch_unchanged_stamps_nobody():
    owner, member, other, mission = setup(members_can_invite=True)
    client_for(owner).patch(
        f"/api/v1/missions/{mission.id}/settings/", {"members_can_invite": True}, format="json"
    )
    assert stamped() == set()
