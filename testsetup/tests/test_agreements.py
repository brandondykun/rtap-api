import pytest
from django.test import override_settings
from django.urls import reverse

from accounts.terms import current_versions, record_agreement
from missions.tests.conftest import client_for, make_user
from testsetup.services import publish_next

URL = "test-setup-agreements"
ON = override_settings(TEST_SETUP_ENABLED=True, TEST_SETUP_ACCOUNTS=frozenset({"t1@x.dev"}))


@pytest.mark.django_db
@ON
def test_counts_the_callers_agreements_to_the_current_terms():
    me = make_user("t1@x.dev")
    publish_next(["terms", "privacy"])
    client = client_for(me)
    assert client.get(reverse(URL)).json() == {"count": 0}
    record_agreement(me, *current_versions())
    record_agreement(me, *current_versions())
    assert client.get(reverse(URL)).json() == {"count": 2}
