#!/usr/bin/env bash
# Local development only: clears every mission on the local server (see `reset_dev_data`).
# Run from anywhere while `docker compose up` is running. Extra flags pass through:
#   scripts/reset-dev-data.sh            asks first
#   scripts/reset-dev-data.sh --yes      no question
#   scripts/reset-dev-data.sh --accounts also deletes every account that isn't staff
set -euo pipefail

cd "$(dirname "$0")/.."
if [ -z "$(docker compose ps --status running --quiet web 2>/dev/null)" ]; then
  echo "The local server isn't running. Start it with: docker compose up" >&2
  exit 1
fi
exec docker compose exec web python manage.py reset_dev_data "$@"
