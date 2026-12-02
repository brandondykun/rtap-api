import uuid

import pytest

from core.models import SiteSettings
from missions.lifecycle import delete_mission
from missions.models import (
    Mission,
    MissionDeparture,
    MissionEvent,
    MissionInvite,
    MissionJoinRequest,
    MissionMember,
)

from .conftest import client_for, make_mission, make_user

pytestmark = pytest.mark.django_db

REQUESTS = "/api/v1/join-requests/"


def request_join(user, mission_or_code):
    code = mission_or_code if isinstance(mission_or_code, str) else mission_or_code.join_code
    return client_for(user).post(REQUESTS, {"code": code}, format="json")


def answer(user, mission, join_request, verb):
    return client_for(user).post(
        f"/api/v1/missions/{mission.id}/join-requests/{join_request.id}/{verb}/"
    )


def pending_url(mission):
    return f"/api/v1/missions/{mission.id}/join-requests/"


def code_of(response):
    return response.status_code, response.json()["code"]


def test_request_to_join_creates_pending_request():
    owner, user = make_user("o@x.com"), make_user("u@x.com")
    mission = make_mission(owner, name="Alpha")
    response = request_join(user, mission)
    assert response.status_code == 201
    body = response.json()
    assert body["mission_id"] == str(mission.id)
    assert body["mission_name"] == "Alpha"
    assert body["member_count"] == 1
    assert body["state"] == "pending"
    assert set(body) == {"id", "mission_id", "mission_name", "member_count", "state", "created_at"}
    assert MissionJoinRequest.objects.get(mission=mission, user=user).state == "pending"
    event = MissionEvent.objects.get(mission=mission, subject="join_request")
    assert (event.action, event.target_public_id) == ("sent", user.public_id)


def test_unknown_code_is_join_code_invalid():
    user = make_user("u@x.com")
    assert code_of(request_join(user, "nope")) == (404, "join_code_invalid")


def test_reset_code_is_join_code_invalid():
    owner, user = make_user("o@x.com"), make_user("u@x.com")
    mission = make_mission(owner)
    old = mission.join_code
    assert (
        client_for(owner).post(f"/api/v1/missions/{mission.id}/join-code/reset/").status_code == 200
    )
    assert code_of(request_join(user, old)) == (404, "join_code_invalid")
    assert not MissionJoinRequest.objects.exists()


def test_a_typed_code_joins_in_any_case_with_its_dash_and_spaces():
    owner, user = make_user("o@x.com"), make_user("u@x.com")
    mission = make_mission(owner)
    code = mission.join_code
    typed = f" {code[:4].lower()}-{code[4:]} "
    assert request_join(user, typed).status_code == 201
    assert MissionJoinRequest.objects.get(mission=mission, user=user).state == "pending"


def test_resetting_the_code_keeps_pending_requests():
    """A reset stops new requests with the old code; those already sent still wait for an answer."""
    owner, user = make_user("o@x.com"), make_user("u@x.com")
    mission = make_mission(owner)
    assert request_join(user, mission).status_code == 201
    assert (
        client_for(owner).post(f"/api/v1/missions/{mission.id}/join-code/reset/").status_code == 200
    )
    join_request = MissionJoinRequest.objects.get(mission=mission, user=user)
    assert join_request.state == "pending"
    assert answer(owner, mission, join_request, "approve").status_code == 200


def test_deleted_mission_code_is_join_code_invalid():
    owner, user = make_user("o@x.com"), make_user("u@x.com")
    mission = make_mission(owner, members=[make_user("m@x.com")])
    delete_mission(mission)
    assert code_of(request_join(user, mission)) == (404, "join_code_invalid")


def test_request_errors():
    owner, member, user = make_user("o@x.com"), make_user("m@x.com"), make_user("u@x.com")
    mission = make_mission(owner, members=[member])
    assert code_of(request_join(member, mission)) == (400, "already_member")
    assert code_of(request_join(owner, mission)) == (400, "already_member")
    assert request_join(user, mission).status_code == 201
    assert code_of(request_join(user, mission)) == (400, "already_requested")


def test_request_needs_callsign_and_sharing_not_a_subscription():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    assert code_of(request_join(make_user("n@x.com", callsign=""), mission)) == (
        403,
        "callsign_required",
    )
    assert request_join(make_user("s@x.com", subscribed=False), mission).status_code == 201
    SiteSettings(sharing_enabled=False).save()
    late = make_user("u@x.com")
    assert code_of(request_join(late, mission)) == (403, "sharing_disabled")
    assert not MissionJoinRequest.objects.filter(user=late).exists()


def test_requests_hold_no_seats_and_approval_checks_them():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    SiteSettings(squad_seats=2).save()
    first = request_join(make_user("a@x.com", subscribed=False), mission).json()["id"]
    second = request_join(make_user("b@x.com", subscribed=False), mission).json()["id"]
    requests = {r.id: r for r in MissionJoinRequest.objects.all()}
    assert answer(owner, mission, requests[uuid.UUID(first)], "approve").status_code == 200
    response = answer(owner, mission, requests[uuid.UUID(second)], "approve")
    assert code_of(response) == (409, "mission_full")
    assert MissionJoinRequest.objects.get(pk=second).state == "pending"


def test_approval_needs_the_mission_running():
    owner = make_user("o@x.com")
    mission = make_mission(owner, started=False)
    assert request_join(make_user("a@x.com"), mission).status_code == 201
    join_request = MissionJoinRequest.objects.get()
    response = answer(owner, mission, join_request, "approve")
    assert code_of(response) == (409, "mission_not_running")


def test_request_throttled():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    SiteSettings(rate_mission_join_request="2/hour").save()
    user = make_user("u@x.com")
    assert request_join(user, "bad").status_code == 404
    assert request_join(user, "bad").status_code == 404
    assert request_join(user, mission).status_code == 429
    assert client_for(user).get(REQUESTS).status_code == 200


def test_declined_request_goes_back_to_pending():
    owner, user = make_user("o@x.com"), make_user("u@x.com")
    mission = make_mission(owner)
    declined = MissionJoinRequest.objects.create(
        mission=mission,
        user=user,
        state="declined",
        answered_by=owner,
        answered_at="2026-01-01T00:00:00Z",
    )
    response = request_join(user, mission)
    assert response.status_code == 201
    assert response.json()["id"] == str(declined.id)
    declined.refresh_from_db()
    assert (declined.state, declined.answered_by, declined.answered_at) == ("pending", None, None)
    assert MissionJoinRequest.objects.count() == 1


def test_my_requests_lists_pending_and_declined_on_live_missions():
    owner, me, other = make_user("o@x.com"), make_user("me@x.com"), make_user("t@x.com")
    one, two = make_mission(owner, name="One"), make_mission(owner, name="Two")
    gone = make_mission(owner, name="Gone", members=[other])
    mine_pending = MissionJoinRequest.objects.create(mission=one, user=me)
    mine_declined = MissionJoinRequest.objects.create(mission=two, user=me, state="declined")
    MissionJoinRequest.objects.create(mission=gone, user=me)
    MissionJoinRequest.objects.create(mission=one, user=other)
    delete_mission(gone)  # soft deletes (has a member besides the owner)
    MissionJoinRequest.objects.create(mission=gone, user=me)  # as if one slipped through
    response = client_for(me).get(REQUESTS)
    assert response.status_code == 200
    assert {row["id"] for row in response.json()} == {str(mine_pending.id), str(mine_declined.id)}


def test_cancel_pending_and_dismiss_declined():
    owner, me = make_user("o@x.com"), make_user("me@x.com")
    one, two = make_mission(owner), make_mission(owner)
    pending = MissionJoinRequest.objects.create(mission=one, user=me)
    declined = MissionJoinRequest.objects.create(mission=two, user=me, state="declined")
    client = client_for(me)
    assert client.delete(f"{REQUESTS}{pending.id}/").status_code == 204
    assert client.delete(f"{REQUESTS}{declined.id}/").status_code == 204
    assert not MissionJoinRequest.objects.exists()
    event = MissionEvent.objects.get(mission=one, subject="join_request", action="cancelled")
    assert event.target_public_id == me.public_id
    assert not MissionEvent.objects.filter(mission=two, subject="join_request").exists()
    assert client.delete(f"{REQUESTS}{pending.id}/").status_code == 404


def test_cannot_cancel_someone_elses_request():
    owner, me, other = make_user("o@x.com"), make_user("me@x.com"), make_user("t@x.com")
    mission = make_mission(owner)
    theirs = MissionJoinRequest.objects.create(mission=mission, user=other)
    assert client_for(me).delete(f"{REQUESTS}{theirs.id}/").status_code == 404
    assert MissionJoinRequest.objects.filter(pk=theirs.pk).exists()


def test_approvers_list_pending_oldest_first():
    owner, member, a, b = (make_user(f"{n}@x.com") for n in ("o", "m", "a", "b"))
    mission = make_mission(owner, members=[member])
    first = MissionJoinRequest.objects.create(mission=mission, user=a)
    second = MissionJoinRequest.objects.create(mission=mission, user=b)
    MissionJoinRequest.objects.create(mission=mission, user=make_user("d@x.com"), state="declined")
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    for who in (owner, member):
        response = client_for(who).get(pending_url(mission))
        assert response.status_code == 200
        rows = response.json()
        assert [row["id"] for row in rows] == [str(first.id), str(second.id)]
        assert set(rows[0]) == {
            "id",
            "public_id",
            "callsign",
            "first_name",
            "last_name",
            "rank",
            "created_at",
        }
        assert (rows[0]["public_id"], rows[0]["callsign"]) == (a.public_id, "A")


def test_approvers_see_requester_name_and_rank():
    owner, user = make_user("o@x.com"), make_user("u@x.com")
    user.first_name, user.last_name, user.rank = "Jane", "Doe", "CPL"
    user.save()
    mission = make_mission(owner)
    assert request_join(user, mission).status_code == 201
    rows = client_for(owner).get(pending_url(mission)).json()
    assert [(r["first_name"], r["last_name"], r["rank"]) for r in rows] == [("Jane", "Doe", "CPL")]


def test_requests_hidden_from_member_when_switch_off():
    owner, member, a = make_user("o@x.com"), make_user("m@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[member])
    join_request = MissionJoinRequest.objects.create(mission=mission, user=a)
    client = client_for(member)
    assert code_of(client.get(pending_url(mission))) == (403, "not_allowed_to_invite")
    assert code_of(answer(member, mission, join_request, "approve")) == (
        403,
        "not_allowed_to_invite",
    )
    assert code_of(answer(member, mission, join_request, "decline")) == (
        403,
        "not_allowed_to_invite",
    )
    assert client_for(owner).get(pending_url(mission)).status_code == 200


def test_non_member_sees_404_for_approver_endpoints():
    owner, a, outsider = make_user("o@x.com"), make_user("a@x.com"), make_user("x@x.com")
    mission = make_mission(owner)
    join_request = MissionJoinRequest.objects.create(mission=mission, user=a)
    assert client_for(outsider).get(pending_url(mission)).status_code == 404
    assert answer(outsider, mission, join_request, "approve").status_code == 404
    assert answer(outsider, mission, join_request, "decline").status_code == 404


def test_approve_makes_member_and_deletes_request():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner)
    join_request = MissionJoinRequest.objects.create(mission=mission, user=a)
    response = answer(owner, mission, join_request, "approve")
    assert response.status_code == 200
    assert response.json() == {"mission_id": str(mission.id)}
    member = MissionMember.objects.get(mission=mission, user=a)
    assert (member.state, member.public_id, member.callsign) == ("active", a.public_id, "A")
    assert not MissionJoinRequest.objects.exists()
    actions = set(MissionEvent.objects.filter(mission=mission).values_list("subject", "action"))
    assert ("join_request", "accepted") in actions
    assert ("member", "joined") in actions


def test_member_approves_when_switch_on():
    owner, member, a = make_user("o@x.com"), make_user("m@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[member])
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    join_request = MissionJoinRequest.objects.create(mission=mission, user=a)
    assert answer(member, mission, join_request, "approve").status_code == 200
    assert MissionMember.objects.filter(mission=mission, user=a, state="active").exists()


def test_approve_needs_callsign_and_sharing():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner)
    join_request = MissionJoinRequest.objects.create(mission=mission, user=a)
    owner.preferred_callsign = ""
    owner.save()
    assert code_of(answer(owner, mission, join_request, "approve")) == (403, "callsign_required")
    owner.preferred_callsign = "BOSS"
    owner.save()
    SiteSettings(sharing_enabled=False).save()
    assert code_of(answer(owner, mission, join_request, "approve")) == (403, "sharing_disabled")
    assert MissionJoinRequest.objects.filter(pk=join_request.pk).exists()


def test_approve_deletes_pending_invite():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner)
    MissionInvite.objects.create(mission=mission, invited_user=a, invited_by=owner)
    join_request = MissionJoinRequest.objects.create(mission=mission, user=a)
    assert answer(owner, mission, join_request, "approve").status_code == 200
    assert not MissionInvite.objects.exists()


def test_approve_unknown_or_declined_request_is_404():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner)
    declined = MissionJoinRequest.objects.create(mission=mission, user=a, state="declined")
    assert answer(owner, mission, declined, "approve").status_code == 404
    other_mission = make_mission(owner)
    elsewhere = MissionJoinRequest.objects.create(mission=other_mission, user=a)
    assert answer(owner, mission, elsewhere, "approve").status_code == 404
    assert not MissionMember.objects.filter(user=a).exists()


def test_decline_marks_request_declined():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner)
    join_request = MissionJoinRequest.objects.create(mission=mission, user=a)
    assert answer(owner, mission, join_request, "decline").status_code == 204
    join_request.refresh_from_db()
    assert join_request.state == "declined"
    assert join_request.answered_by == owner
    assert join_request.answered_at is not None
    assert not MissionMember.objects.filter(user=a).exists()
    assert MissionEvent.objects.filter(subject="join_request", action="declined").count() == 1
    assert answer(owner, mission, join_request, "decline").status_code == 404
    mine = client_for(a).get(REQUESTS).json()
    assert [row["state"] for row in mine] == ["declined"]


def test_accept_invite_deletes_my_request():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner)
    invite = MissionInvite.objects.create(mission=mission, invited_user=a, invited_by=owner)
    MissionJoinRequest.objects.create(mission=mission, user=a)
    response = client_for(a).post(f"/api/v1/invites/{invite.id}/accept/")
    assert response.status_code == 200
    assert not MissionJoinRequest.objects.exists()
    assert MissionMember.objects.filter(mission=mission, user=a, state="active").exists()


def test_departing_user_can_request_and_is_reactivated():
    owner, a = make_user("o@x.com"), make_user("a@x.com")
    mission = make_mission(owner, members=[a])
    from missions.lifecycle import remove_member

    remove_member(mission, MissionMember.objects.get(mission=mission, user=a), force=False)
    assert MissionDeparture.objects.get(mission=mission, user=a).reason == "removed"
    assert request_join(a, mission).status_code == 201
    join_request = MissionJoinRequest.objects.get(mission=mission, user=a)
    assert answer(owner, mission, join_request, "approve").status_code == 200
    member = MissionMember.objects.get(mission=mission, user=a)
    assert (member.state, member.departure_reason, member.departed_at) == ("active", "", None)
    assert MissionMember.objects.filter(mission=mission, user=a).count() == 1
    assert not MissionDeparture.objects.exists()


def test_mission_delete_removes_requests():
    owner, member, a = make_user("o@x.com"), make_user("m@x.com"), make_user("a@x.com")
    soft = make_mission(owner, members=[member])
    hard = make_mission(owner)
    MissionJoinRequest.objects.create(mission=soft, user=a)
    MissionJoinRequest.objects.create(mission=hard, user=a, state="declined")
    delete_mission(soft)
    delete_mission(hard)
    assert Mission.objects.filter(pk=soft.pk, deleted_at__isnull=False).exists()
    assert not MissionJoinRequest.objects.exists()


def test_requests_need_confirmed_email():
    user = make_user("u@x.com", confirmed=False)
    assert code_of(client_for(user).get(REQUESTS)) == (403, "email_not_confirmed")
    response = client_for(user).delete(f"{REQUESTS}{uuid.uuid4()}/")
    assert code_of(response) == (403, "email_not_confirmed")
