"""How many join requests wait on each mission the user can approve (for the app's indicators)."""

import pytest
from django.utils import timezone

from missions.models import Mission, MissionJoinRequest, MissionMember

from .conftest import client_for, make_mission, make_user

pytestmark = pytest.mark.django_db

URL = "/api/v1/join-requests/waiting/"


def waiting(user):
    response = client_for(user).get(URL)
    assert response.status_code == 200, response.content
    return {row["mission_id"]: row["count"] for row in response.json()}


def ask(mission, *emails, state=MissionJoinRequest.State.PENDING):
    for email in emails:
        MissionJoinRequest.objects.create(mission=mission, user=make_user(email), state=state)


def test_the_owner_sees_each_missions_waiting_count_and_none_for_missions_with_none():
    owner = make_user("o@x.com")
    busy, quiet = make_mission(owner, name="Busy"), make_mission(owner, name="Quiet")
    ask(busy, "a@x.com", "b@x.com")
    ask(busy, "d@x.com", state=MissionJoinRequest.State.DECLINED)
    assert waiting(owner) == {str(busy.id): 2}
    assert str(quiet.id) not in waiting(owner)


def test_a_member_sees_counts_only_while_members_can_invite():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    ask(mission, "a@x.com")
    assert waiting(member) == {}
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    assert waiting(member) == {str(mission.id): 1}


def test_a_member_who_left_sees_nothing():
    owner, member = make_user("o@x.com"), make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    ask(mission, "a@x.com")
    MissionMember.objects.filter(mission=mission, user=member).update(state="departing")
    assert waiting(member) == {}


def test_a_deleted_mission_counts_for_nobody():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    ask(mission, "a@x.com")
    Mission.objects.filter(pk=mission.pk).update(deleted_at=timezone.now())
    assert waiting(owner) == {}


def test_someone_elses_mission_counts_for_nobody_else():
    owner, stranger = make_user("o@x.com"), make_user("s@x.com")
    ask(make_mission(owner), "a@x.com")
    assert waiting(stranger) == {}


def test_needs_a_confirmed_email():
    user = make_user("u@x.com", confirmed=False)
    assert client_for(user).get(URL).status_code == 403
