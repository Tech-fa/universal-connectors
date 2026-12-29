#!/bin/bash
# Puts nginx in front of the app with a Let's Encrypt certificate that renews itself.
# Buho already wrote the .env for HTTPS. When this fails, Buho puts the previous .env back and runs install.sh again.
set -euo pipefail

: "${BUHO_HOST_WEB:?}"
HOST="$BUHO_HOST_WEB"
SITE=/etc/nginx/sites-available/universal-connectors
WEBROOT=/var/www/universal-connectors-acme
LIVE="/etc/letsencrypt/live/$HOST"

export DEBIAN_FRONTEND=noninteractive

# The site as it was: HTTPS may already work for another name.
BEFORE="$(mktemp)"
HAD_SITE=no
if [ -f "$SITE" ]; then
  cp "$SITE" "$BEFORE"
  HAD_SITE=yes
fi

go_back() {
  code=$?
  rm -f "$SITE.new"
  if [ "$code" -ne 0 ]; then
    if [ "$HAD_SITE" = yes ]; then
      cp "$BEFORE" "$SITE"
      systemctl restart nginx || true
    else
      rm -f "$SITE" /etc/nginx/sites-enabled/universal-connectors
      systemctl disable --now nginx || true
    fi
  fi
  rm -f "$BEFORE"
}
trap go_back EXIT

apt-get update
apt-get install -y nginx certbot curl
mkdir -p "$WEBROOT"
rm -f /etc/nginx/sites-enabled/default

plain_part() {
  cat <<NGINX
server {
  listen 80 default_server;
  server_name _;
  return 444;
}

server {
  listen 80;
  server_name $HOST;
  location /.well-known/acme-challenge/ { root $WEBROOT; }
  location / { return 301 https://\$host\$request_uri; }
}
NGINX
}

use_site() {
  mv "$SITE.new" "$SITE"
  ln -sfn "$SITE" /etc/nginx/sites-enabled/universal-connectors
  nginx -t
  systemctl enable nginx
  systemctl restart nginx
}

if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow 80/tcp
  ufw allow 443/tcp
fi

if [ ! -f "$LIVE/fullchain.pem" ]; then
  plain_part >"$SITE.new"
  use_site
fi
# Keeps a certificate that is still good. The hook gives nginx each renewed one.
certbot certonly --webroot -w "$WEBROOT" -d "$HOST" --cert-name "$HOST" --non-interactive --agree-tos \
  --register-unsafely-without-email --keep-until-expiring --deploy-hook "systemctl reload nginx"

# The app takes the first address in X-Forwarded-For, so nginx replaces whatever a visitor sent.
{
  plain_part
  cat <<NGINX

server {
  listen 443 ssl default_server;
  server_name _;
  ssl_certificate $LIVE/fullchain.pem;
  ssl_certificate_key $LIVE/privkey.pem;
  return 444;
}

server {
  listen 443 ssl;
  server_name $HOST;
  ssl_certificate $LIVE/fullchain.pem;
  ssl_certificate_key $LIVE/privkey.pem;
  ssl_protocols TLSv1.2 TLSv1.3;
  client_max_body_size 50m;
  location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Forwarded-For \$remote_addr;
    proxy_set_header X-Forwarded-Proto https;
    proxy_read_timeout 300s;
  }
}
NGINX
} >"$SITE.new"
use_site

# With the .env for HTTPS the app listens on this server only.
docker compose up -d

for _ in $(seq 1 24); do
  if curl -fsS --max-time 10 --resolve "$HOST:443:127.0.0.1" "https://$HOST/api/health" >/dev/null 2>&1; then
    echo "HTTPS works for $HOST."
    exit 0
  fi
  sleep 5
done
echo "https://$HOST did not answer." >&2
docker compose logs --tail 40 app >&2 || true
exit 1
