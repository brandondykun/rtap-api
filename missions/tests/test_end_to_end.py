"""The whole sharing flow through the real endpoints with two users."""

import re
import time
import uuid

import pytest
from django.core import mail
from django.test import override_settings
from rest_framework.test import APIClient

from accounts.models import User
from conftest import PASSWORD
from missions.models import MissionMember, RefusedUpload

from .conftest import upload

pytestmark = pytest.mark.django_db

GEOMETRY = '{"type": "Point", "coordinates": [1.5, -2.0]}'


def register_and_confirm(email, subscribe=True):
    client = APIClient()
    res = client.post(
        "/api/v1/auth/register/",
        {
            "email": email,
            "password": PASSWORD,
            "accepted_terms": True,
            "preferred_callsign": "ALPHA 1",
        },
        format="json",
    )
    assert res.status_code == 201, res.content
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {res.json()['tokens']['access']}")
    code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
    res = client.post("/api/v1/auth/confirm-email/", {"code": code}, format="json")
    assert res.status_code == 200, res.content
    # The confirmed claim is in the new access token.
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {res.json()['tokens']['access']}")
    if subscribe:
        # Only the host pays: take the development test grant.
        with override_settings(SUBSCRIPTION_TEST_GRANTS=True):
            res = client.post("/api/v1/subscriptions/test/")
        assert res.status_code == 201, res.content
    return client, User.objects.get(email=email)


def now_ms():
    """The edit time for an upload, 1 ms ahead; the server clamps it to its own clock."""
    return int(time.time() * 1000) + 1


def test_sharing_flow():
    a_client, a = register_and_confirm("a@example.com")
    b_client, b = register_and_confirm("b@example.com", subscribe=False)

    mission_id, item_id, t = uuid.uuid4(), uuid.uuid4(), now_ms()
    res = upload(
        a_client,
        [
            {
                "op": "PUT",
                "type": "missions",
                "id": str(mission_id),
                "data": {"name": "Op One", "created_at": t, "updated_at": t},
            }
        ],
    )
    assert res.status_code == 200, res.content
    res = a_client.post(f"/api/v1/missions/{mission_id}/start/")
    assert res.json()["running"] is True, res.content

    res = a_client.post(
        f"/api/v1/missions/{mission_id}/invites/", {"public_id": b.public_id}, format="json"
    )
    assert res.status_code == 201, res.content
    res = b_client.post(f"/api/v1/invites/{res.json()['id']}/accept/")
    assert res.status_code == 200, res.content

    res = upload(
        b_client,
        [
            {
                "op": "PUT",
                "type": "map_items",
                "id": str(item_id),
                "data": {
                    "mission_id": str(mission_id),
                    "kind": "point",
                    "geometry": GEOMETRY,
                    "created_at": t,
                    "updated_at": t,
                },
            }
        ],
    )
    assert res.status_code == 200, res.content

    res = a_client.get(f"/api/v1/missions/{mission_id}/members/")
    assert {m["public_id"] for m in res.json()} == {a.public_id, b.public_id}

    res = a_client.get(f"/api/v1/missions/{mission_id}/events/")
    assert res.status_code == 200
    seen = {(e["subject"], e["action"]) for e in res.json()["results"]}
    assert {("mission", "created"), ("member", "joined"), ("map_item", "created")} <= seen

    res = upload(
        b_client,
        [
            {
                "op": "PATCH",
                "type": "missions",
                "id": str(mission_id),
                "data": {"name": "Hijacked", "updated_at": now_ms()},
            }
        ],
    )
    assert res.status_code == 422
    assert res.json()["code"] == "forbidden_operation"
    assert RefusedUpload.objects.filter(user=b, code="forbidden_operation").count() == 1

    res = a_client.post(f"/api/v1/missions/{mission_id}/members/{b.public_id}/remove/", {})
    assert res.status_code == 204
    assert MissionMember.objects.get(mission_id=mission_id, user=b).state == "departing"

    res = b_client.get("/api/v1/departures/")
    assert [d["mission_id"] for d in res.json()] == [str(mission_id)]
    assert res.json()[0]["reason"] == "removed"
    assert b_client.post(f"/api/v1/departures/{mission_id}/ack/").status_code == 204
    (ended,) = b_client.get("/api/v1/departures/").json()
    assert ended["pending"] is False
