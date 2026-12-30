#!/usr/bin/env bash
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"

if [[ ! -f .env ]]; then
  echo "Missing .env. Copy .env.example to .env and fill in secrets/device id first." >&2
  exit 1
fi

if [[ ! -f switchbox-temp/.env ]]; then
  echo "Missing switchbox-temp/.env. Copy the SwitchBot settings from .env or /etc/default/switchbox-temp." >&2
  exit 1
fi

python3 bin/check-monitoring.py

echo "Installing SwitchBot service dependencies..."
npm --prefix switchbox-temp ci --omit=dev

echo "Installing/restarting SwitchBot systemd service..."
sudo npm --prefix switchbox-temp run manage -- install --install-dir "$repo/switchbox-temp"

echo "Starting monitoring containers..."
docker compose up -d

echo "Done. Grafana: http://$(docker compose port grafana 3000)/ ; SwitchBot dashboard: http://127.0.0.1:9783/"
