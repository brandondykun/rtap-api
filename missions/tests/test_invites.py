import uuid

import pytest
from django.utils import timezone

from core.models import SiteSettings
from missions.models import Mission, MissionInvite, MissionMember

from .conftest import client_for, leave, make_mission, make_user

pytestmark = pytest.mark.django_db


def invite_url(mission):
    return f"/api/v1/missions/{mission.id}/invites/"


def invite(client, mission, public_id):
    return client.post(invite_url(mission), {"public_id": public_id}, format="json")


def make_invite(mission, invited, by):
    return MissionInvite.objects.create(mission=mission, invited_user=invited, invited_by=by)


def test_member_invites_user():
    owner, member, other = make_user("o@x.com"), make_user("m@x.com"), make_user("t@x.com")
    mission = make_mission(owner, members=[member])
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    response = invite(client_for(member), mission, f" {other.public_id.lower()} ")
    assert response.status_code == 201
    body = response.json()
    assert body["invited_by"]["public_id"] == member.public_id
    assert body["invited_user"]["public_id"] == other.public_id
    assert body["mission"] == {"id": str(mission.id), "name": "Op", "member_count": 2}
    assert MissionInvite.objects.filter(mission=mission, invited_user=other).exists()


def test_invite_errors():
    owner, other = make_user("o@x.com"), make_user("t@x.com")
    member = make_user("m@x.com")
    mission = make_mission(owner, members=[member])
    client = client_for(owner)

    def code(public_id):
        response = invite(client, mission, public_id)
        return response.status_code, response.json()["code"]

    assert code("ZZZZ-ZZZZ") == (404, "user_not_found")
    assert code("bad") == (404, "user_not_found")
    inactive = make_user("i@x.com")
    inactive.is_active = False
    inactive.save()
    assert code(inactive.public_id) == (404, "user_not_found")
    pending = make_user("p@x.com")
    pending.deletion_due_at = timezone.now()
    pending.save()
    assert code(pending.public_id) == (404, "user_not_found")
    assert code(owner.public_id) == (400, "cannot_invite_self")
    assert code(member.public_id) == (400, "already_member")
    assert invite(client, mission, other.public_id).status_code == 201
    assert code(other.public_id) == (400, "already_invited")
    SiteSettings(squad_seats=2).save()
    # Invites hold no seats: a mission already at its 2 seats can still invite.
    assert invite(client, mission, make_user("3@x.com").public_id).status_code == 201


def test_departing_member_can_be_reinvited():
    owner, gone = make_user("o@x.com"), make_user("g@x.com")
    mission = make_mission(owner, members=[gone])
    MissionMember.objects.filter(user=gone).update(
        state="departing", departure_reason="removed", departed_at=timezone.now()
    )
    response = invite(client_for(owner), mission, gone.public_id)
    assert response.status_code == 201
    accept = client_for(gone).post(f"/api/v1/invites/{response.json()['id']}/accept/")
    assert accept.status_code == 200
    row = MissionMember.objects.get(mission=mission, user=gone)
    assert (row.state, row.departure_reason, row.departed_at) == ("active", "", None)
    assert MissionMember.objects.filter(mission=mission, user=gone).count() == 1


def test_sharing_disabled():
    owner, other = make_user("o@x.com"), make_user("t@x.com")
    mission = make_mission(owner)
    pending = make_invite(mission, other, owner)
    second = make_invite(mission, make_user("s@x.com"), owner)
    SiteSettings(sharing_enabled=False).save()
    response = invite(client_for(owner), mission, other.public_id)
    assert (response.status_code, response.json()["code"]) == (403, "sharing_disabled")
    response = client_for(other).post(f"/api/v1/invites/{pending.id}/accept/")
    assert (response.status_code, response.json()["code"]) == (403, "sharing_disabled")
    assert client_for(other).post(f"/api/v1/invites/{pending.id}/decline/").status_code == 204
    url = f"{invite_url(mission)}{second.id}/"
    assert client_for(owner).delete(url).status_code == 204


def test_non_member_gets_404():
    owner, outsider = make_user("o@x.com"), make_user("x@x.com")
    mission = make_mission(owner)
    client = client_for(outsider)
    real = client.get(invite_url(mission))
    missing = client.get(f"/api/v1/missions/{uuid.uuid4()}/invites/")
    assert real.status_code == missing.status_code == 404
    assert real.json() == missing.json()
    assert invite(client, mission, owner.public_id).status_code == 404
    mission.deleted_at = timezone.now()
    mission.save()
    assert client_for(owner).get(invite_url(mission)).status_code == 404
    assert invite(client_for(owner), mission, outsider.public_id).status_code == 404


def test_unconfirmed_user_is_refused():
    user = make_user("u@x.com", confirmed=False)
    assert client_for(user).get("/api/v1/invites/").json()["code"] == "email_not_confirmed"
    response = client_for(user).post(f"/api/v1/invites/{uuid.uuid4()}/accept/")
    assert (response.status_code, response.json()["code"]) == (403, "email_not_confirmed")


def test_invite_throttled():
    owner = make_user("o@x.com")
    mission = make_mission(owner)
    SiteSettings(rate_mission_invite="2/hour").save()
    client = client_for(owner)
    assert invite(client, mission, "ZZZZ-ZZZZ").status_code == 404
    assert invite(client, mission, "ZZZZ-ZZZZ").status_code == 404
    assert invite(client, mission, "ZZZZ-ZZZZ").status_code == 429
    assert client.get(invite_url(mission)).status_code == 200


def test_my_invites_lists_only_mine():
    owner, me, other = make_user("o@x.com"), make_user("me@x.com"), make_user("t@x.com")
    mission = make_mission(owner)
    mine = make_invite(mission, me, owner)
    make_invite(mission, other, owner)
    response = client_for(me).get("/api/v1/invites/")
    assert response.status_code == 200
    body = response.json()
    assert [row["id"] for row in body] == [str(mine.id)]
    assert body[0]["invited_by"]["public_id"] == owner.public_id
    assert body[0]["mission"]["member_count"] == 1
    assert len(client_for(owner).get(invite_url(mission)).json()) == 2


def test_invitee_sees_inviter_name_and_rank():
    owner, me = make_user("o@x.com"), make_user("me@x.com")
    owner.first_name, owner.last_name, owner.rank = "John", "Smith", "SGT"
    owner.save()
    make_invite(make_mission(owner), me, owner)
    row = client_for(me).get("/api/v1/invites/").json()[0]
    assert row["invited_by_rank"] == "SGT"
    assert row["invited_by_first_name"] == "John"
    assert row["invited_by_last_name"] == "Smith"


def test_inviter_list_has_no_invitee_names():
    owner, me = make_user("o@x.com"), make_user("me@x.com")
    me.first_name, me.last_name, me.rank = "Jane", "Doe", "CPL"
    me.save()
    mission = make_mission(owner)
    make_invite(mission, me, owner)
    response = client_for(owner).get(invite_url(mission))
    row = response.json()[0]
    assert not [k for k in row["invited_user"] if k in ("first_name", "last_name", "rank")]
    assert "Jane" not in response.content.decode()


def test_mission_invites_list_has_no_inviter_names():
    owner, me = make_user("o@x.com"), make_user("me@x.com")
    owner.first_name, owner.last_name, owner.rank = "John", "Smith", "SGT"
    owner.save()
    mission = make_mission(owner)
    make_invite(mission, me, owner)
    response = client_for(owner).get(invite_url(mission))
    row = response.json()[0]
    assert not [k for k in row if k.startswith("invited_by_") and k != "invited_by_callsign"]
    assert "John" not in response.content.decode()


def test_departed_inviter_name_does_not_reach_the_mission():
    owner, member, other = make_user("o@x.com"), make_user("m@x.com"), make_user("t@x.com")
    member.first_name, member.last_name, member.rank = "Zelda", "Quartz", "MAJ"
    member.save()
    mission = make_mission(owner, members=[member])
    Mission.objects.filter(pk=mission.pk).update(members_can_invite=True)
    created = invite(client_for(member), mission, other.public_id)
    assert created.status_code == 201
    assert "Zelda" not in created.content.decode()
    assert leave(member, mission).status_code == 204
    response = client_for(owner).get(invite_url(mission))
    assert response.status_code == 200
    assert "Zelda" not in response.content.decode()
    assert "Quartz" not in response.content.decode()


def test_accept_joins_mission():
    owner, me, other = make_user("o@x.com"), make_user("me@x.com"), make_user("t@x.com")
    mission = make_mission(owner)
    mine = make_invite(mission, me, owner)
    assert client_for(other).post(f"/api/v1/invites/{mine.id}/accept/").status_code == 404
    response = client_for(me).post(f"/api/v1/invites/{mine.id}/accept/")
    assert response.status_code == 200
    assert response.json() == {"mission_id": str(mission.id)}
    assert MissionMember.objects.get(mission=mission, user=me).state == "active"
    assert not MissionInvite.objects.filter(pk=mine.pk).exists()


def test_accept_and_decline_deleted_mission_404():
    owner, me = make_user("o@x.com"), make_user("me@x.com")
    mission = make_mission(owner)
    mine = make_invite(mission, me, owner)
    mission.deleted_at = timezone.now()
    mission.save()
    assert client_for(me).post(f"/api/v1/invites/{mine.id}/accept/").status_code == 404
    assert client_for(me).post(f"/api/v1/invites/{mine.id}/decline/").status_code == 404
    assert not MissionMember.objects.filter(mission=mission, user=me).exists()


def test_decline_removes_invite():
    owner, me, other = make_user("o@x.com"), make_user("me@x.com"), make_user("t@x.com")
    mission = make_mission(owner)
    mine = make_invite(mission, me, owner)
    assert client_for(other).post(f"/api/v1/invites/{mine.id}/decline/").status_code == 404
    assert client_for(me).post(f"/api/v1/invites/{mine.id}/decline/").status_code == 204
    assert not MissionInvite.objects.exists()


def test_cancel_rules():
    owner, member, third = make_user("o@x.com"), make_user("m@x.com"), make_user("t@x.com")
    mission = make_mission(owner, members=[member, third])
    by_member = make_invite(mission, make_user("a@x.com"), member)
    by_owner = make_invite(mission, make_user("b@x.com"), owner)
    by_member_2 = make_invite(mission, make_user("c@x.com"), member)

    def url(inv, m=mission):
        return f"/api/v1/missions/{m.id}/invites/{inv.id}/"

    response = client_for(third).delete(url(by_member))
    assert (response.status_code, response.json()["code"]) == (403, "not_mission_owner")
    assert client_for(member).delete(url(by_member)).status_code == 204
    assert client_for(member).delete(url(by_owner)).status_code == 403
    assert client_for(owner).delete(url(by_member_2)).status_code == 204
    assert client_for(owner).delete(url(by_owner)).status_code == 204
    assert client_for(owner).delete(url(by_owner)).status_code == 404
    other_mission = make_mission(owner)
    assert client_for(owner).delete(url(by_owner, other_mission)).status_code == 404


def _lock_then(monkeypatch, action):
    """Run `action` just after the view locks the mission: what a cancel (or decline) that
    committed while this request waited for the lock looks like."""
    from missions.views import invites as views

    real = views._lock_live_mission
    calls = []

    def lock(mission_id):
        mission = real(mission_id)
        calls.append(mission_id)
        action()
        return mission

    monkeypatch.setattr(views, "_lock_live_mission", lock)
    return calls


@pytest.mark.parametrize("verb", ["accept", "decline"])
def test_invite_gone_while_waiting_for_the_lock_is_404(monkeypatch, verb):
    from missions.models import MissionEvent

    owner, me = make_user("o@x.com"), make_user("me@x.com")
    mission = make_mission(owner)
    mine = make_invite(mission, me, owner)
    calls = _lock_then(monkeypatch, lambda: MissionInvite.objects.filter(pk=mine.pk).delete())
    response = client_for(me).post(f"/api/v1/invites/{mine.id}/{verb}/")
    assert response.status_code == 404
    assert calls == [mission.id]
    assert not MissionMember.objects.filter(mission=mission, user=me).exists()
    assert not MissionEvent.objects.filter(subject="invite").exists()


def test_accept_after_cancel_is_404():
    owner, me = make_user("o@x.com"), make_user("me@x.com")
    mission = make_mission(owner)
    mine = make_invite(mission, me, owner)
    url = f"/api/v1/missions/{mission.id}/invites/{mine.id}/"
    assert client_for(owner).delete(url).status_code == 204
    assert client_for(me).post(f"/api/v1/invites/{mine.id}/accept/").status_code == 404
    assert not MissionMember.objects.filter(mission=mission, user=me).exists()


def test_cancel_locks_the_mission_before_the_invite(monkeypatch):
    from missions.models import MissionEvent

    owner, me = make_user("o@x.com"), make_user("me@x.com")
    mission = make_mission(owner)
    mine = make_invite(mission, me, owner)
    # The invitee accepted while the cancel waited for the lock: nothing to cancel.
    calls = _lock_then(monkeypatch, lambda: MissionInvite.objects.filter(pk=mine.pk).delete())
    url = f"/api/v1/missions/{mission.id}/invites/{mine.id}/"
    assert client_for(owner).delete(url).status_code == 404
    assert calls == [mission.id]
    assert not MissionEvent.objects.filter(subject="invite", action="cancelled").exists()
