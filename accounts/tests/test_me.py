from django.urls import reverse


def test_get_me_unconfirmed(api_client, unconfirmed_user):
    from accounts.sessions import start_session

    api_client.credentials(HTTP_AUTHORIZATION=f"Bearer {start_session(unconfirmed_user).access}")
    resp = api_client.get(reverse("me"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["email"] == unconfirmed_user.email
    assert body["email_confirmed"] is False


def test_patch_callsign(auth_client, user):
    resp = auth_client.patch(reverse("me"), {"preferred_callsign": " alpha 1 "}, format="json")
    assert resp.status_code == 200
    assert resp.json()["preferred_callsign"] == "ALPHA 1"
    user.refresh_from_db()
    assert user.preferred_callsign == "ALPHA 1"


def test_patch_invalid_callsign(auth_client):
    resp = auth_client.patch(reverse("me"), {"preferred_callsign": "bad!!"}, format="json")
    assert resp.status_code == 400
    body = resp.json()
    assert body["code"] == "invalid"
    assert "preferred_callsign" in body["fields"]


def test_patch_read_only_fields_ignored(auth_client, user):
    before = (user.email, user.public_id, user.email_confirmed_at)
    resp = auth_client.patch(
        reverse("me"),
        {"email": "x@y.com", "public_id": "AAAA-AAAA", "email_confirmed": False},
        format="json",
    )
    assert resp.status_code == 200
    user.refresh_from_db()
    assert (user.email, user.public_id, user.email_confirmed_at) == before


def test_me_requires_auth(api_client, db):
    assert api_client.get(reverse("me")).status_code == 401
    assert api_client.patch(reverse("me"), {}, format="json").status_code == 401
