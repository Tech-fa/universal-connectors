#!/bin/bash
# Installs Docker when it is missing, starts the app with the .env that Buho wrote, and waits until it answers.
# Buho also runs this again to apply changed settings, and to go back when HTTPS did not work.
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  apt-get update
  apt-get install -y docker.io docker-compose-v2 curl
fi
systemctl enable --now docker

docker compose pull
docker compose up -d --remove-orphans

# The app migrates the database on start.
for _ in $(seq 1 60); do
  if curl -fsS --max-time 5 http://127.0.0.1:8000/api/health >/dev/null 2>&1; then
    echo "Universal Connectors is running."
    exit 0
  fi
  sleep 5
done

echo "Universal Connectors did not answer on port 8000 within 5 minutes." >&2
docker compose ps >&2 || true
docker compose logs --tail 40 app >&2 || true
exit 1
