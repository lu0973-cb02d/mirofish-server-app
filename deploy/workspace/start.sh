#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
[[ $# == 3 && $1 =~ ^[a-z][a-z0-9-]+$ && $2 =~ ^[a-z0-9.-]+$ && $3 =~ ^[1-9][0-9]{3,4}$ && $3 -le 65535 ]] || {
  echo "Usage: bash start.sh workspace domain loopback-port" >&2
  exit 2
}
export MF_HOST="$2" MF_PORT="$3"
compose=(docker compose -p "mf-$1")
"${compose[@]}" build studio
if ! "${compose[@]}" run --rm --no-deps studio local_studio.remote_auth set-password; then
  exit 1
fi
"${compose[@]}" up -d --wait --force-recreate
printf 'HTTPS reverse proxy target for %s is 127.0.0.1:%s (preserve Host)\n' "$2" "$3"
