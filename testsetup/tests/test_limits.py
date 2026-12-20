import pytest
from django.test import override_settings
from django.urls import reverse

from core.models import DEFAULT_MAX_HOSTED_MISSIONS
from core.site_settings import get_site_settings
from missions.tests.conftest import client_for, make_user
from testsetup.services import reset_user

URL = "test-setup-limits"
ON = override_settings(TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"t1@x.dev"}))


@pytest.mark.django_db
@ON
def test_sets_the_hosted_missions_limit_and_reset_puts_it_back():
    me = make_user("t1@x.dev")
    res = client_for(me).patch(reverse(URL), {"max_hosted_missions": 2}, format="json")
    assert res.status_code == 200
    assert res.json() == {"max_hosted_missions": 2}
    assert get_site_settings().max_hosted_missions == 2
    reset_user(me)
    assert get_site_settings().max_hosted_missions == DEFAULT_MAX_HOSTED_MISSIONS


@pytest.mark.django_db
@ON
def test_refuses_below_one():
    me = make_user("t1@x.dev")
    res = client_for(me).patch(reverse(URL), {"max_hosted_missions": 0}, format="json")
    assert res.status_code == 400
