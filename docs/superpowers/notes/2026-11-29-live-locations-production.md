# Live locations in production

What production needs for the live locations websocket. Local setup: `.env.example` and `docker-compose.yml` (the `redis` service).

- **Redis:** a managed database in `.do/app.yaml` (`redis`, engine `VALKEY`). Valkey is the Redis-compatible engine DigitalOcean now offers for new managed clusters, and `channels_redis` and the position store speak the same protocol. If your account can't create Valkey, change `engine` to `REDIS`. Set a real `cluster_name` (or attach an existing cluster). Its `${redis.DATABASE_URL}` binding is a `rediss://` (TLS) URL.
- **REDIS_URL:** wired to that binding on `web`, `live`, and the `migrate` and `purge-deleted-accounts` jobs, the same way `DATABASE_URL` is wired.
- **live component:** same `Dockerfile`, run with `uvicorn config.asgi:application --host 0.0.0.0 --port ${PORT:-8080}`, routed only at `/ws` (everything else stays on `web`). Health check is TCP on port 8080. It carries the same env as `web` that Django needs to boot (secret key, allowed hosts, `DATABASE_URL`, `JWT_PRIVATE_KEY` as a runtime SECRET, JWT settings), so set the encrypted `DJANGO_SECRET_KEY` and `JWT_PRIVATE_KEY` values on it too.
- **LIVE_LOCATIONS_ENABLED:** `"false"` in the spec, on `web` and `live`. Keep it false until the updated Privacy Policy that covers sharing live location is published (see the Privacy update note); then set it to `"true"` on both and redeploy.
- **Check:** with the setting on, `wss://<host>/ws/v1/live/?mission=<mission id>` with a bad or missing token must be refused with close code 4001. With it off, the endpoint is not served. Also confirm `https://<host>/api/v1/health/` still answers from `web`.
- **Cache:** stays on the database cache table (`CACHE_URL` unset) on purpose. Throttling works across several instances through Postgres, so Redis is used only for live locations.
- **Routing:** `web` is routed at `/` and `live` at `/ws` explicitly; App Platform sends `/ws` to the longer matching prefix.
- **TLS to Valkey:** the binding is `rediss://`, and the client verifies the certificate by default. DigitalOcean managed databases use a certificate from their own CA, so if `live` or `web` can't connect (SSL certificate verify errors in the logs), check that first. Don't switch verification off without deciding it on purpose; prefer trusting DigitalOcean's CA.
- **Scaling:** `live` can go past one instance because the Redis channel layer already carries messages between instances.
