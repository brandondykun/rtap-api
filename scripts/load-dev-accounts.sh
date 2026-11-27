#!/usr/bin/env bash
# Local development only: puts back the accounts saved by scripts/save-dev-accounts.sh. Accounts whose email is already
# on the server are skipped, so it is safe to run twice. Run it right after `docker compose up`: on a fresh database it
# waits for the server's migrations to finish first.
set -euo pipefail

cd "$(dirname "$0")/.."
if [ -z "$(docker compose ps --status running --quiet web 2>/dev/null)" ]; then
  echo "The local server isn't running. Start it with: docker compose up" >&2
  exit 1
fi
if [ ! -f .dev-data/accounts.json ]; then
  echo "No saved accounts in .dev-data/accounts.json. Save them first with: scripts/save-dev-accounts.sh" >&2
  exit 1
fi
# The web container migrates before it serves; loading into a half-built database would fail.
for _ in $(seq 1 60); do
  if docker compose exec -T web python manage.py migrate --check >/dev/null 2>&1; then
    exec docker compose exec -T web python manage.py dev_accounts load "$@"
  fi
  sleep 1
done
echo "The server's database still isn't migrated after a minute. Check: docker compose logs web" >&2
exit 1
