#!/usr/bin/env bash
set -eu
cd "$(dirname "$0")/.."
export COMPOSE_ENV_FILES=.env.example
export INFLUXDB_GRAFANA_TOKEN=reader INFLUXDB_BLE_TOKEN=ble
export INFLUXDB_RAPL_TOKEN=rapl INFLUXDB_TELEGRAF_TOKEN=telegraf
python3 bin/check-monitoring.py
for invalid in '' reader change-me-token; do
    if INFLUXDB_BLE_TOKEN="$invalid" python3 bin/check-monitoring.py; then
        echo 'Unexpected acceptance of invalid token configuration' >&2
        exit 1
    fi
done
