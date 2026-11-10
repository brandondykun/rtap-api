import pytest
from django.urls import reverse


@pytest.mark.django_db
def test_health_ok(client):
    response = client.get(reverse("health"))
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_schema_generates(client, db):
    response = client.get(reverse("schema"))
    assert response.status_code == 200
    assert b"/api/v1/health/" in response.content
