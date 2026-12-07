import pytest
from django.urls import reverse

from core.site_settings import get_site_settings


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


def test_patch_names_and_rank_trimmed(auth_client, user):
    resp = auth_client.patch(
        reverse("me"),
        {"first_name": " John ", "last_name": "Smith", "rank": " Lt Cmdr "},
        format="json",
    )
    assert resp.status_code == 200
    assert (resp.data["first_name"], resp.data["last_name"], resp.data["rank"]) == (
        "John",
        "Smith",
        "Lt Cmdr",
    )


def test_patch_whitespace_clears(auth_client, user):
    user.rank = "SGT"
    user.save()
    resp = auth_client.patch(reverse("me"), {"rank": "   "}, format="json")
    assert resp.status_code == 200
    assert resp.data["rank"] == ""


def test_patch_one_field_leaves_the_others(auth_client, user):
    user.first_name, user.last_name, user.rank = "John", "Smith", "SGT"
    user.save()
    auth_client.patch(reverse("me"), {"preferred_callsign": "ALPHA"}, format="json")
    auth_client.patch(reverse("me"), {"rank": "SSG"}, format="json")
    user.refresh_from_db()
    assert (user.first_name, user.last_name, user.rank) == ("John", "Smith", "SSG")


@pytest.mark.parametrize(
    "field,limit,label",
    [("rank", 24, "Rank"), ("first_name", 40, "First name"), ("last_name", 40, "Last name")],
)
def test_patch_too_long(auth_client, field, limit, label):
    resp = auth_client.patch(reverse("me"), {field: "x" * (limit + 1)}, format="json")
    assert resp.status_code == 400
    assert f"{label} can be up to {limit} characters." in str(resp.data)


def test_get_me_has_blank_names_by_default(auth_client):
    data = auth_client.get(reverse("me")).data
    assert (data["first_name"], data["last_name"], data["rank"]) == ("", "", "")


def test_me_reports_live_locations_setting(auth_client, settings):
    assert auth_client.get(reverse("me")).json()["live_locations"] is False
    settings.LIVE_LOCATIONS_ENABLED = True
    assert auth_client.get(reverse("me")).json()["live_locations"] is True


def test_me_reports_the_hosted_missions_limit(auth_client):
    assert auth_client.get(reverse("me")).json()["max_hosted_missions"] == 100
    site = get_site_settings()
    site.max_hosted_missions = 5
    site.save()
    assert auth_client.get(reverse("me")).json()["max_hosted_missions"] == 5
