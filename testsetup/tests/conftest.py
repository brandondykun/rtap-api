import importlib

import pytest
from django.urls import clear_url_caches


def _load_urls(settings, enabled):
    import config.urls

    settings.TEST_SETUP_ENABLED = enabled
    importlib.reload(config.urls)
    clear_url_caches()


@pytest.fixture(autouse=True)
def test_setup_routes(settings):
    """The routes exist only when TEST_SETUP_ENABLED is on at startup: load them for these tests
    (each test still sets the switch it means with override_settings), then put the URLs back."""
    original = settings.TEST_SETUP_ENABLED
    _load_urls(settings, True)
    yield
    _load_urls(settings, original)


@pytest.fixture
def no_test_setup_routes(settings, test_setup_routes):
    """The URLs as a server with the switch off loads them."""
    _load_urls(settings, False)
