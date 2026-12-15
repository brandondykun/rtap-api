import pytest
from django.core.cache import cache
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from accounts.sessions import start_session
from accounts.tests.helpers import agree_to_current

PASSWORD = "correct horse 42"


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()


@pytest.fixture
def user(db):
    user = User.objects.create_user("user@example.com", PASSWORD, email_confirmed_at=timezone.now())
    return agree_to_current(user)


@pytest.fixture
def unconfirmed_user(db):
    return agree_to_current(User.objects.create_user("unconfirmed@example.com", PASSWORD))


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def auth_client(user):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {start_session(user).access}")
    return client
