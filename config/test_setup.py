"""Startup checks for the staging-only test-setup endpoints.

No Django imports: config/settings.py calls these while it is being read.
Design: docs/superpowers/specs/2026-12-17-staging-test-setup-design.md
"""


def parse_accounts(raw: str) -> frozenset[str]:
    """The comma-separated account emails, trimmed and lower-cased, empties dropped."""
    return frozenset(part.strip().lower() for part in raw.split(",") if part.strip())


def validate(enabled: bool, accounts: frozenset[str], environment: str) -> None:
    """Refuse to start with the endpoints on in production, or on with no account listed."""
    if not enabled:
        return
    if environment == "production":
        raise RuntimeError("TEST_SETUP_ENABLED must never be on in production")
    if not accounts:
        raise RuntimeError("TEST_SETUP_ENABLED needs at least one email in TEST_SETUP_ACCOUNTS")
