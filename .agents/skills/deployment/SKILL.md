---
name: deployment
description: Use whenever you touch the Dockerfile, docker-compose.yml, .do/app.yaml, settings that differ between environments, environment variables, static files, or anything about running the API locally or on DigitalOcean App Platform.
---

# Deployment and environments

## Local

`docker compose up --build` runs Postgres 17 (`db`, host port 5432, user/password/db `rtap`) and
the app (`web`, http://localhost:8080) with Django's dev server. The repo is mounted at `/app`, so
code changes reload without a rebuild; rebuild after changing dependencies.
`docker compose down -v` also wipes the database.

## Image

The `Dockerfile` installs locked dependencies with uv into `/opt/venv` (runtime only; compose passes
`INSTALL_DEV=true` so the local image can run pytest and ruff), runs `collectstatic`, and
serves with gunicorn on `$PORT` (default 8080) as a non-root user. Keep it the single image used by
compose, App Platform's web service and the migrate job.

## App Platform (`.do/app.yaml`)

- `web` service builds from the `Dockerfile`, health check `/api/v1/health/` (checks the database).
- `migrate` PRE_DEPLOY job runs `python manage.py migrate --noinput` before each release; a failed
  migration stops the deploy (see `migrations` skill).
- `DATABASE_URL` comes from the attached managed database (`${db.DATABASE_URL}`).
- `DJANGO_SECRET_KEY` is an encrypted secret set in the console, never in the spec or the repo.
- App Platform terminates TLS and redirects HTTP. Do not enable `SECURE_SSL_REDIRECT`; it breaks the
  internal health check.
- Apply spec changes with `doctl apps update <app-id> --spec .do/app.yaml`.

## Environment variables

Current: `DJANGO_DEBUG`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`,
`DJANGO_CSRF_TRUSTED_ORIGINS`, `DATABASE_URL`, `DJANGO_LOG_LEVEL`, `PORT`, `WEB_CONCURRENCY`,
`DRF_NUM_PROXIES`.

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
