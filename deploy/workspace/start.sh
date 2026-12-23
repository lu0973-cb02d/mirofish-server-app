#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
skip_model=0
if [[ $# == 4 && $4 == --skip-model ]]; then skip_model=1; set -- "$1" "$2" "$3"; fi
[[ $# == 3 && $1 =~ ^[a-z][a-z0-9-]+$ && $2 =~ ^[a-z0-9.-]+$ && $3 =~ ^[1-9][0-9]{3,4}$ && $3 -le 65535 ]] || {
  echo "Usage: bash start.sh workspace domain loopback-port [--skip-model]" >&2
  exit 2
}
export MF_HOST="$2" MF_PORT="$3"
compose=(docker compose -p "mf-$1")
"${compose[@]}" build studio
if ! "${compose[@]}" run --rm --no-deps studio local_studio.remote_auth set-password; then
  exit 1
fi
if [[ $skip_model == 0 ]]; then
  echo "下载推荐模型（约 1.1 GB，已下载过会很快结束）…"
  if ! "${compose[@]}" run --rm --no-deps --entrypoint /app/backend/.venv/bin/python studio backend/scripts/recsys_model.py --download; then
    echo "推荐模型没有下载成功，推演会改用不需要下载的推荐方式。可以先执行 export HF_ENDPOINT=<镜像地址>，再重新运行本脚本。" >&2
  fi
fi
"${compose[@]}" up -d --wait --force-recreate
printf 'HTTPS reverse proxy target for %s is 127.0.0.1:%s (preserve Host)\n' "$2" "$3"
