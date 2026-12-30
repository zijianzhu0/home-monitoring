#!/usr/bin/env bash
# Only produce a review copy. Never start services or read the deployment .env.
set -euo pipefail
source_dir=$(cd "${1:?Pass the mqtt checkout directory}" && pwd)
pr=$(cd "$(dirname "$0")/.." && pwd)
candidate=$(mktemp -d /tmp/monitoring-review.XXXXXXXX)
cd "$candidate"
mkdir -p monitoring/{telegraf,grafana/provisioning/datasources}
for path in monitoring/telegraf/telegraf.conf monitoring/grafana/provisioning/datasources/influxdb.yml; do
    sed 's/INFLUXDB_ADMIN_TOKEN/INFLUXDB_TOKEN/g' "$source_dir/$path" > "$path"
    cmp "$path" "$pr/$path"
done
# Preserve mqtt's database name, mount defaults and optional payload-logging flag.
python3 - "$source_dir/docker-compose.yml" "$pr/docker-compose.yml" <<'PY'
from pathlib import Path
import sys
live, target = [Path(f).read_text() for f in sys.argv[1:]]
start = "  unified-ble-logger:\n"
end = "  grafana:\n"
prefix, rest = target.split(start)
_, suffix = rest.split(end)
ble = live.split(start)[1].split(end)[0]
ble = ble.replace("${INFLUXDB_ADMIN_TOKEN}", "${INFLUXDB_BLE_TOKEN:?Set a dedicated BLE token}")
candidate = prefix + start + ble + end + suffix
# Refuse to silently drop other local customizations.
expected = candidate.replace('127.0.0.1:8086:8086', '8086:8086').replace(
    '127.0.0.1:${GRAFANA_HOST_PORT:-3000}:3000', '3000:3000').replace(
    'GF_AUTH_ANONYMOUS_ENABLED: "false"', 'GF_AUTH_ANONYMOUS_ENABLED: "true"').replace(
    'GF_USERS_ALLOW_SIGN_UP: "false"', 'GF_AUTH_ANONYMOUS_ORG_ROLE: Viewer')
for role in ("BLE", "RAPL", "GRAFANA", "TELEGRAF"):
    old = "INFLUXDB_TOKEN" if role in ("BLE", "RAPL") else "INFLUXDB_ADMIN_TOKEN"
    expected = expected.replace("INFLUXDB_TOKEN: ${INFLUXDB_"+role+"_TOKEN:?Set a dedicated "+role+" token}",
                                old + ": ${INFLUXDB_ADMIN_TOKEN}")
if expected != live:
    sys.exit("Unexpected Compose differences. Stop and review manually.")
Path("docker-compose.yml").write_text(candidate)
PY
env -i PATH="$PATH" HOME="$candidate" COMPOSE_ENV_FILES="$pr/.env.example" \
    INFLUXDB_BLE_TOKEN=ble INFLUXDB_TELEGRAF_TOKEN=telegraf \
    INFLUXDB_GRAFANA_TOKEN=grafana INFLUXDB_RAPL_TOKEN=rapl \
    python3 "$pr/bin/check-monitoring.py"
echo "Review files only: $candidate"
