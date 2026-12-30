# Grafana Home Monitoring v2

Redeployable home monitoring stack for a local Linux host.

It combines:

- **SwitchBot BLE temperature/humidity collector** (`switchbox-temp/`)
- **Aranet4 BLE CO2/temperature/humidity/pressure logger** (`aranet4/`)
- **InfluxDB v2** time-series storage
- **Telegraf** system metrics
- **Grafana** dashboard and provisioning
- **SwitchBot SQLite → InfluxDB sync**
- **RAPL CPU power sync** when `/sys/class/powercap` is available

## Layout

```text
.
├── docker-compose.yml                 # InfluxDB, Telegraf, Grafana, sync jobs
├── .env.example                       # Safe config template
├── monitoring/
│   ├── grafana/                       # dashboard + provisioning
│   ├── scripts/                       # Influx sync and custom metric scripts
│   └── telegraf/telegraf.conf         # system metrics config
├── switchbox-temp/                    # BLE collector service source
└── bin/redeploy-local.sh              # one-shot local redeploy helper
```

Runtime data is intentionally ignored by git:

- `.env`, `switchbox-temp/.env` — local secrets/device config
- `influxdb2/`, Grafana volume data
- `switchbox-temp/data/*.sqlite`
- `node_modules/`, logs, caches

See [security migration](SECURITY-MIGRATION.md) **before** starting or updating Compose. Four distinct workload tokens are required. Configure switchbox-temp/.env separately with device settings only. Never copy the monitoring secrets to that service.

## Fresh deploy

### 1. Install host dependencies

Required:

- Docker + Docker Compose plugin
- Node.js 22+ recommended for the SwitchBot SQLite persistence path
- Bluetooth/BlueZ on Linux
- `sudo` access for BLE/systemd setup

### 2. Configure env

```bash
umask 077
cp .env.example .env
$EDITOR .env
```

Minimum values to set:

- `INFLUXDB_ADMIN_PASSWORD`
- `INFLUXDB_ADMIN_TOKEN`
- `GRAFANA_ADMIN_PASSWORD`
- `SWITCHBOT_DEVICE_ID`

If installing from this repo, keep:

```env
SWITCHBOT_SQLITE=./switchbox-temp/data/switchbox-temp.sqlite
DATABASE_PATH=data/switchbox-temp.sqlite
```

### 3. Redeploy everything

```bash
./bin/redeploy-local.sh
```

That runs:

```bash
npm --prefix switchbox-temp ci --omit=dev
sudo npm --prefix switchbox-temp run manage -- install --install-dir "$PWD/switchbox-temp"
docker compose up -d
```

### 4. Open dashboards

- Grafana: <http://127.0.0.1:3000/>
- SwitchBot built-in dashboard: <http://127.0.0.1:9783/>

## Normal operations

```bash
# containers
docker compose ps
docker compose logs -f grafana telegraf switchbot-sync rapl-power-sync

# SwitchBot service
systemctl status switchbox-temp.service
journalctl -u switchbox-temp.service -f
```

Restart after config changes:

```bash
sudo systemctl restart switchbox-temp.service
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

- The monitoring containers read the SwitchBot collector SQLite database via `SWITCHBOT_SQLITE`.
- InfluxDB initialization env vars only apply when `influxdb2/` is empty/new.
- Grafana dashboards and datasource provisioning are tracked in this repo; Grafana runtime state is not.
- CPU package power is currently host-dependent. If `/sys/class/powercap` is absent, the RAPL panels will stay empty.
