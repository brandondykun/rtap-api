import pytest


@pytest.mark.django_db
@pytest.mark.parametrize("host", ["10.244.12.7:8080", ""])
def test_health_answers_the_platform_check_from_any_host(client, settings, host):
    """App Platform's HTTP health check comes from the instance's own address (or no Host at all),
    never the app's domain, so it must pass whatever DJANGO_ALLOWED_HOSTS says."""
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = ["rtap-api-staging-abc12.ondigitalocean.app"]
    response = client.get("/api/v1/health/", HTTP_HOST=host)
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_other_paths_still_check_the_host(client, settings):
    settings.DEBUG = False
    settings.ALLOWED_HOSTS = ["rtap-api-staging-abc12.ondigitalocean.app"]
    assert client.get("/api/v1/me/", HTTP_HOST="10.244.12.7:8080").status_code == 400
