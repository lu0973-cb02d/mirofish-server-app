#!/bin/bash
# 在服务器上以 root 运行：bash install.sh <代码压缩包> [公网域名] [选项]
# 一般不用直接运行它：同目录的 get.sh 会从 GitHub 下载代码再调用它。
# 只安装/更新 MiroFish：对外用 8443 端口，不占用 443，不改动服务器上的其他网站。
# 更新时不写域名就沿用原来的。域名还没有证书时，会当场用 certbot 申请。
#   --force           有任务在跑也直接更新
#   --skip-model      不下载推荐模型（约 1.1 GB）
#   --restore <文件>  放回整机备份（mirofish backup 生成的），只用在还没有数据的服务器上
# 有显卡的机器可设置 MIROFISH_TORCH_INDEX（如 https://download.pytorch.org/whl/cu128），
# 设置一次后会记住；设为 none 则改回 CPU 版。
set -euo pipefail

# ROOT 只给测试用：让脚本在临时目录里跑，不碰真实的系统目录
ROOT="${ROOT:-}"
HEALTH_TIMEOUT="${HEALTH_TIMEOUT:-60}"
OPT="$ROOT/opt/mirofish"
APP="$OPT/app"
NEW="$OPT/app.new"
ETC="$ROOT/etc/mirofish"
STATE="$ROOT/var/lib/mirofish"
NGX="$ROOT/etc/nginx"
UNIT="$ROOT/etc/systemd/system/mirofish-studio.service"
USAGE="用法：bash install.sh <代码压缩包> [公网域名] [--force] [--skip-model] [--restore <备份文件>]"

BUNDLE="" NAME="" FORCE=0 SKIP_MODEL=0 RESTORE=""
WORK="" PREV="" TORCH_INDEX=""
NGINX_CHANGED=0 SWITCHING=0 NEW_IN_PLACE=0 COMMITTED=0 TASKS_CONFIRMED=0

die() { echo "错误：$*" >&2; exit 1; }
warn() { echo "注意：$*" >&2; }
say() { echo "==> $*"; }

# 上次安装时用的域名
installed_name() {
  [ ! -f "$ETC/studio.env" ] || sed -n '/^MIROFISH_PUBLIC_HOSTS=/{s/^[^=]*=\([^:,]*\).*/\1/p;q;}' "$ETC/studio.env"
}

parse_args() {
  local positional=()
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --force) FORCE=1 ;;
      --skip-model) SKIP_MODEL=1 ;;
      --restore) [ "$#" -gt 1 ] || die "--restore 后面要写备份文件。$USAGE"; RESTORE="$2"; shift ;;
      -*) die "不认识的参数 $1。$USAGE" ;;
      *) positional+=("$1") ;;
    esac
    shift
  done
  case "${#positional[@]}" in
    1) NAME="$(installed_name)"; [ -n "$NAME" ] || die "缺少参数，第一次安装要写域名。$USAGE" ;;
    2) NAME="${positional[1]}" ;;
    *) die "缺少参数或参数太多。$USAGE" ;;
  esac
  BUNDLE="${positional[0]}"
}

has_certificate() {
  local cert="$ROOT/etc/letsencrypt/live/$NAME"
  [[ -f $cert/fullchain.pem && -f $cert/privkey.pem ]]
}

check_inputs() {
  local label='[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?'
  local domain="^($label\\.)+([A-Za-z]{2,63}|xn--[A-Za-z0-9-]+)\$"
  [ -n "$ROOT" ] || [ "$(id -u)" = 0 ] || die "请用 root 运行（例如在命令前加 sudo）。"
  [ -f "$BUNDLE" ] || die "找不到代码压缩包 $BUNDLE，请先把它传到服务器上，再写对路径。"
  [[ $NAME =~ $domain ]] || die "域名 $NAME 格式不对，只写域名本身，例如 mf.example.com（不带 https:// 和端口）。"
  has_certificate || [ -t 0 ] ||
    die "没有找到 /etc/letsencrypt/live/$NAME/ 里的证书，请先运行 certbot certonly --standalone -d $NAME 申请证书。"
  command -v python3 >/dev/null || die "缺少 python3，请先运行 apt-get install -y python3。"
  [ -z "$RESTORE" ] || check_restore
}

check_restore() {
  local count
  [ -f "$RESTORE" ] || die "找不到备份文件 $RESTORE。"
  # vault 里是解开 API 密钥用的钥匙，必须和数据一起换
  [ -z "$(find "$STATE/data" "$STATE/vault" -mindepth 1 -print -quit 2>/dev/null)" ] ||
    die "这台服务器上已经有数据，不会用备份盖掉它。如果是上一次放回的，去掉 --restore 再运行；想换成备份里的，先把 /var/lib/mirofish 里的 data 和 vault 都移到别处。"
  count="$(tar -tzf "$RESTORE" 2>/dev/null | grep -cE '^(\./)?var/lib/mirofish/data/')" || true
  [ "${count:-0}" -gt 0 ] || die "$RESTORE 不是整机备份，里面没有 var/lib/mirofish/data。"
}

# certbot 会自己问邮箱和服务条款，所以只在有人守着终端时申请
ensure_certificate() {
  has_certificate && return 0
  say "申请 $NAME 的 HTTPS 证书"
  if ! command -v certbot >/dev/null; then
    apt-get update -y
    DEBIAN_FRONTEND=noninteractive apt-get install -y certbot
  fi
  certbot certonly --standalone -d "$NAME" && has_certificate ||
    die "证书没有申请成功。请确认域名已经指向这台服务器，80 端口没有被占用或被防火墙拦住，再运行一次。80 端口上已经有网站时，先装 python3-certbot-nginx，再运行 certbot certonly --nginx -d $NAME。"
}

# 输出正在跑的任务数和还能采访角色的推演数。任务记录和写图谱都是引擎进程里的线程，服务没在运行时它们一定不在跑。
count_running_tasks() {
  local active=0
  if systemctl is-active --quiet mirofish-studio 2>/dev/null; then active=1; fi
  python3 -I - "$STATE/data/backend/uploads" "$active" <<'PY'
import json, os, sys
from pathlib import Path

uploads, active = Path(sys.argv[1]), sys.argv[2] == "1"

def read(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}

def alive(pid):
    if type(pid) is not int or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True

count = interviews = 0
for path in uploads.glob("simulations/*/run_state.json"):
    state = read(path)
    status = state.get("runner_status")
    # 整理、补写图谱时推演进程已经退出，不能只看进程号
    if ((status == "stopping" and active)
            or (status in ("starting", "running", "paused", "stopping") and alive(state.get("process_pid")))):
        count += 1
    elif read(path.with_name("env_status.json")).get("status") == "alive" and alive(state.get("process_pid")):
        interviews += 1
if active:
    count += sum(read(p).get("status") in ("pending", "processing") for p in uploads.glob("tasks/*.json"))
print(count, interviews)
PY
}

check_running_tasks() {
  [ "$TASKS_CONFIRMED" = 0 ] || return 0
  local count interviews answer=""
  count="$(count_running_tasks)" || die "无法检查是否有任务在运行。"
  interviews="${count#* }" count="${count% *}"
  # WORK 有值说明是第二次检查，不重复提醒
  [ "$interviews" = 0 ] || [ -n "$WORK" ] || warn "有 $interviews 场推演现在还能采访角色，更新后要重新推演才能再采访。"
  [ "$count" != 0 ] || return 0
  if [ "$FORCE" = 1 ]; then
    warn "有 $count 个任务正在运行，按 --force 继续更新。"
  elif [ -t 0 ]; then
    read -r -p "有 $count 个任务正在运行，更新会中断它们，已完成的部分会保留。继续？[y/N] " answer || true
    [[ $answer == [yY] ]] || die "已取消更新。"
  else
    die "有 $count 个任务正在运行，更新会中断它们。请等任务结束后再运行，或者在命令后加 --force。"
  fi
  TASKS_CONFIRMED=1
}

prepare_system() {
  id mirofish >/dev/null 2>&1 || useradd --system --home /var/lib/mirofish --shell /usr/sbin/nologin mirofish
  mkdir -p "$STATE/data" "$STATE/vault" "$OPT" "$OPT/python" "$ETC"
  chown mirofish:mirofish "$STATE" "$STATE/data" "$STATE/vault"
  chmod 700 "$STATE" "$STATE/data" "$STATE/vault"
  chmod 755 "$OPT" "$ETC"
  command -v uv >/dev/null ||
    { curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin INSTALLER_NO_MODIFY_PATH=1 sh; }
  export UV_PYTHON_INSTALL_DIR="$OPT/python" UV_CACHE_DIR="$OPT/uv-cache"
  # 每个版本的依赖都硬链接到同一份缓存，比把旧的 .venv 整个复制一遍省几个 GB
  export UV_LINK_MODE=hardlink
}

unpack() {
  rm -rf -- "$NEW" "$OPT/app.failed"
  mkdir -p "$NEW"
  tar -xzf "$BUNDLE" -C "$NEW" || die "压缩包解不开，请重新打包上传。"
  # GitHub 打的包把代码放在一层目录里
  local inner=("$NEW"/*)
  if [ "${#inner[@]}" = 1 ] && [ -d "${inner[0]}/backend" ]; then
    rm -rf -- "$OPT/app.inner"
    mv "${inner[0]}" "$OPT/app.inner"
    rm -rf -- "$NEW"
    mv "$OPT/app.inner" "$NEW"
  fi
  [[ -f $NEW/backend/pyproject.toml && -d $NEW/local_studio && -f $NEW/deploy/server/nginx-mirofish.conf ]] ||
    die "压缩包里缺少 backend、local_studio 或 deploy，请在项目根目录打包。"
}

choose_torch_index() {
  TORCH_INDEX="${MIROFISH_TORCH_INDEX:-}"
  if [ -z "$TORCH_INDEX" ] && [ -f "$ETC/torch-index" ]; then TORCH_INDEX="$(cat "$ETC/torch-index")"; fi
  case "$TORCH_INDEX" in
    ""|none|https://*) ;;
    *) die "MIROFISH_TORCH_INDEX 应该是 https:// 开头的地址，或者 none。" ;;
  esac
}

sync_dependencies() {
  say "安装 Python 依赖"
  (cd "$NEW/backend" && uv sync --frozen --python 3.12 --no-dev) || die "Python 依赖安装失败，请检查网络和磁盘空间。"
  choose_torch_index
  if [ -z "$TORCH_INDEX" ] && command -v nvidia-smi >/dev/null && nvidia-smi -L >/dev/null 2>&1; then
    warn "检测到 NVIDIA 显卡，这次装的是 CPU 版 torch，推演照常可用。要用显卡，请看脚本开头的 MIROFISH_TORCH_INDEX。"
  fi
  [ -n "$TORCH_INDEX" ] && [ "$TORCH_INDEX" != none ] || return 0
  local version
  version="$(sed -n '/^name = "torch"$/{n;s/^version = "\([^"+]*\).*/\1/p;q;}' "$NEW/backend/uv.lock")"
  [ -n "$version" ] || die "在 uv.lock 里找不到 torch 的版本。"
  say "换成显卡版 torch $version"
  uv pip install --python "$NEW/backend/.venv/bin/python" --index "$TORCH_INDEX" \
    --reinstall-package torch "torch==$version" ||
    die "显卡版 torch 安装失败，请确认 $TORCH_INDEX 里有 $version 版本。"
}

# 工作台能响应不代表引擎能启动，所以趁旧版本还在跑，先把新引擎加载一遍
check_engine() {
  say "检查新版本的引擎"
  (cd "$NEW/backend" && MIROFISH_DATA_ROOT="$WORK/data" .venv/bin/python -c 'import app.api, torch') ||
    die "新版本的引擎加载失败，原因见上面的报错。现有服务没有改动。"
}

node_ok() {
  local version
  [ -x "$1/node" ] && [ -x "$1/npm" ] || return 1
  version="$("$1/node" -v 2>/dev/null)" || return 1
  version="${version#v}"
  [ "${version%%.*}" -ge 20 ] 2>/dev/null
}

# 下载官方 Node 22 到 /opt/mirofish/node，校验通过才启用
download_node() {
  local base=https://nodejs.org/dist/latest-v22.x arch line file
  case "$(uname -m)" in
    x86_64) arch=x64 ;;
    aarch64|arm64) arch=arm64 ;;
    *) return 1 ;;
  esac
  mkdir -p "$WORK/node" && curl -fsSL "$base/SHASUMS256.txt" -o "$WORK/node/SHASUMS256.txt" || return 1
  line="$(grep -E " node-v22\.[0-9]+\.[0-9]+-linux-$arch\.tar\.gz\$" "$WORK/node/SHASUMS256.txt")" || return 1
  file="${line##* }"
  curl -fsSL "$base/$file" -o "$WORK/node/$file" || return 1
  (cd "$WORK/node" && echo "$line" | sha256sum -c --status) || { warn "Node 压缩包校验不通过。"; return 1; }
  rm -rf -- "$OPT/node.new" && mkdir -p "$OPT/node.new" &&
    tar -xzf "$WORK/node/$file" -C "$OPT/node.new" --strip-components=1 &&
    rm -rf -- "$OPT/node" && mv "$OPT/node.new" "$OPT/node"
}

find_node() {
  local system
  system="$(command -v node || true)"
  if node_ok "$OPT/node/bin"; then echo "$OPT/node/bin"
  elif [ -n "$system" ] && node_ok "$(dirname "$system")"; then dirname "$system"
  else
    download_node >&2 && node_ok "$OPT/node/bin" && echo "$OPT/node/bin"
  fi
}

# 调用方用 || 接住失败，这时 set -e 在函数里不起作用，所以每一步都要自己返回
build_web() {
  local dist="$NEW/mobile/dist" bin
  if [ ! -f "$dist/index.html" ]; then
    [ -f "$NEW/mobile/package.json" ] || return 1
    bin="$(find_node)" || return 1
    (cd "$NEW/mobile" && export PATH="$bin:$PATH" npm_config_cache="$OPT/npm-cache" &&
      npm ci --no-audit --no-fund && npm run build) || return 1
    [ -f "$dist/index.html" ] || return 1
  fi
  rm -rf -- "$NEW/web" && mkdir -p "$NEW/web" && cp -a "$dist/." "$NEW/web/" || return 1
  rm -rf -- "$NEW/mobile/node_modules"
}

placeholder_web() {
  rm -rf -- "$NEW/web"
  mkdir -p "$NEW/web"
  cat > "$NEW/web/index.html" <<'HTML'
<!doctype html>
<meta charset="utf-8">
<title>MiroFish</title>
<p>网页版这次没有构建成功。手机 App 不受影响；重新运行一次安装脚本可以再试。</p>
HTML
}

# 默认站点占住 80 端口会让 certbot --standalone 续期失败。
# 只在这次自己装的 nginx 上删：原来就有的默认站点可能正被别的用途依赖。
ensure_nginx() {
  command -v nginx >/dev/null && return 0
  say "安装 nginx"
  apt-get update -y
  DEBIAN_FRONTEND=noninteractive apt-get install -y nginx
  rm -f -- "$NGX/sites-enabled/default"
  systemctl reload nginx 2>/dev/null || true
}

NGINX_FILES=(sites-available/mirofish mirofish-proxy.conf sites-enabled/mirofish)

file_sha() { sha256sum "$1" | cut -d' ' -f1; }

# 现有配置不是脚本上次写的那份，说明有人改过，覆盖前另存一份（不能放在 sites-enabled 里）
keep_user_copy() {
  local current="$1" fresh="$2" name="$3" saved="" copy
  [ -f "$current" ] || return 0
  cmp -s "$current" "$fresh" && return 0
  [ -f "$ETC/$name.sha256" ] && saved="$(cat "$ETC/$name.sha256")"
  [ "$(file_sha "$current")" != "$saved" ] || return 0
  copy="$name.user-$(date +%Y%m%d%H%M%S)"
  cp -p "$current" "$NGX/$copy"
  echo "现有的 nginx 配置和脚本上次生成的不一样，已备份到 /etc/nginx/$copy"
}

apply_nginx() {
  local i path
  mkdir -p "$NGX/sites-available" "$NGX/sites-enabled" "$WORK/nginx"
  sed "s/__PUBLIC_NAME__/$NAME/g" "$NEW/deploy/server/nginx-mirofish.conf" > "$WORK/nginx/site"
  cp "$NEW/deploy/server/nginx-mirofish-proxy.conf" "$WORK/nginx/proxy"
  for i in "${!NGINX_FILES[@]}"; do
    path="$NGX/${NGINX_FILES[$i]}"
    if [ -e "$path" ] || [ -L "$path" ]; then cp -P -p "$path" "$WORK/nginx/old.$i"; fi
  done
  keep_user_copy "$NGX/sites-available/mirofish" "$WORK/nginx/site" mirofish.conf
  keep_user_copy "$NGX/mirofish-proxy.conf" "$WORK/nginx/proxy" mirofish-proxy.conf
  NGINX_CHANGED=1
  install -m 644 "$WORK/nginx/site" "$NGX/sites-available/mirofish"
  install -m 644 "$WORK/nginx/proxy" "$NGX/mirofish-proxy.conf"
  ln -sfn "$NGX/sites-available/mirofish" "$NGX/sites-enabled/mirofish"
  nginx -t || die "nginx 配置检查没有通过（原因见上面几行）。"
}

restore_nginx() {
  local i path
  for i in "${!NGINX_FILES[@]}"; do
    path="$NGX/${NGINX_FILES[$i]}"
    rm -f -- "$path"
    if [ -e "$WORK/nginx/old.$i" ] || [ -L "$WORK/nginx/old.$i" ]; then cp -P -p "$WORK/nginx/old.$i" "$path"; fi
  done
}

write_env() {
  local file="$ETC/studio.env" line="MIROFISH_PUBLIC_HOSTS=$NAME:8443"
  if [ -f "$file" ]; then
    awk -v line="$line" '/^MIROFISH_PUBLIC_HOSTS=/ { if (!seen) print line; seen = 1; next }
      { print } END { if (!seen) print line }' "$file" > "$WORK/studio.env"
    cat "$WORK/studio.env" > "$file"
  else
    echo "$line" > "$file"
  fi
}

restore_data() {
  local from="$STATE/restore.tmp" item
  say "放回备份里的数据"
  check_restore   # 安装依赖要花很久，期间旧服务可能又写了数据
  rm -rf -- "$from"
  mkdir -p "$from"
  tar -xzf "$RESTORE" -C "$from" --no-same-owner || { rm -rf -- "$from"; die "备份解不开：$RESTORE"; }
  # 在同一块磁盘上整个目录搬过去，不会和原来的混在一起，也不占双份空间
  rmdir -- "$STATE/data" "$STATE/vault"
  for item in "$from/var/lib/mirofish"/*; do
    [ -e "$STATE/${item##*/}" ] || mv -- "$item" "$STATE/"
  done
  mkdir -p "$STATE/data" "$STATE/vault"
  if [ -f "$from/etc/mirofish/studio.env" ] && [ ! -f "$ETC/studio.env" ]; then
    cp "$from/etc/mirofish/studio.env" "$ETC/studio.env"
  fi
  rm -rf -- "$from"
  chown -R mirofish:mirofish "$STATE"
  chmod 700 "$STATE" "$STATE/data" "$STATE/vault"
}

wait_healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT))
  while true; do
    curl -fsS --max-time 3 http://127.0.0.1:3888/studio-health >/dev/null 2>&1 && return 0
    [ "$SECONDS" -lt "$deadline" ] || return 1
    sleep 2
  done
}

switch_app() {
  [ ! -f "$UNIT" ] || cp -p "$UNIT" "$WORK/unit.old"
  [ ! -f "$ETC/studio.env" ] || cp -p "$ETC/studio.env" "$WORK/env.old"
  SWITCHING=1
  if [ -f "$UNIT" ]; then
    say "停止旧服务（最多等几分钟让任务收尾）"
    systemctl stop mirofish-studio
  fi
  if [ -d "$APP" ]; then
    PREV="$APP.prev.$(date +%Y%m%d%H%M%S)"
    while [ -e "$PREV" ]; do PREV="${PREV}a"; done
    mv "$APP" "$PREV"
  fi
  mv "$NEW" "$APP"
  NEW_IN_PLACE=1
  mkdir -p "$(dirname "$UNIT")"
  install -m 644 "$APP/deploy/server/mirofish-studio.service" "$UNIT"
  write_env
  systemctl daemon-reload
  systemctl enable mirofish-studio
  systemctl restart mirofish-studio
}

rollback() {
  systemctl stop mirofish-studio
  if [ "$NEW_IN_PLACE" = 1 ]; then
    [ -n "$PREV" ] || systemctl disable mirofish-studio
    mv "$APP" "$OPT/app.failed"
  fi
  if [ -n "$PREV" ] && [ -d "$PREV" ]; then mv "$PREV" "$APP"; fi
  if [ -f "$WORK/unit.old" ]; then cp -p "$WORK/unit.old" "$UNIT"; else rm -f -- "$UNIT"; fi
  if [ -f "$WORK/env.old" ]; then cp -p "$WORK/env.old" "$ETC/studio.env"; fi
  systemctl daemon-reload
  [ -f "$UNIT" ] && [ -d "$APP" ] || return 0
  systemctl restart mirofish-studio
  if wait_healthy; then
    echo "已换回原来的版本，服务运行正常。" >&2
  else
    echo "已换回原来的版本，但服务仍然没有响应，请查看 journalctl -u mirofish-studio。" >&2
  fi
}

on_exit() {
  local code=$?
  trap - EXIT
  # 回退到一半再按 Ctrl-C 或断开连接，会停在新旧版本之间
  trap '' INT TERM HUP PIPE
  set +e
  if [ "$code" != 0 ] && [ "$COMMITTED" = 0 ]; then
    [ "$NGINX_CHANGED" = 0 ] || restore_nginx
    if [ "$SWITCHING" = 1 ]; then rollback; else echo "安装没有完成，原来的服务和配置没有改动。" >&2; fi
    rm -rf -- "$NEW"
  fi
  [ -z "$WORK" ] || rm -rf -- "$WORK"
  exit "$code"
}

install_renewal_hook() {
  local dir="$ROOT/etc/letsencrypt/renewal-hooks/deploy"
  mkdir -p "$dir"
  # certbot 续期后让 nginx 重新加载证书
  cat > "$dir/mirofish-nginx-reload.sh" <<'HOOK'
#!/bin/sh
systemctl reload nginx 2>/dev/null || true
HOOK
  chmod 755 "$dir/mirofish-nginx-reload.sh"
}

# 只在新版本确认可用后记录，回退过的内容不能算“脚本上次生成的”
remember_choices() {
  file_sha "$NGX/sites-available/mirofish" > "$ETC/mirofish.conf.sha256"
  file_sha "$NGX/mirofish-proxy.conf" > "$ETC/mirofish-proxy.conf.sha256"
  case "$TORCH_INDEX" in
    none) rm -f -- "$ETC/torch-index" ;;
    "") ;;
    *) echo "$TORCH_INDEX" > "$ETC/torch-index" ;;
  esac
}

prune_old_versions() {
  local dirs=("$OPT"/app.prev.*) i
  # 名字里是时间，按名字排序就是从旧到新
  for ((i = 0; i < ${#dirs[@]} - 2; i++)); do
    case "${dirs[$i]}" in
      "$OPT/app.prev."?*) rm -rf -- "${dirs[$i]}" ;;
    esac
  done
}

download_model() {
  local endpoint vars=("HOME=$STATE" "HF_HOME=$STATE/huggingface")
  endpoint="$(sed -n 's/^HF_ENDPOINT=//p' "$ETC/studio.env" | tail -n 1 | tr -d "\"'\r")"
  [ -z "$endpoint" ] || vars+=("HF_ENDPOINT=$endpoint")
  say "下载推荐模型（约 1.1 GB，已下载过会很快结束）"
  (cd "$APP" && runuser -u mirofish -- env "${vars[@]}" \
    "$APP/backend/.venv/bin/python" backend/scripts/recsys_model.py --download) ||
    warn "推荐模型没有下载成功，信息流平台会改用随机推荐。可以在 /etc/mirofish/studio.env 里设置 HF_ENDPOINT 后重新运行。"
}

has_password() {
  [ -f "$STATE/data/studio_data/remote_auth.json" ] && grep -q '"password"' "$STATE/data/studio_data/remote_auth.json"
}

set_password() {
  (cd "$APP" && runuser -u mirofish -- env MIROFISH_DATA_ROOT="$STATE/data" \
    "$APP/backend/.venv/bin/python" -m local_studio.remote_auth set-password)
}

finish() {
  if ! has_password && [ -t 0 ]; then
    say "设置访问密码，手机 App 和网页登录时用"
    set_password || set_password || true
  fi
  echo "安装完成：https://$NAME:8443"
  has_password || echo "还没有访问密码，运行 mirofish password 设置后才能登录。"
  echo "以后更新运行 mirofish update，其他用法见 mirofish help。"
}

main() {
  parse_args "$@"
  check_inputs
  check_running_tasks
  ensure_certificate
  WORK="$(mktemp -d)"
  trap on_exit EXIT
  trap 'exit 130' INT TERM HUP

  prepare_system
  unpack
  sync_dependencies
  check_engine
  say "构建网页"
  build_web || { warn "网页版没有构建成功，手机 App 不受影响，安装继续。"; placeholder_web; }
  chown -R root:root "$NEW"
  chmod -R go-w "$NEW"
  chmod -R a+rX "$NEW" "$OPT/python"

  # 安装依赖可能花很久，期间可能又开了新任务
  check_running_tasks
  ensure_nginx
  apply_nginx
  [ -z "$RESTORE" ] || restore_data
  switch_app
  say "检查服务"
  if ! wait_healthy; then
    echo "错误：新版本启动后没有通过检查，最近的日志：" >&2
    journalctl -u mirofish-studio -n 30 --no-pager >&2 || true
    exit 1
  fi
  COMMITTED=1

  remember_choices
  install_renewal_hook
  mkdir -p "$ROOT/usr/local/bin"
  install -m 755 "$APP/deploy/server/mirofish" "$ROOT/usr/local/bin/mirofish"
  { systemctl enable --now nginx && systemctl reload nginx; } ||
    die "服务已经启动，但 nginx 没能重新加载，请运行 systemctl status nginx 查看原因。"
  if command -v ufw >/dev/null; then
    ufw allow 8443/tcp comment 'mirofish mobile api' >/dev/null || warn "防火墙没有放行 8443，请手动处理。"
  fi
  prune_old_versions
  [ "$SKIP_MODEL" = 1 ] || download_model
  finish
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then main "$@"; fi
