# Grafana Home Monitoring v2

Redeployable home monitoring stack for a local Linux host.

It combines:

- **Unified BLE advertisement collector** for SwitchBot and Aranet4 sensors
- **InfluxDB v2** time-series storage
- **Telegraf** system metrics
- **Grafana** dashboard and provisioning
- **RAPL CPU power sync** when `/sys/class/powercap` is available

## Layout

```text
.
├── docker-compose.yml                 # InfluxDB, Telegraf, Grafana, collectors
├── .env.example                       # Safe config template
├── unified_ble/                       # Combined SwitchBot + Aranet4 collector
├── monitoring/
│   ├── grafana/                       # dashboard + provisioning
│   ├── scripts/                       # custom metric scripts
│   └── telegraf/telegraf.conf         # system metrics config
└── bin/redeploy-local.sh              # one-shot local redeploy helper
```

Runtime data is intentionally ignored by git:

- `.env` — local secrets/device config
- `influxdb2/`, Grafana volume data
- `data/*.sqlite`
- `node_modules/`, logs, caches

## Fresh deploy

### 1. Install host dependencies

Required:

- Docker + Docker Compose plugin
- Node.js 22+ recommended for the SwitchBot SQLite persistence path
- Bluetooth/BlueZ on Linux
- `sudo` access for BLE/systemd setup

### 2. Configure env

```bash
cp .env.example .env
$EDITOR .env
```

Minimum values to set:

- `INFLUXDB_ADMIN_PASSWORD`
- `INFLUXDB_ADMIN_TOKEN`
- `GRAFANA_ADMIN_PASSWORD`
- `SWITCHBOT_DEVICE_ID`
- `ARANET4_ADDRESS`

### 3. Redeploy everything

```bash
./bin/redeploy-local.sh
```

That runs `docker compose up -d`.

### 4. Open dashboards

- Grafana: <http://127.0.0.1:9785/>

## Normal operations

```bash
# containers
docker compose ps
docker compose logs -f grafana telegraf unified-ble-logger rapl-power-sync
```

Restart after config changes:

```bash
docker compose up -d
```

## Metrics included

System metrics:

- CPU active percent
- memory/swap/disk/disk IO/system load
- physical network interfaces: `enp2s0`, `enp3s0`, `wlp4s0`
- CPU temperature
- Linux PSI (`/proc/pressure`)
- RAPL energy/power if exposed by the kernel

SwitchBot metrics:

- temperature Celsius
- humidity percent
- RSSI
- scan counts and missing-read gaps

Aranet4 metrics:

- CO2 ppm
- temperature Celsius
- humidity percent
- pressure hPa
- battery percent
- RSSI and reading age

## Notes

- The unified BLE collector writes local SQLite data under `data/` and sends both sensor measurements directly to InfluxDB.
- InfluxDB initialization env vars only apply when `influxdb2/` is empty/new.
- Grafana dashboards and datasource provisioning are tracked in this repo; Grafana runtime state is not.
- CPU package power is currently host-dependent. If `/sys/class/powercap` is absent, the RAPL panels will stay empty.
