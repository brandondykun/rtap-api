---
name: deployment
description: Use whenever you touch the Dockerfile, docker-compose.yml, .do/app.yaml, settings that differ between environments, environment variables, static files, or anything about running the API locally or on DigitalOcean App Platform.
---

# Deployment and environments

## Local

`docker compose up --build` runs Postgres 17 (`db`, host port 5432, user/password/db `rtap`) and
the app (`web`, http://localhost:8080) with Django's dev server. The repo is mounted at `/app`, so
code changes reload without a rebuild; rebuild after changing dependencies.
`docker compose down -v` also wipes the database. Locally there is no `JWT_PRIVATE_KEY`: a dev key is
generated in `.jwt-dev-key.pem` and emails print to the `web` log.

## Image

The `Dockerfile` installs locked dependencies with uv into `/opt/venv` (runtime only; compose passes
`INSTALL_DEV=true` so the local image can run pytest and ruff), runs `collectstatic`, and
serves with gunicorn on `$PORT` (default 8080) as a non-root user. Keep it the single image used by
compose, App Platform's web service and the migrate job.

## App Platform (`.do/app.yaml`)

- `web` service builds from the `Dockerfile`, health check `/api/v1/health/` (checks the database).
- `migrate` PRE_DEPLOY job runs `python manage.py migrate --noinput` before each release; a failed
  migration stops the deploy (see `migrations` skill).
- `migrate` also runs `createcachetable` (throttle counters use the database cache). Settings raise
  at import without `JWT_PRIVATE_KEY` (unless `JWT_ALLOW_DEV_KEY` is on), so every job needs it.
- `purge-deleted-accounts` is a `kind: SCHEDULED` job (daily cron, UTC) running
  `python manage.py purge_deleted_accounts`; it needs `DJANGO_SECRET_KEY`, `DATABASE_URL`,
  `JWT_PRIVATE_KEY`. It deletes accounts past their stored due date, so it does not read
  `ACCOUNT_DELETION_DAYS`; that one belongs on `web`, where deletions are scheduled.
- `JWT_PRIVATE_KEY` is a `SECRET` with `scope: RUN_TIME` on `web`, `migrate` and
  `purge-deleted-accounts`: settings need it at runtime, the Docker build never does.
- `DRF_NUM_PROXIES` is 1 on App Platform, 0 locally.
- `DATABASE_URL` comes from the attached managed database (`${db.DATABASE_URL}`).
- `DJANGO_SECRET_KEY` is an encrypted secret set in the console, never in the spec or the repo.
- App Platform terminates TLS and redirects HTTP. Do not enable `SECURE_SSL_REDIRECT`; it breaks the
  internal health check.
- Apply spec changes with `doctl apps update <app-id> --spec .do/app.yaml`.

## Environment variables

Current: `DJANGO_DEBUG`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`,
`DJANGO_CSRF_TRUSTED_ORIGINS`, `DATABASE_URL`, `DJANGO_LOG_LEVEL`, `PORT`, `WEB_CONCURRENCY`,
`DRF_NUM_PROXIES`, `JWT_PRIVATE_KEY`, `JWT_KEY_ID`, `JWT_PREVIOUS_PUBLIC_KEY`, `JWT_PREVIOUS_KEY_ID`,
`JWT_AUDIENCE`, `JWT_ISSUER`, `JWT_ALLOW_DEV_KEY`, `AUTH_ACCESS_TOKEN_MINUTES`,
`AUTH_REFRESH_INACTIVITY_DAYS`, `AUTH_REFRESH_GRACE_SECONDS`, `ACCOUNT_DELETION_DAYS`,
`EMAIL_BACKEND`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`,
`EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`, `CACHE_URL`, `DJANGO_ADMIN_PATH`.

Adding one means updating, in the same commit:

1. `config/settings.py` — read it with `os.environ` / `env_bool` / `env_list`, with a safe default or
   a startup error if it is required in production.
2. `.env.example` — document it.
3. `docker-compose.yml` — a local value.
4. `.do/app.yaml` — the production value, `type: SECRET` for secrets, and on the `migrate` job too
   if migrations need it.
5. The list above.

Never commit secrets. `.env` is git-ignored.

## Before deploying

`DJANGO_DEBUG=false DJANGO_SECRET_KEY=x uv run python manage.py check --deploy` must report no
issues, and `docker compose build` must succeed.
