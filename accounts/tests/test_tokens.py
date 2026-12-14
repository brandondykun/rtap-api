from datetime import timedelta

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from accounts import keys
from accounts.models import Session
from accounts.sessions import refresh, reissue, revoke, revoke_all, start_session
from accounts.tokens import decode
from core.exceptions import ApiError

from .helpers import travel


def new_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    public_pem = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return private_pem, public_pem


def assert_error(code, fn, *args):
    with pytest.raises(ApiError) as exc:
        fn(*args)
    assert exc.value.get_codes() == code
    assert exc.value.status_code == 401


def test_access_token_claims(user):
    pair = start_session(user, "iPhone")
    claims = jwt.decode(pair.access, options={"verify_signature": False})
    assert claims["sub"] == str(user.id) and claims["sid"] == str(pair.session.id)
    assert claims["email_confirmed"] is True and claims["typ"] == "access"
    assert claims["aud"] == "rtap" and claims["iss"] == "rtap-api" and claims["jti"]
    assert claims["exp"] - claims["iat"] == 15 * 60
    assert jwt.get_unverified_header(pair.access)["kid"] == "rtap-1"
    assert pair.access_expires_at - timezone.now() <= timedelta(minutes=15)
    assert pair.session.device_label == "iPhone"


def test_refresh_token_claims(user):
    pair = start_session(user)
    claims = jwt.decode(pair.refresh, options={"verify_signature": False})
    assert claims["typ"] == "refresh" and claims["gen"] == pair.session.generation
    assert claims["sub"] == str(user.id) and claims["sid"] == str(pair.session.id)
    assert pair.refresh_expires_at == pair.session.last_refreshed_at + timedelta(days=180)


def test_unconfirmed_user_claim(unconfirmed_user):
    pair = start_session(unconfirmed_user)
    assert decode(pair.access, "access")["email_confirmed"] is False


def test_start_session_updates_last_login(user):
    assert user.last_login is None
    start_session(user)
    user.refresh_from_db()
    assert user.last_login is not None


def test_jwks_verifies_tokens(user):
    pair = start_session(user)
    (jwk,) = keys.jwks()["keys"]
    assert jwk["kid"] == "rtap-1" and jwk["alg"] == "RS256" and jwk["use"] == "sig"
    assert "d" not in jwk  # public only
    key = jwt.PyJWK(jwk)
    claims = jwt.decode(pair.access, key, algorithms=["RS256"], audience="rtap")
    assert claims["sub"] == str(user.id)


def test_previous_key_still_verifies(user, settings):
    key_a, public_a = new_key()
    key_b, _ = new_key()
    settings.JWT_PRIVATE_KEY = key_a
    pair = start_session(user)

    settings.JWT_PRIVATE_KEY = key_b
    settings.JWT_KEY_ID = "rtap-2"
    settings.JWT_PREVIOUS_PUBLIC_KEY = public_a
    settings.JWT_PREVIOUS_KEY_ID = "rtap-1"
    assert decode(pair.access, "access")["sub"] == str(user.id)
    assert {k["kid"] for k in keys.jwks()["keys"]} == {"rtap-1", "rtap-2"}
    assert jwt.get_unverified_header(start_session(user).access)["kid"] == "rtap-2"


def test_unknown_key_rejected(user, settings):
    key_a, _ = new_key()
    settings.JWT_PRIVATE_KEY = key_a
    pair = start_session(user)
    settings.JWT_PRIVATE_KEY = new_key()[0]
    assert_error("token_invalid", decode, pair.access, "access")


def test_foreign_key_with_same_kid_rejected(user):
    pair = start_session(user)
    claims = jwt.decode(pair.access, options={"verify_signature": False})
    forged = jwt.encode(claims, new_key()[0], algorithm="RS256", headers={"kid": "rtap-1"})
    assert_error("token_invalid", decode, forged, "access")


def test_hs256_token_rejected(user):
    pair = start_session(user)
    claims = jwt.decode(pair.access, options={"verify_signature": False})
    forged = jwt.encode(claims, "x" * 32, algorithm="HS256", headers={"kid": "rtap-1"})
    assert_error("token_invalid", decode, forged, "access")


def test_wrong_audience_rejected(user, settings):
    pair = start_session(user)
    settings.JWT_AUDIENCE = "someone-else"
    assert_error("token_invalid", decode, pair.access, "access")


def test_wrong_issuer_rejected(user, settings):
    pair = start_session(user)
    settings.JWT_ISSUER = "someone-else"
    assert_error("token_invalid", decode, pair.access, "access")


def test_typ_mismatch_rejected(user):
    pair = start_session(user)
    assert_error("token_invalid", decode, pair.refresh, "access")
    assert_error("token_invalid", decode, pair.access, "refresh")


def test_dev_key_file_is_private(user, settings):
    settings.JWT_PRIVATE_KEY = ""
    start_session(user)
    path = settings.BASE_DIR / ".jwt-dev-key.pem"
    assert path.exists() and (path.stat().st_mode & 0o777) == 0o600


def test_refresh_rotates(user):
    pair = start_session(user)
    new = refresh(pair.refresh)
    assert new.session.id == pair.session.id
    assert new.session.generation == pair.session.generation + 1
    newer = refresh(new.refresh)
    assert newer.session.generation == pair.session.generation + 2
    assert decode(newer.access, "access")["sid"] == str(pair.session.id)


def test_refresh_retry_within_grace(user):
    pair = start_session(user)
    first = refresh(pair.refresh)
    retry = refresh(pair.refresh)
    assert retry.session.generation == first.session.generation
    session = Session.objects.get()
    assert session.is_live and session.revoked_at is None
    decode(first.access, "access")
    decode(retry.access, "access")
    # Both returned refresh tokens keep working.
    assert refresh(retry.refresh).session.generation == first.session.generation + 1
    assert refresh(first.refresh).session.is_live


def test_refresh_retry_at_grace_edge(user, monkeypatch):
    pair = start_session(user)
    rotated_at = refresh(pair.refresh).session.rotated_at
    monkeypatch.setattr(timezone, "now", lambda: rotated_at + timedelta(seconds=30))
    refresh(pair.refresh)
    assert Session.objects.get().revoked_at is None


def ago(monkeypatch, real_now, delta):
    """Sets Django's clock to `delta` before `real_now` (tokens are minted in the past: PyJWT keeps
    the real clock, and refuses one issued in its future)."""
    monkeypatch.setattr(timezone, "now", lambda: real_now - delta)


def test_late_retry_after_a_lost_reply_recovers(user, monkeypatch):
    # The reply to a refresh never arrived, and the device came back online a day later with the key
    # it still has: it gets a working pair, a step on, and stays signed in.
    now = timezone.now()
    with monkeypatch.context() as m:
        ago(m, now, timedelta(days=1))
        pair = start_session(user)
        lost = refresh(pair.refresh)
    recovered = refresh(pair.refresh)
    assert recovered.session.generation == lost.session.generation + 1
    assert Session.objects.get().revoked_at is None
    decode(recovered.access, "access")
    assert refresh(recovered.refresh).session.is_live


def test_late_retry_is_once_the_lost_pair_then_counts_as_reuse(user, monkeypatch):
    # Someone copied the old key and used it late: they get a pair, but the device's own (newer) key
    # then looks reused, and the sign-in ends for both.
    now = timezone.now()
    with monkeypatch.context() as m:
        ago(m, now, timedelta(seconds=62))
        pair = start_session(user)
        device = refresh(pair.refresh)
        ago(m, now, timedelta(seconds=31))
        copied = refresh(pair.refresh)
    assert_error("session_revoked", refresh, device.refresh)
    assert_error("session_revoked", refresh, copied.refresh)
    session = Session.objects.get()
    assert session.revoke_reason == "reuse_detected" and session.revoked_at is not None


def test_late_retry_twice_revokes(user, monkeypatch):
    now = timezone.now()
    with monkeypatch.context() as m:
        ago(m, now, timedelta(seconds=62))
        pair = start_session(user)
        refresh(pair.refresh)
        ago(m, now, timedelta(seconds=31))
        refresh(pair.refresh)
    assert_error("session_revoked", refresh, pair.refresh)
    assert Session.objects.get().revoke_reason == "reuse_detected"


def test_late_retry_works_again_once_back_in_step(user, monkeypatch):
    # A normal refresh with the newest key shows the device is in step: a later lost reply
    # recovers too.
    now = timezone.now()
    with monkeypatch.context() as m:
        ago(m, now, timedelta(seconds=62))
        pair = start_session(user)
        refresh(pair.refresh)
        ago(m, now, timedelta(seconds=31))
        recovered = refresh(pair.refresh)
        in_step = refresh(recovered.refresh)
        refresh(in_step.refresh)
    assert refresh(in_step.refresh).session.is_live
    assert Session.objects.get().revoked_at is None


def test_older_generation_revokes(user):
    pair = start_session(user)
    second = refresh(pair.refresh)
    third = refresh(second.refresh)
    assert_error("session_revoked", refresh, pair.refresh)
    assert_error("session_revoked", refresh, third.refresh)
    assert Session.objects.get().revoke_reason == "reuse_detected"


def test_idle_180_days_expires(user, monkeypatch):
    # Real path: the refresh token's exp (last refresh + 180 d) has passed on PyJWT's clock.
    with monkeypatch.context() as m:
        travel(m, -timedelta(days=180, seconds=1))
        pair = start_session(user)
    assert_error("session_revoked", decode, pair.refresh, "refresh")
    assert_error("session_revoked", refresh, pair.refresh)


def test_idle_session_check_revokes(user, monkeypatch):
    # The session-side idle check is authoritative even while the token's exp still holds.
    pair = start_session(user)
    travel(monkeypatch, timedelta(days=180, seconds=1))
    assert_error("session_revoked", refresh, pair.refresh)


def test_expired_access_token_is_token_invalid(user, monkeypatch):
    with monkeypatch.context() as m:
        travel(m, -timedelta(minutes=16))
        pair = start_session(user)
    assert_error("token_invalid", decode, pair.access, "access")
    assert_error("token_invalid", decode, pair.access, "refresh")
    assert_error("token_invalid", refresh, pair.access)


def test_refresh_just_inside_180_days(user, monkeypatch):
    pair = start_session(user)
    travel(monkeypatch, timedelta(days=179, hours=23))
    assert refresh(pair.refresh).session.is_live


def test_refresh_for_inactive_user_revoked(user):
    pair = start_session(user)
    user.is_active = False
    user.save()
    assert_error("session_revoked", refresh, pair.refresh)


def test_refresh_garbage_is_token_invalid(db):
    assert_error("token_invalid", refresh, "garbage")


def test_reissue_rotates_and_picks_up_confirmation(unconfirmed_user):
    pair = start_session(unconfirmed_user)
    unconfirmed_user.email_confirmed_at = timezone.now()
    unconfirmed_user.save()
    new = reissue(pair.session)
    assert decode(new.access, "access")["email_confirmed"] is True
    assert new.session.generation == pair.session.generation + 1
    refresh(new.refresh)


def test_reissue_revoked_session(user):
    pair = start_session(user)
    revoke(pair.session, "sign_out")
    assert_error("session_revoked", reissue, pair.session)


def test_revoke_all_except(user):
    keep = start_session(user).session
    other = start_session(user).session
    revoke_all(user, "password_change", except_session=keep)
    keep.refresh_from_db()
    other.refresh_from_db()
    assert keep.is_live and not other.is_live
    assert other.revoke_reason == "password_change"


def test_refresh_token_has_its_own_audience(user):
    pair = start_session(user)
    claims = jwt.decode(pair.refresh, options={"verify_signature": False})
    assert claims["aud"] == "rtap-api/refresh"
    assert decode(pair.refresh, "refresh")["sid"] == str(pair.session.id)


def test_jwks_verifier_rejects_refresh_token(user):
    """A service that trusts the JWKS for access tokens (e.g. PowerSync) can't accept a refresh."""
    pair = start_session(user)
    (jwk,) = keys.jwks()["keys"]
    with pytest.raises(jwt.InvalidAudienceError):
        jwt.decode(pair.refresh, jwt.PyJWK(jwk), algorithms=["RS256"], audience="rtap")


def _resign(token, **changes):
    claims = {**jwt.decode(token, options={"verify_signature": False}), **changes}
    kid, key = keys.signing_key()
    return jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid})


def test_audience_is_checked_per_token_type(user):
    pair = start_session(user)
    # Correctly signed, typ swapped: only the audience tells them apart.
    access_as_refresh = _resign(pair.access, typ="refresh", gen=pair.session.generation)
    refresh_as_access = _resign(pair.refresh, typ="access")
    assert_error("token_invalid", decode, access_as_refresh, "refresh")
    assert_error("token_invalid", decode, refresh_as_access, "access")


@pytest.mark.parametrize(
    "public_key, key_id", [(new_key()[1], ""), ("", "rtap-0")], ids=["no-kid", "no-key"]
)
def test_half_configured_previous_key_is_an_error(settings, public_key, key_id):
    settings.JWT_PREVIOUS_PUBLIC_KEY = public_key
    settings.JWT_PREVIOUS_KEY_ID = key_id
    with pytest.raises(ImproperlyConfigured, match="JWT_PREVIOUS_PUBLIC_KEY"):
        keys.verification_keys()
