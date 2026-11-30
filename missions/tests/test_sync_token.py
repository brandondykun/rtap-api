from datetime import datetime, timedelta

import jwt
import pytest
from django.test import override_settings
from django.utils import timezone

from accounts import keys
from core.site_settings import get_site_settings
from subscriptions.tests.helpers import subscribe

from .conftest import client_for, make_user

pytestmark = pytest.mark.django_db

URL = "/api/v1/sync/token/"


def _public_key():
    return keys.signing_key()[1].public_key()


def _decode(token, audience="rtap-sync"):
    return jwt.decode(token, _public_key(), algorithms=["RS256"], audience=audience)


@override_settings(POWERSYNC_URL="https://sync.example.com")
def test_refused_without_subscription():
    response = client_for(make_user("a@x.com", subscribed=False)).post(URL)
    assert (response.status_code, response.json()["code"]) == (403, "subscription_required")


@override_settings(POWERSYNC_URL="")
def test_unavailable_without_url():
    response = client_for(make_user("a@x.com")).post(URL)
    assert (response.status_code, response.json()["code"]) == (503, "sync_unavailable")
    assert response.json()["detail"] == "Sync isn't available on this server."


@override_settings(POWERSYNC_URL="https://sync.example.com")
def test_token_claims():
    user = make_user("a@x.com")
    response = client_for(user).post(URL)
    assert response.status_code == 200
    body = response.json()
    claims = _decode(body["token"])
    assert claims["sub"] == str(user.id)
    assert claims["typ"] == "sync"
    assert claims["iss"] == "rtap-api"
    assert claims["exp"] - claims["iat"] == 300
    assert jwt.get_unverified_header(body["token"])["kid"] == keys.signing_key()[0]
    assert datetime.fromisoformat(body["expires_at"]).timestamp() == claims["exp"]


@override_settings(POWERSYNC_URL="https://sync.example.com")
def test_exp_capped_at_subscription():
    user = make_user("a@x.com", subscribed=False)
    subscription = subscribe(user, minutes=2)
    response = client_for(user).post(URL)
    claims = _decode(response.json()["token"])
    assert claims["exp"] == int(subscription.expires_at.timestamp())
    assert claims["exp"] - claims["iat"] < 300


@override_settings(POWERSYNC_URL="https://sync.example.com")
def test_access_token_audience_differs():
    response = client_for(make_user("a@x.com")).post(URL)
    with pytest.raises(jwt.InvalidAudienceError):
        _decode(response.json()["token"], audience="rtap")


@override_settings(POWERSYNC_URL="https://sync.example.com")
def test_limits_match_serializers():
    limits = client_for(make_user("a@x.com")).post(URL).json()["limits"]
    site = get_site_settings()
    assert limits["fields"]["map_items"]["geometry"] == 1_000_000
    assert limits["fields"] == {
        "missions": {"name": 256},
        "map_items": {
            "kind": 32,
            "geometry": 1_000_000,
            "sidc": 32,
            "name": 256,
            "notes": 20_000,
            "style": 20_000,
        },
        "overlays": {"name": 256},
    }
    assert limits["max_upload_operations"] == site.max_upload_operations
    assert limits["max_upload_bytes"] == site.max_upload_bytes


@override_settings(POWERSYNC_URL="https://sync.example.com")
def test_endpoint_is_setting():
    body = client_for(make_user("a@x.com")).post(URL).json()
    assert body["endpoint"] == "https://sync.example.com"
    assert datetime.fromisoformat(body["expires_at"]) <= timezone.now() + timedelta(minutes=5)


@override_settings(POWERSYNC_URL="https://sync.example.com")
def test_lifetime_subscription_gets_the_usual_short_pass():
    user = make_user("life@x.com", subscribed=False)
    lifetime = subscribe(user)
    lifetime.expires_at = None
    lifetime.save()
    response = client_for(user).post(URL)
    assert response.status_code == 200
    expires = datetime.fromisoformat(response.json()["expires_at"])
    assert expires <= timezone.now() + timedelta(minutes=5)
