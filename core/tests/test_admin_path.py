import pytest

from config.security import check_admin_path


@pytest.mark.parametrize("environment", ["staging", "production"])
@pytest.mark.parametrize("path", ["", "admin/", "/admin/", "Admin", " admin/ "])
def test_guessable_admin_path_refused_on_servers(environment, path):
    with pytest.raises(RuntimeError, match="DJANGO_ADMIN_PATH"):
        check_admin_path(path, environment)


@pytest.mark.parametrize("environment", ["staging", "production"])
def test_hidden_admin_path_allowed_on_servers(environment):
    check_admin_path("backstage-7Q2K/", environment)


@pytest.mark.parametrize("environment", ["development", "test", ""])
def test_default_path_fine_elsewhere(environment):
    check_admin_path("admin/", environment)
