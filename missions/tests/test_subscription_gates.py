import time
import uuid

import pytest

from missions.models import Mission, MissionInvite, MissionMember, RefusedUpload

from .conftest import client_for, make_mission, make_user, upload

pytestmark = pytest.mark.django_db


def _code(response):
    return response.status_code, response.json()["code"]


def test_upload_needs_subscription():
    user = make_user("a@x.com", subscribed=False)
    now = int(time.time() * 1000)
    operation = {
        "op": "PUT",
        "type": "missions",
        "id": str(uuid.uuid4()),
        "data": {"name": "Op", "created_at": now, "updated_at": now},
    }
    assert _code(upload(client_for(user), [operation])) == (403, "subscription_required")
    # Even a body that would be refused (and stored) is not read.
    assert _code(upload(client_for(user), "not a list")) == (403, "subscription_required")
    assert RefusedUpload.objects.count() == 0
    assert Mission.objects.count() == 0


def test_invite_needs_subscription():
    owner = make_user("o@x.com", subscribed=False)
    other = make_user("t@x.com")
    mission = make_mission(owner)
    response = client_for(owner).post(
        f"/api/v1/missions/{mission.id}/invites/", {"public_id": other.public_id}, format="json"
    )
    assert _code(response) == (403, "subscription_required")
    assert not MissionInvite.objects.exists()


def test_accept_needs_subscription():
    owner = make_user("o@x.com")
    other = make_user("t@x.com", subscribed=False)
    mission = make_mission(owner)
    invite = MissionInvite.objects.create(mission=mission, invited_user=other, invited_by=owner)
    response = client_for(other).post(f"/api/v1/invites/{invite.id}/accept/")
    assert _code(response) == (403, "subscription_required")
    assert not MissionMember.objects.filter(mission=mission, user=other).exists()
