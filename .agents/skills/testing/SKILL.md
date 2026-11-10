---
name: testing
description: Use whenever you write or run tests in this repo, or before declaring any change done. Covers pytest-django layout, fixtures, API client usage and what every endpoint must be tested for.
---

# Testing

## Running

```bash
uv run pytest                     # whole suite
uv run pytest missions/ -k create # a subset
```

`pyproject.toml` sets `DJANGO_SETTINGS_MODULE` and test env vars (pytest-env). On the host, tests
use SQLite. To run them against Postgres (needed for Postgres-specific code), run them in the
compose container, whose local image includes dev dependencies: `docker compose exec web pytest`.

## Layout

- `<app>/tests/test_<topic>.py`, plain `def test_...` functions, no `unittest.TestCase`.
- Shared fixtures go in a root `conftest.py` (create it when the first shared fixture appears):
  users, an authenticated `APIClient`, and domain objects.
- Use `@pytest.mark.django_db` (or the `db` fixture) on any test touching the database.
- Use `reverse("<route-name>")` instead of hard-coded URLs.

## What every endpoint needs

1. The happy path, asserting the response body, not only the status code.
2. **Unauthenticated → 401/403.**
3. **Another user's object → 404** (scoping in `get_queryset`), and another user cannot list it.
4. Validation errors return 400 with the field name.
5. Writes: the database row matches, and server-owned fields (`created_by`, timestamps) were not
   taken from the request body.

Plus: the schema test (`core/tests/test_health.py::test_schema_generates`) keeps passing.

## Style

- Build test data with small fixtures or helper functions; add `factory-boy` only if fixtures get
  repetitive across apps.
- Test behavior through the API, and test model or service logic directly only when it is complex.
- Never mock the database. Mock external services (push, email, third-party HTTP) at their client.
