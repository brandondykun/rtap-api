"""The admin wears the app's icon: as the browser tab's favicon and beside RTAP at the top left."""

import pytest
from django.contrib.staticfiles import finders
from django.test import Client
from django.urls import reverse

from accounts.models import User
from conftest import PASSWORD


@pytest.fixture(autouse=True)
def _plain_static_storage(settings):
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def admin_page(db):
    client = Client()
    client.force_login(User.objects.create_superuser("admin@example.com", PASSWORD))
    res = client.get(reverse("admin:index"))
    assert res.status_code == 200
    return res.content.decode()


def test_the_app_icon_is_the_favicon(admin_page):
    assert 'rel="icon"' in admin_page
    assert "core/brand/favicon-32.png" in admin_page
    assert "core/brand/apple-touch-icon.png" in admin_page


def test_the_app_icon_sits_left_of_rtap(admin_page):
    assert "core/brand/icon-76.png" in admin_page


@pytest.mark.parametrize("name", ["favicon-32.png", "apple-touch-icon.png", "icon-76.png"])
def test_the_icon_files_exist(name):
    assert finders.find(f"core/brand/{name}")
