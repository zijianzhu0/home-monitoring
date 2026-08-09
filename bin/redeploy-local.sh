#!/usr/bin/env bash
set -euo pipefail

repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo"

if [[ ! -f .env ]]; then
  echo "Missing .env. Copy .env.example to .env and fill in secrets/device id first." >&2
  exit 1
fi

echo "Starting monitoring containers..."
docker compose up -d

echo "Done. Grafana: http://127.0.0.1:9785/"
