# RTAP API

The backend for **RTAP** (Realtime Team Awareness Platform), an offline-first tactical map for iPhone
([App Store](https://apps.apple.com/app/id6834856833)). The app works fully on the phone today. This API is the
foundation for what comes next: accounts, then cloud sync and shared maps for teams. The app and the website live in
their own repositories.

> Training and simulation only. RTAP is not for real-world military use or targeting.

## What's here

- **Accounts:** register, email confirmation, login, password reset and change, and account deletion with a 30-day
  window to restore it before a scheduled job removes it for good.
- **Token auth:** short-lived RS256 JWT access tokens with refresh sessions that rotate, a published JWKS
  (`/api/v1/auth/jwks.json`), and key rotation without signing anyone out.
- **Safe defaults:** every endpoint requires a signed-in user unless it opts out, per-endpoint throttling, and limits on
  code attempts.
- **Schema first:** drf-spectacular generates the OpenAPI schema from the serializers, and the app's TypeScript types
  are generated from that schema, never written by hand.
- **Missions and sharing:** missions created offline on the phone are uploaded in all-or-nothing batches. Owners invite
  people by public ID, members add map items and overlays, removed members keep a local copy, and every change lands in a
  per-mission event log. Refused uploads and operations the server set aside are stored whole, never dropped.
- **Admin:** a Django admin built on Unfold, served from a configurable path.

## Endpoints

All under `/api/v1/`. Every one needs a signed-in user with a confirmed email; the full contract is at `/api/docs/`.

| Endpoint | What |
| --- | --- |
| `POST sync/upload/` | Apply a batch of PUT/PATCH/DELETE operations on missions, map items, overlays and links. 200 (with any `set_aside`), 413 split and resend, 422 refused and stored |
| `GET`, `POST missions/{id}/invites/`, `DELETE missions/{id}/invites/{invite_id}/` | Pending invites, invite a user by public ID, or withdraw an invite |
| `GET invites/`, `POST invites/{id}/accept/`, `POST invites/{id}/decline/` | Your pending invites |
| `GET missions/{id}/members/` | Active members |
| `POST missions/{id}/leave/` | Leave a mission |
| `POST missions/{id}/members/{public_id}/remove/` | Owner removes a member (they keep a local copy unless `force` is set) |
| `GET missions/{id}/events/` | The mission event log, newest first, cursor paginated |
| `GET departures/`, `POST departures/{id}/ack/` | Missions you left or were removed from, and acknowledging them |

## Built with

- Python 3.13, [Django](https://www.djangoproject.com) 6 and [Django REST Framework](https://www.django-rest-framework.org)
- PostgreSQL 17 (SQLite for local tests), [uv](https://docs.astral.sh/uv/) for dependencies
- [drf-spectacular](https://drf-spectacular.readthedocs.io) for the OpenAPI schema and docs, PyJWT for tokens
- pytest and Ruff, with 220+ tests
- Docker, deployed on DigitalOcean App Platform with a managed Postgres database

[`AGENTS.md`](AGENTS.md) has the project layout, commands and rules.

## Quick start

```sh
uv sync
DJANGO_DEBUG=true uv run python manage.py migrate
DJANGO_DEBUG=true uv run python manage.py runserver 8080
# or, with Postgres:
docker compose up --build
```

Visit http://localhost:8080/api/v1/health/ and http://localhost:8080/api/docs/.

## Checks

```sh
uv run ruff check .
uv run ruff format --check .
uv run python manage.py makemigrations --check --dry-run
uv run pytest
```

## Deploy (DigitalOcean App Platform)

1. Push this repo to GitHub and set `github.repo` in `.do/app.yaml`.
2. Set `databases[0].cluster_name` to your managed Postgres cluster.
3. `doctl apps create --spec .do/app.yaml`, then set the encrypted env vars `DJANGO_SECRET_KEY`,
   `JWT_PRIVATE_KEY` (on `web`, `migrate` and `purge-deleted-accounts`) and `EMAIL_HOST_PASSWORD` (the Resend API key).
4. Set `DJANGO_ADMIN_PATH` to a less obvious path and `DEFAULT_FROM_EMAIL` to a sender on your Resend domain.

`DRF_NUM_PROXIES` is `1` on App Platform (trust the one proxy-appended `X-Forwarded-For` entry for
throttling) and `0` locally. Do not set it higher than the number of proxies in front of the app.

## Accounts and auth setup

### Local

`docker compose up --build` runs migrations and `createcachetable`, signs tokens with a generated dev
key in `.jwt-dev-key.pem` (git-ignored, written into the bind-mounted repo as the container's
non-root user; on Linux hosts make the repo directory writable by uid 1000, or set
`JWT_PRIVATE_KEY`), and prints emails (confirmation and reset codes) to `docker compose logs web`.

### Signing key (production)

```sh
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out jwt.pem
# one-line value for JWT_PRIVATE_KEY:
awk 'NF {sub(/\r/, ""); printf "%s\\n", $0}' jwt.pem
```

Store it as the `JWT_PRIVATE_KEY` SECRET. Delete `jwt.pem` once it is stored.

Rotating the key (current becomes previous):

1. Extract the current public key: `openssl pkey -in old.pem -pubout`, and note the current `JWT_KEY_ID`.
2. Generate a new private key. Set `JWT_PRIVATE_KEY` to it and `JWT_KEY_ID` to a new id (`rtap-2`).
3. Set `JWT_PREVIOUS_PUBLIC_KEY` (the old public key, `\n` for newlines) and `JWT_PREVIOUS_KEY_ID` (the old id).
4. Deploy. Tokens signed by the old key keep verifying; new ones use the new key.
5. After the longest-lived token signed by the old key has expired (access tokens: 15 minutes,
   refresh tokens: 180 days of inactivity), remove the two `JWT_PREVIOUS_*` vars.

### Email (Resend)

Emails go through Resend's SMTP server. Set `EMAIL_HOST_PASSWORD` to a Resend API key (SECRET,
"Sending access" is enough) and `DEFAULT_FROM_EMAIL` to a sender on a domain verified in Resend.
Host, port, user and TLS default to `smtp.resend.com`, `2587` (DigitalOcean may block 587 and 465
outbound), `resend` and on. Locally, emails print to the logs instead (console backend).

The emails (`accounts/templates/accounts/email/`) share `base.html`, in the app's dark theme, and each
has a plain-text version with the same words. With `DJANGO_DEBUG` on, preview them at
http://localhost:8080/dev/emails/ (desktop and phone widths, and the plain text).

To check sending works and see them in a real inbox, `python manage.py send_test_email <address>
[--email confirm_email|reset_password|deletion_scheduled]` sends them with sample values through the
app's backend (on App Platform: the app's Console tab, web). A failure is shown, not just logged.
Locally the app's emails only print, so add `--smtp` to really send: put `EMAIL_HOST_PASSWORD=re_...`
(a Resend API key) in `api/.env` (git-ignored), `docker compose up -d`, then
`docker compose exec web python manage.py send_test_email <address> --smtp`.

### First superuser

```sh
docker compose exec web python manage.py createsuperuser   # local
# production: run from the App Platform console of the web component
python manage.py createsuperuser
```

The admin is at `/<DJANGO_ADMIN_PATH>` (default `/admin/`).

### Purging deleted accounts

Accounts requested for deletion are removed for good after `ACCOUNT_DELETION_DAYS` (30). On App
Platform the `purge-deleted-accounts` scheduled job (`kind: SCHEDULED`, daily 03:17 UTC; see
https://docs.digitalocean.com/products/app-platform/reference/app-spec/) runs
`python manage.py purge_deleted_accounts`. Locally, run it by hand:

```sh
docker compose exec web python manage.py purge_deleted_accounts
```

The same job then runs `prune_deleted_rows` (deleted-row ids older than the site setting
`deleted_ids_retention_days`) and `prune_events` (mission events received more than the site
setting `event_retention_days` ago, 30 by default, at least 7), then `end_idle_missions` (fills
in when idle missions ended; an idle mission already stops running without it). Run them by hand
the same way.

### Resetting dev data (local only)

`reset_dev_data` deletes every mission and everything in it, including deleted-mission records,
so the app's dev fixtures (which reuse their ids) can be uploaded again. Accounts, subscriptions,
legal documents and site settings stay; `--accounts` also deletes every account that isn't staff.
It refuses unless `DJANGO_DEBUG` is on and asks first (`--yes` skips the question). Phones that
sync receive the deletions and empty too.

```sh
scripts/reset-dev-data.sh             # asks first; add --yes to skip, --accounts for accounts too
```

It runs `docker compose exec web python manage.py reset_dev_data` with any flags you pass.

To start over with the fixtures on a phone: reset the server, then on the phone Dev → Fresh
install, Dev → Reset to fixtures (signed out), sign in and add the device's missions. With the
test subscription on, they upload; other phones signed in to the account download them.

### Keeping accounts across a wipe (local only)

`dev_accounts save` writes every account to `.dev-data/accounts.json` (git-ignored: it holds
emails and password hashes): ids, public IDs, passwords, callsigns, admin flags, subscriptions,
sign-in sessions and agreed Terms (matched by version, since a fresh database gives the documents
new ids). `dev_accounts load` puts them back, skipping any email already on the server. Both refuse
unless `DJANGO_DEBUG` is on.

```sh
scripts/save-dev-accounts.sh   # after creating or changing accounts
scripts/load-dev-accounts.sh   # after a wipe; waits for the migrations on a fresh database
```

Which you need depends on how much you wipe. Run the server steps back to back: a phone that
reaches the server while its account is gone is signed out.

- **Missions only:** `scripts/reset-dev-data.sh`. Accounts stay, so nothing to reload. Phones that
  sync receive the deletions.
- **Missions and accounts:** `scripts/save-dev-accounts.sh` (if accounts changed),
  `scripts/reset-dev-data.sh --accounts`, `scripts/load-dev-accounts.sh`. Staff accounts are never
  deleted, so load skips them.
- **The whole database** (the `pgdata` volume, which also holds PowerSync's storage):
  `scripts/save-dev-accounts.sh`, wipe and `docker compose up`, then `scripts/load-dev-accounts.sh`.
  The dev signing key is a file in this folder, so it survives and restored sessions stay valid. On
  each phone, Dev → Fresh install so it doesn't keep missions the server no longer has, then sign
  in with the same email and password.

## Database backups and point-in-time restore

The managed Postgres cluster holds every mission, so know how to get it back before you need to. DigitalOcean takes a
daily backup of each managed database and also keeps the write-ahead log, which allows point-in-time recovery within the
retention window of your plan (see the DigitalOcean managed database docs for the current window).

Restore to a new cluster (the original is never overwritten):

1. In the DigitalOcean control panel open **Databases**, choose the cluster, then the **Backups** tab (or **Actions >
   Restore from backup**).
2. Pick a daily backup, or a point in time within the retention window, and name the new cluster. Choose the same
   region and a plan at least as large.
3. Wait for the new cluster to finish provisioning, then check the data: connect with `psql` using the new cluster's
   connection string and compare counts of `missions`, `map_items` and `mission_members` against what you expect.
4. To switch the app over, set `databases[0].cluster_name` in `.do/app.yaml` to the new cluster (or update the
   `DATABASE_URL` it provides), redeploy, and check `/api/v1/health/`. Keep the old cluster until you are sure.
5. Add the new cluster's trusted sources and any connection pool or sync replication settings the old one had, since a
   restore does not copy them.

To recover a few rows rather than the whole database, restore to a new cluster, copy the rows out (`pg_dump` of the
tables you need) and load them into the live database. Test a restore from time to time.

## License

Copyright © 2026 Eratas Software LLC. All rights reserved. The source is public to read, not open source: see
[LICENSE](LICENSE).
