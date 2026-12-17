"""Startup checks for settings that must never take their easy default on a server.

No Django imports: config/settings.py calls these while it is being read.
"""

# Environments that are real servers (SENTRY_ENVIRONMENT; every DigitalOcean component sets it).
SERVER_ENVIRONMENTS = frozenset({"staging", "production"})

# Admin paths a scanner tries first.
GUESSABLE_ADMIN_PATHS = frozenset({"", "admin"})


def check_admin_path(path: str, environment: str) -> None:
    """Refuse to start a server whose admin sits at a guessable path (empty or admin/).

    Staging and production set DJANGO_ADMIN_PATH as a secret in DigitalOcean; if it ever goes
    missing, the deploy fails and the previous version keeps running, instead of the admin
    quietly moving to /admin/. Local, build and test runs keep the admin/ default.
    """
    if environment not in SERVER_ENVIRONMENTS:
        return
    if path.strip().strip("/").lower() in GUESSABLE_ADMIN_PATHS:
        raise RuntimeError(
            f"DJANGO_ADMIN_PATH must be set to a hidden path on {environment} (not admin/)"
        )
