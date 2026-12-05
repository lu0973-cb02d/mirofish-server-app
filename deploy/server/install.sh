#!/bin/bash
# 在服务器上以 root 运行：bash install.sh <代码压缩包> <公网域名>
# 只安装/更新 MiroFish：对外用 8443 端口，不占用 443，不改动服务器上的其他网站。
# 需要先用 certbot 为该域名申请好证书（/etc/letsencrypt/live/<域名>/）。
set -euo pipefail
BUNDLE="$1"; NAME="$2"
APP=/opt/mirofish/app
export UV_PYTHON_INSTALL_DIR=/opt/mirofish/python UV_CACHE_DIR=/opt/mirofish/uv-cache

id mirofish >/dev/null 2>&1 || useradd --system --home /var/lib/mirofish --shell /usr/sbin/nologin mirofish
install -d -o mirofish -g mirofish -m 700 /var/lib/mirofish /var/lib/mirofish/data /var/lib/mirofish/vault
install -d -m 755 /opt/mirofish /etc/mirofish

command -v nginx >/dev/null || { apt-get update -y; DEBIAN_FRONTEND=noninteractive apt-get install -y nginx; }
command -v uv >/dev/null || { curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin INSTALLER_NO_MODIFY_PATH=1 sh; }

# 代码：先解到新目录，成功后再替换
NEW=/opt/mirofish/app.new; rm -rf "$NEW"; mkdir -p "$NEW"
tar -xzf "$BUNDLE" -C "$NEW"
if [ -d "$APP/backend/.venv" ]; then cp -a "$APP/backend/.venv" "$NEW/backend/.venv"; fi
(cd "$NEW/backend" && uv sync --frozen --python 3.12 --no-dev)
chown -R root:root "$NEW"; chmod -R go-w "$NEW"; chmod -R a+rX "$NEW" /opt/mirofish/python
[ -d "$APP" ] && mv "$APP" "/opt/mirofish/app.prev.$(date +%Y%m%d%H%M%S)"
mv "$NEW" "$APP"

echo "MIROFISH_PUBLIC_HOSTS=${NAME}:8443" > /etc/mirofish/studio.env
install -m 644 "$APP/deploy/server/mirofish-studio.service" /etc/systemd/system/mirofish-studio.service
install -m 644 "$APP/deploy/server/nginx-mirofish-proxy.conf" /etc/nginx/mirofish-proxy.conf
sed "s/__PUBLIC_NAME__/${NAME}/g" "$APP/deploy/server/nginx-mirofish.conf" > /etc/nginx/sites-available/mirofish
ln -sf /etc/nginx/sites-available/mirofish /etc/nginx/sites-enabled/mirofish
rm -f /etc/nginx/sites-enabled/default
# certbot 续期后让 nginx 重新加载证书
cat > /etc/letsencrypt/renewal-hooks/deploy/mirofish-nginx-reload.sh <<'HOOK'
#!/bin/sh
systemctl reload nginx 2>/dev/null || true
HOOK
chmod 755 /etc/letsencrypt/renewal-hooks/deploy/mirofish-nginx-reload.sh

nginx -t
systemctl daemon-reload
systemctl enable --now nginx
systemctl reload nginx
systemctl enable mirofish-studio
systemctl restart mirofish-studio
ufw allow 8443/tcp comment 'mirofish mobile api' >/dev/null
echo "安装完成。设置访问密码：sudo -u mirofish env MIROFISH_DATA_ROOT=/var/lib/mirofish/data $APP/backend/.venv/bin/python -m local_studio.remote_auth set-password"
