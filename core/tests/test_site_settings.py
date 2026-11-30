import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse

from core.models import SiteSettings
from core.site_settings import get_site_settings


def test_defaults_without_row(db):
    settings = get_site_settings()
    assert settings.max_mission_seats == 50
    assert settings.rate_auth_login == "10/min"
    assert settings.sharing_enabled is True


def test_retention_default(db):
    assert get_site_settings().deleted_ids_retention_days == 365


def test_retention_has_database_default():
    """Old code still serving during the pre-deploy migration inserts rows without the column."""
    field = SiteSettings._meta.get_field("deleted_ids_retention_days")
    assert field.db_default == 365


def test_event_retention_default_and_database_default(db):
    assert get_site_settings().event_retention_days == 30
    assert SiteSettings._meta.get_field("event_retention_days").db_default == 30


def test_event_retention_has_a_minimum():
    with pytest.raises(ValidationError) as exc:
        SiteSettings(event_retention_days=6).full_clean()
    assert exc.value.message_dict["event_retention_days"] == ["At least 7."]


def test_save_clears_cache(db):
    assert get_site_settings().max_mission_seats == 50
    SiteSettings(max_mission_seats=7).save()
    assert get_site_settings().max_mission_seats == 7


@pytest.mark.parametrize(
    "field, value",
    [
        ("max_mission_seats", 1),
        ("max_upload_operations", 9_999),
        ("max_upload_bytes", 1_000),
        ("rate_auth_login", "lots"),
        ("deleted_ids_retention_days", 179),
        ("event_retention_days", 6),
    ],
)
def test_floors(db, field, value):
    with pytest.raises(ValidationError) as exc:
        SiteSettings(**{field: value}).full_clean()
    assert field in exc.value.message_dict


def test_single_row(db):
    SiteSettings(max_mission_seats=5).save()
    SiteSettings(max_mission_seats=6).save()
    assert SiteSettings.objects.count() == 1
    assert SiteSettings.objects.get().pk == 1
    assert SiteSettings.objects.get().max_mission_seats == 6


def test_throttle_rate_from_settings(auth_client, db):
    SiteSettings(rate_user_lookup="1/min").save()
    url = reverse("user-lookup", args=["ABCD2345"])
    assert auth_client.get(url).status_code != 429
    resp = auth_client.get(url)
    assert resp.status_code == 429
    assert resp.json()["code"] == "throttled"


def test_tier_seats_defaults(db):
    site = get_site_settings()
    seats = [site.squad_seats, site.platoon_seats, site.company_seats, site.battalion_seats]
    assert seats == [9, 30, 120, 300]


def test_tier_seats_must_grow(db):
    with pytest.raises(ValidationError) as exc:
        SiteSettings(platoon_seats=9).full_clean()
    assert "platoon_seats" in exc.value.message_dict


def test_squad_seats_minimum(db):
    with pytest.raises(ValidationError) as exc:
        SiteSettings(squad_seats=1).full_clean()
    assert "squad_seats" in exc.value.message_dict
