#!/usr/bin/env bash
# Local development only: saves every account on the local server (ids, public IDs, passwords, callsigns, admin flags,
# subscriptions, sign-in sessions, agreed Terms) to .dev-data/accounts.json (git-ignored), for
# scripts/load-dev-accounts.sh to put back after the database is wiped. Run while `docker compose up` is running.
set -euo pipefail

cd "$(dirname "$0")/.."
if [ -z "$(docker compose ps --status running --quiet web 2>/dev/null)" ]; then
  echo "The local server isn't running. Start it with: docker compose up" >&2
  exit 1
fi
exec docker compose exec -T web python manage.py dev_accounts save "$@"
