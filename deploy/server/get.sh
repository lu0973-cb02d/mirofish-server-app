#!/bin/bash
# 从 GitHub 下载 MiroFish 并安装或更新，在服务器上运行：
#   curl -fsSL https://raw.githubusercontent.com/lu0973-cb02d/mirofish-server-app/main/deploy/server/get.sh | sudo bash -s -- <公网域名>
# 装好以后更新只要 mirofish update。
#   --ref <分支、标签或提交>  不写就用主分支
# 其余选项原样交给 install.sh，见该文件开头。
set -euo pipefail

REPO="${MIROFISH_REPO:-lu0973-cb02d/mirofish-server-app}"
WORK=""

die() { echo "错误：$*" >&2; exit 1; }

main() {
  local ref=main options=() script terminal=/dev/null
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --ref) [ "$#" -gt 1 ] || die "--ref 后面要写分支、标签或提交。"; ref="$2"; shift ;;
      *) options+=("$1") ;;
    esac
    shift
  done
  [[ $ref =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] || die "--ref 的写法不对：$ref"
  [ "$(id -u)" = 0 ] || die "请用 root 运行，例如把命令里的 bash 换成 sudo bash。"
  command -v curl >/dev/null || die "缺少 curl，请先运行 apt-get install -y curl。"

  WORK="$(mktemp -d)"
  trap 'rm -rf -- "$WORK"' EXIT
  echo "==> 从 GitHub 下载代码（$ref）"
  curl -fsSL --retry 3 "https://github.com/$REPO/archive/$ref.tar.gz" -o "$WORK/mirofish.tgz" ||
    die "代码没有下载下来，请检查服务器能不能打开 github.com，以及 --ref 有没有写对。"
  mkdir "$WORK/src"
  tar -xzf "$WORK/mirofish.tgz" -C "$WORK/src" --strip-components=1
  script="$WORK/src/deploy/server/install.sh"
  [ -f "$script" ] || die "下载到的代码里没有安装脚本。"

  # 用 curl | bash 运行时标准输入是脚本本身，要问用户的话改从终端读
  if [ -t 0 ]; then terminal=/dev/stdin
  elif { : < /dev/tty; } 2>/dev/null; then terminal=/dev/tty; fi
  bash "$script" "$WORK/mirofish.tgz" ${options[@]+"${options[@]}"} < "$terminal"
}

main "$@"; exit
