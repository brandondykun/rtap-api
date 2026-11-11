import pytest
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User

PASSWORD = "correct horse 42"


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()


@pytest.fixture
def user(db):
    return User.objects.create_user("user@example.com", PASSWORD, email_confirmed_at=timezone.now())


@pytest.fixture
def unconfirmed_user(db):
    return User.objects.create_user("unconfirmed@example.com", PASSWORD)


@pytest.fixture
def api_client():
    return APIClient()
