# rtap API

Django REST Framework backend for rtap. See `AGENTS.md` for stack, layout and commands.

## Quick start

```sh
uv sync
DJANGO_DEBUG=true uv run python manage.py migrate
DJANGO_DEBUG=true uv run python manage.py runserver 8080
# or, with Postgres:
docker compose up --build
```

Visit http://localhost:8080/api/v1/health/ and http://localhost:8080/api/docs/.

## Deploy (DigitalOcean App Platform)

1. Push this repo to GitHub and set `github.repo` in `.do/app.yaml`.
2. Set `databases[0].cluster_name` to your managed Postgres cluster.
3. `doctl apps create --spec .do/app.yaml`, then set `DJANGO_SECRET_KEY` as an encrypted env var.
