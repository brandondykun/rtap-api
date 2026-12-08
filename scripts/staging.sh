#!/usr/bin/env bash
# Turn the staging API on or off: App Platform's archive (no charge for the app's components while off;
# its database cluster keeps running and keeps its data). Needs doctl, signed in (doctl auth init).
#
#   scripts/staging.sh up       # restore it and wait until it's live (a new deploy, a few minutes)
#   scripts/staging.sh down     # archive it: the URL shows an offline page
#   scripts/staging.sh status   # on or off, and the latest deploy
#
# It edits the app's live spec (doctl apps spec get), not .do/staging.yaml, so the secrets set in the
# console are kept as they are.
set -euo pipefail

APP_NAME=rtap-api-staging

command -v doctl >/dev/null || { echo "doctl isn't installed: brew install doctl, then doctl auth init" >&2; exit 1; }

app_id=$(doctl apps list --format ID,Spec.Name --no-header | awk -v n="$APP_NAME" '$2 == n { print $1 }')
[ -n "$app_id" ] || { echo "No app named $APP_NAME. Create it first: see docs/deploy.md in the root repo." >&2; exit 1; }

archived() {
  doctl apps spec get "$app_id" --format json | python3 -c 'import json,sys; print(json.load(sys.stdin).get("maintenance", {}).get("archive", False))'
}

latest_deploy() {
  doctl apps list-deployments "$app_id" --format Phase,Progress,Created --no-header | head -1
}

set_archive() {
  local spec
  spec=$(mktemp -t staging-spec.XXXXXX)
  trap 'rm -f "$spec"' RETURN
  doctl apps spec get "$app_id" --format json \
    | python3 -c 'import json,sys; s=json.load(sys.stdin); s.setdefault("maintenance", {})["archive"] = sys.argv[1] == "true"; json.dump(s, sys.stdout)' "$1" \
    > "$spec"
  doctl apps update "$app_id" --spec "$spec" --format ID --no-header >/dev/null
}

wait_for_deploy() {
  local phase
  echo "Waiting for the deploy (checks every 15 s)..."
  sleep 10
  while true; do
    phase=$(latest_deploy | awk '{ print $1 }')
    case "$phase" in
      ACTIVE) echo "Done."; return 0 ;;
      ERROR | CANCELED) echo "The deploy ended with $phase. Check its logs in the DigitalOcean console." >&2; return 1 ;;
      *) echo "  $phase"; sleep 15 ;;
    esac
  done
}

case "${1:-}" in
  up)
    if [ "$(archived)" = "False" ]; then echo "Staging is already on."; exit 0; fi
    set_archive false
    wait_for_deploy
    echo "Staging is on: $(doctl apps get "$app_id" --format DefaultIngress --no-header)"
    ;;
  down)
    if [ "$(archived)" = "True" ]; then echo "Staging is already off."; exit 0; fi
    set_archive true
    wait_for_deploy
    echo "Staging is off (archived). Its database is still running; scripts/staging.sh up to turn it on."
    ;;
  status)
    if [ "$(archived)" = "True" ]; then echo "Staging is off (archived)."; else echo "Staging is on."; fi
    echo "Latest deploy: $(latest_deploy)"
    ;;
  *)
    echo "Usage: scripts/staging.sh up|down|status" >&2
    exit 2
    ;;
esac
