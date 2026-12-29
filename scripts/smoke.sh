#!/usr/bin/env bash
# Build the image, start compose, and check health, backup, restore, and the two-service layout.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

if [[ -z "${DOCKER_CONFIG:-}" && ! -r "${HOME}/.docker/config.json" ]]; then
  DOCKER_CONFIG="$(mktemp -d "${TMPDIR:-/tmp}/uc-docker-config.XXXXXX")"
  export DOCKER_CONFIG
fi

PROJECT="${COMPOSE_PROJECT_NAME:-uc-smoke}"
WORKDIR="$(mktemp -d "${TMPDIR:-/tmp}/uc-smoke.XXXXXX")"
BACKUP_DUMP="$WORKDIR/connectors.dump"
BACKUP_ENV="$WORKDIR/connectors.env.bak"
SAVED_ENV=""
if [[ -f .env ]]; then
  SAVED_ENV="$WORKDIR/original.env"
  cp .env "$SAVED_ENV"
fi

compose() {
  docker compose --project-name "$PROJECT" "$@"
}

cleanup() {
  compose down -v --remove-orphans >/dev/null 2>&1 || true
  if [[ -n "$SAVED_ENV" ]]; then
    cp "$SAVED_ENV" .env
  else
    rm -f .env
  fi
  rm -rf "$WORKDIR"
}
trap cleanup EXIT

free_port() {
  python3 -c 'import socket; sock = socket.socket(); sock.bind(("127.0.0.1", 0)); print(sock.getsockname()[1]); sock.close()'
}

json_get() {
  python3 -c 'import json,sys; data=json.load(sys.stdin); print(data'"$1"')'
}

APP_PORT="$(free_port)"
MASTER_KEY="$(openssl rand -base64 32)"
ADMIN_EMAIL="smoke-admin@example.com"
ADMIN_PASSWORD="smoke-admin-password"
DEMO_SECRET="demo-secret-value"

{
  printf '%s\n' "POSTGRES_USER=connectors"
  printf '%s\n' "POSTGRES_PASSWORD=smoke-db-password"
  printf '%s\n' "POSTGRES_DB=connectors"
  printf '%s\n' "APP_PORT=${APP_PORT}"
  printf '%s\n' "DATABASE_URL=postgresql://connectors:smoke-db-password@localhost:5432/connectors"
  printf '%s\n' "MASTER_KEYS=${MASTER_KEY}"
  printf '%s\n' "PUBLIC_URL=http://127.0.0.1:${APP_PORT}"
  printf '%s\n' "ADMIN_EMAIL=${ADMIN_EMAIL}"
  printf '%s\n' "ADMIN_PASSWORD=${ADMIN_PASSWORD}"
  printf '%s\n' "PORT=8000"
  printf '%s\n' "LOG_LEVEL=INFO"
} > .env

echo "== services in the compose file =="
services="$(compose config --services | sort | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
if [[ "$services" != "app db" ]]; then
  echo "expected services 'app db', got '$services'" >&2
  exit 1
fi

echo "== build =="
compose build

echo "== start =="
started="$(date +%s)"
compose up -d

base="http://127.0.0.1:${APP_PORT}"
healthy=0
deadline=$((started + 90))
while (( "$(date +%s)" <= deadline )); do
  if curl -fsS "$base/api/health" >/dev/null 2>&1; then
    healthy=1
    break
  fi
  sleep 1
done
if [[ "$healthy" -ne 1 ]]; then
  echo "app was not healthy within 90 seconds" >&2
  compose logs >&2 || true
  exit 1
fi
elapsed=$(( $(date +%s) - started ))
echo "Healthy in ${elapsed}s"

health="$(curl -fsS "$base/api/health")"
status="$(printf '%s' "$health" | json_get '["status"]')"
if [[ "$status" != "ok" ]]; then
  echo "health status was $status" >&2
  exit 1
fi

root_code="$(curl -sS -o "$WORKDIR/root.html" -w '%{http_code}' "$base/")"
sign_in_code="$(curl -sS -o "$WORKDIR/sign-in.html" -w '%{http_code}' "$base/sign-in")"
if [[ "$root_code" != "200" || "$sign_in_code" != "200" ]]; then
  echo "expected / and /sign-in to return 200, got $root_code and $sign_in_code" >&2
  exit 1
fi
if ! grep -q 'id="app"' "$WORKDIR/sign-in.html"; then
  echo "sign-in page did not load the Vue app" >&2
  exit 1
fi
session="$(curl -fsS "$base/api/auth/session")"
setup_required="$(printf '%s' "$session" | json_get '["setup_required"]')"
if [[ "$setup_required" != "False" && "$setup_required" != "false" ]]; then
  echo "expected the sign-in page after admin bootstrap, session=$session" >&2
  exit 1
fi

echo "== two services, one app port, Postgres 16+ =="
running="$(compose ps --services --status running | sort | tr '\n' ' ' | sed 's/[[:space:]]*$//')"
if [[ "$running" != "app db" ]]; then
  echo "expected running services 'app db', got '$running'" >&2
  compose ps >&2 || true
  exit 1
fi
db_id="$(compose ps -q db)"
if [[ -z "$db_id" ]]; then
  echo "db container is not running" >&2
  exit 1
fi
python3 - "$db_id" <<'PY'
import json
import subprocess
import sys

info = json.loads(subprocess.check_output(["docker", "inspect", sys.argv[1]], text=True))[0]
ports = info.get("NetworkSettings", {}).get("Ports") or {}
published = []
for container_port, bindings in ports.items():
    if not bindings:
        continue
    for binding in bindings:
        host_port = str((binding or {}).get("HostPort") or "")
        if host_port and host_port != "0":
            published.append(f"{container_port} -> {binding.get('HostIp', '')}:{host_port}")
if published:
    print("Postgres is published on the host: " + ", ".join(published), file=sys.stderr)
    sys.exit(1)
PY
pg_version="$(compose exec -T db psql -U connectors -d connectors -tAc 'SHOW server_version_num' | tr -d '[:space:]')"
if (( pg_version < 160000 )); then
  echo "Postgres is older than 16: $pg_version" >&2
  exit 1
fi

echo "== save a demo secret =="
cookie_jar="$WORKDIR/cookies"
signin_body="$WORKDIR/signin.json"
curl -fsS -c "$cookie_jar" -H 'Content-Type: application/json' \
  -d "{\"email\":\"${ADMIN_EMAIL}\",\"password\":\"${ADMIN_PASSWORD}\"}" \
  "$base/api/auth/sign-in" > "$signin_body"
csrf="$(json_get '["csrf_token"]' < "$signin_body")"
create_body="$WORKDIR/integration.json"
curl -fsS -b "$cookie_jar" -H 'Content-Type: application/json' -H "X-CSRF-Token: ${csrf}" \
  -H "Idempotency-Key: smoke-demo-secret" \
  -d "{\"connector_slug\":\"gmail\",\"draft\":true,\"name\":\"Smoke demo\",\"settings\":{\"client_id\":\"smoke-client.apps.googleusercontent.com\",\"client_secret\":\"${DEMO_SECRET}\"}}" \
  "$base/api/integrations" > "$create_body"
integration_id="$(json_get '["id"]' < "$create_body")"
last4="$(json_get '["settings"]["client_secret"]["last4"]' < "$create_body")"
if [[ "$last4" != "alue" ]]; then
  echo "demo secret was not stored, last4=$last4" >&2
  cat "$create_body" >&2
  exit 1
fi

echo "== backup =="
# These are the README backup commands.
compose exec -T db pg_dump -U connectors -d connectors --format=custom > "$BACKUP_DUMP"
cp .env "$BACKUP_ENV"

echo "== wipe and restore =="
compose down -v
# These are the README restore commands.
cp "$BACKUP_ENV" .env
compose up -d db
db_ready=0
for _ in $(seq 1 30); do
  if compose exec -T db pg_isready -U connectors -d connectors >/dev/null 2>&1; then
    db_ready=1
    break
  fi
  sleep 1
done
if [[ "$db_ready" -ne 1 ]]; then
  echo "Postgres did not become ready for restore" >&2
  exit 1
fi
compose exec -T db pg_restore -U connectors -d connectors --clean --if-exists --no-owner < "$BACKUP_DUMP"
compose up -d

restored=0
restore_deadline=$(( $(date +%s) + 90 ))
while (( "$(date +%s)" <= restore_deadline )); do
  if curl -fsS "$base/api/health" >/dev/null 2>&1; then
    restored=1
    break
  fi
  sleep 1
done
if [[ "$restored" -ne 1 ]]; then
  echo "app was not healthy after restore" >&2
  compose logs >&2 || true
  exit 1
fi

curl -fsS -c "$cookie_jar" -H 'Content-Type: application/json' \
  -d "{\"email\":\"${ADMIN_EMAIL}\",\"password\":\"${ADMIN_PASSWORD}\"}" \
  "$base/api/auth/sign-in" > "$signin_body"
read_body="$WORKDIR/restored.json"
curl -fsS -b "$cookie_jar" "$base/api/integrations/${integration_id}" > "$read_body"
restored_last4="$(json_get '["settings"]["client_secret"]["last4"]' < "$read_body")"
if [[ "$restored_last4" != "alue" ]]; then
  echo "saved demo secret could not be used after restore, last4=$restored_last4" >&2
  exit 1
fi

echo "Smoke checks passed."
