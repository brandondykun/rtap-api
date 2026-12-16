#!/usr/bin/env bash
# Runs the PowerSync CLI against one PowerSync Cloud instance: staging (Free plan) or production (Free at launch, Pro once upgraded).
#
#   scripts/powersync-cloud.sh staging validate
#   scripts/powersync-cloud.sh staging deploy sync-config      # after a sync-config.yaml change
#   scripts/powersync-cloud.sh staging deploy service-config   # connection or auth changes
#   scripts/powersync-cloud.sh production deploy sync-config   # staging first, always
#
# Reads that environment's settings from the git-ignored .env.powersync.<env> (copy
# powersync-cloud/<env>.env.example) and runs the pinned CLI on the powersync-cloud/ folder, whose
# sync-config.yaml is the same file local development uses (powersync/sync-config.yaml).
set -euo pipefail

CLI_VERSION=0.10.7
cd "$(dirname "$0")/.."

env_name="${1:-}"
if [[ "$env_name" != staging && "$env_name" != production ]] || [[ $# -lt 2 ]]; then
  echo "Usage: scripts/powersync-cloud.sh staging|production <powersync command...>" >&2
  exit 2
fi
shift

env_file=".env.powersync.$env_name"
if [[ ! -f "$env_file" ]]; then
  echo "Missing $env_file: copy powersync-cloud/$env_name.env.example and fill it in." >&2
  exit 1
fi
set -a
# shellcheck disable=SC1090
source "$env_file"
set +a

# The CA certificate is read from its file, so the multi-line PEM never sits in the env file.
if [[ -n "${PS_PG_CA_FILE:-}" ]]; then
  PS_PG_CA="$(cat "$PS_PG_CA_FILE")"
  export PS_PG_CA
fi

# Production deploys and destructive commands ask first.
if [[ "$env_name" == production ]] && [[ "$*" =~ (deploy|destroy|stop|compact|link|pull) ]]; then
  read -r -p "Run 'powersync $*' on PRODUCTION (instance ${PS_INSTANCE_ID:-unlinked})? Type yes: " answer
  [[ "$answer" == yes ]] || { echo "Cancelled."; exit 1; }
fi

exec npx -y "powersync@$CLI_VERSION" "$@" --directory=powersync-cloud
