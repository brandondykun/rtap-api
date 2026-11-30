This is the Django REST Framework backend for rtap, the offline-first tactical map app in `../map/`. The app works fully offline today; this API adds accounts, sharing and sync later (sharing is paid and only the host pays). Keep the API small, explicit and schema-accurate.

## Django and DRF change — check the installed version

Read versions from `uv.lock` (Django 6.x, DRF 3.18, drf-spectacular 0.30 at setup). Before using an API you are not sure of, check the docs for that version (`https://docs.djangoproject.com/en/<major.minor>/`, `https://www.django-rest-framework.org/`, `https://drf-spectacular.readthedocs.io/`). Never use removed APIs from older Django releases.

## Commands

Dependencies are managed with **uv**. Never use `pip install`.

```bash
uv add <pkg>                 # runtime dependency (uv add --dev <pkg> for dev-only)
uv run pytest                # tests
uv run ruff check --fix .    # lint
uv run ruff format .         # format
uv run python manage.py check
docker compose up --build    # app + Postgres 17 on http://localhost:8080
docker compose exec web python manage.py <command>
```

Run `uv run ruff check .`, `uv run ruff format --check .`, `uv run python manage.py makemigrations --check --dry-run` and `uv run pytest` before declaring any task done.

Locally, run Django commands against Postgres through `docker compose exec web ...`. Bare `uv run python manage.py ...` without `DATABASE_URL` uses SQLite, which is fine for tests and checks but is not the real database.

## Layout

- `config/` — settings, root URLs, WSGI/ASGI. Every setting that differs between environments comes from an env var.
- `accounts/` — users (email + public ID), RS256 JWT auth with refresh sessions, email codes, account deletion, lookup, the unfold admin hub, and the local-only `dev_accounts save` / `load` (accounts kept across a database wipe, in the git-ignored `.dev-data/accounts.json`).
- `core/` — shared pieces (health check, base models and permissions) and the site settings (`SiteSettings`: sharing switch, seat and upload limits, throttle rates; edited in the admin, cached 30 seconds).
- `missions/` — shared missions: map data, invites, members and departures, the sync upload endpoint (`/api/v1/sync/upload/`), the mission event log, the read-only admin and the local-only `reset_dev_data` command. Sharing lifecycle (`sharing.py`): the owner starts and ends a mission (`/missions/{id}/start/`, `/end/`; `/sharing/` for its state); ending keeps everything; one running mission per host; starting binds an unused Op Pass when the subscription doesn't cover the members; "running" means started, not ended, and before `runs_until` (`entitlements.sharing_state`), the run's own stop time: the earlier of going idle (`idle_end_hours` after its last use; uploads and live connections call `note_activity`, which moves it on at most hourly) and the end of the host's subscription or Op Pass (any change to those calls `host_cover_changed`, by signal, or directly after a bulk `.update()`). `started_at`, `ended_at` and `runs_until` sync with the mission, so phones know whether it runs without asking. `delete_mission` (`lifecycle.py`) is the old delete-and-depart. Dev-only (404 unless `SUBSCRIPTION_TEST_GRANTS`): `/missions/{id}/dev/idle/` and `/missions/{id}/dev/seats/` (placeholder players at `@placeholder.invalid`; `reset_dev_data` removes them). Upload responses: 200 with any operations `set_aside`; 413 `batch_too_large` means split and resend; a new mission (and its rows) from someone with no subscription or unused Op Pass is set aside as `no_entitlement` (`entitlements.can_share_new_mission`); 422 means the batch was refused and stored (`RefusedUpload`); 422 `mission_departing` means copy the mission locally first, then acknowledge the departure.
- `subscriptions/` — `Subscription` (plan = tier `squad` / `platoon` / `company` / `battalion`, seats per tier in SiteSettings; kind `subscription` or `op_pass`; source admin or dev; start and expiry, no expiry = lifetime grant or unused pass; staff give free access with the admin's Add form: tier + 1–12 months or lifetime), `active_subscription` / `require_subscription` (403 `subscription_required`), `entitlements.py` (host pays: a mission is shared while it is running, and members need no subscription; joining needs it running with a free seat — pending invites and requests hold none — live needs it running, and a member's upload counts while it runs or if made during its latest run, else it is set aside as `mission_not_running`; every check goes through it, so change the rules there), the `subscription` field on `/me/`, and the development-only test grants (404 unless `SUBSCRIPTION_TEST_GRANTS`): `POST` / `DELETE /api/v1/subscriptions/test/` (`plan`, default battalion; `minutes` to try a lapse) and `/api/v1/subscriptions/test/pass/` (test Op Passes), and `manage.py dev_grant <email> <plan> [--minutes N | --days N | --pass | --off]` (DJANGO_DEBUG only). Store purchases come through RevenueCat (`store.py`): the webhook `POST /api/v1/subscriptions/revenuecat/` (not in the schema; 404 unless `REVENUECAT_WEBHOOK_AUTH`, which must equal the Authorization header) keeps each event (`StoreEvent`, idempotent by id), fetches every customer it names from RevenueCat's REST API (`revenuecat.py`, `REVENUECAT_API_KEY`) and mirrors their current purchases into `Subscription` rows (source `app_store` / `play_store`, `store_ref` per product or pass), so repeats and out-of-order events are harmless; 503 when RevenueCat can't be reached, and RevenueCat retries. The app calls `POST /api/v1/subscriptions/refresh/` after a purchase or restore, which mirrors the signed-in user the same way and answers the `/me/` profile (works without the webhook, e.g. locally). RevenueCat Test Store purchases (source `test_store`) count only while `SUBSCRIPTION_TEST_GRANTS` is on. Setup steps for RevenueCat and the stores: `../docs/store-purchases-setup.md`. The RevenueCat app user id is the user's `public_id`; product ids and tiers are in `store.PRODUCTS`. Billing grace counts as covered; refunds end rows now; an Op Pass is created unused and never changed after (a refund ends it). Recorded events live in `fixtures/revenuecat/`; `manage.py replay_store_event <fixture> --user <email>` (DJANGO_DEBUG only) runs one through the webhook code with dates moved to now, and `--resync --user <email>` mirrors a user's real RevenueCat purchases.
- `powersync/` — local PowerSync service config (`service.yaml`, `sync-config.yaml`; see its README). Any confirmed user gets a sync pass from `POST /api/v1/sync/token/` (JWT audience `rtap-sync`, 5 minutes) that opens the service's stream; the publication `powersync` comes from a `missions` migration.
- One Django app per domain (`missions/`, `accounts/`, ...), each owning its models, serializers, views, urls, admin and `tests/`.
- Endpoints live under `/api/v1/`. Also: `/api/v1/health/`, `/api/schema/`, `/api/docs/`, and the admin at `/admin/` by default (the path comes from `DJANGO_ADMIN_PATH`, so production uses a different one).

## Rules

- **This repo owns the API contract.** Serializers → OpenAPI schema (drf-spectacular) → generated TypeScript types in `map/`. Every endpoint must produce an accurate schema. A contract change lands here first, then in `map/` as a separate commit.
- **Secure by default.** The default permission is `IsAuthenticated`; open an endpoint only with an explicit `AllowAny`, and scope every query to what the requesting user may see.
- **Client-generated UUIDs.** Shared records (missions, map items) are created offline on the device with UUIDv4 ids, and the server accepts those ids as-is. Use UUID primary keys for anything the app creates.
- **Scheduled work.** Deleted accounts are purged by `python manage.py purge_deleted_accounts`, run daily by the `purge-deleted-accounts` SCHEDULED job in `.do/app.yaml` (locally by hand); the same job then runs `python manage.py prune_deleted_rows`, which drops deleted-row ids older than the site retention setting, and then `python manage.py prune_events`, which drops mission events older than `event_retention_days` (30 by default), and then `python manage.py end_idle_missions`, which fills in `ended_at` for missions that went idle. Any new job needs the same env as `web` that settings require, notably `JWT_PRIVATE_KEY`.
- **Migrations are additive first.** They run as a pre-deploy job while the old code is still serving (see the `migrations` skill).
- **Config changes touch every place.** A new env var goes in `config/settings.py`, `.env.example`, `docker-compose.yml` and `.do/app.yaml` together.
- Cross-repo plans live in `../docs/`; backend-only plans live in `docs/` here.
