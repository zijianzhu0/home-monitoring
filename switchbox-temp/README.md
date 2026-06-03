# SwitchBox Temperature Service

A small Linux service for polling a SwitchBot temperature/humidity meter over BLE and exposing readings.

## Requirements

- Linux with Bluetooth support
- BlueZ installed and running
- Node.js 20 or newer
- `@stoprocent/noble` BLE access requirements:
  - `sudo` privileges, or
  - `sudo setcap cap_net_raw+eip "$(which node)"`
- Bluetooth adapter must be powered on and not soft-blocked

## Dependencies

Installed from `package.json`:

- `node-switchbot`
- `@stoprocent/noble`

Install dependencies with:

```bash
npm install
```

## Environment

Copy any required environment variables into your shell or service unit.

Required for BLE polling server:

- `SWITCHBOT_DEVICE_ID` or `SWITCHBOT_DEVICE_NAME`

Optional BLE configuration:

- `ENABLE_BLE` (default: `true`)
- `POLL_INTERVAL_MS` (default: `30000`)
- `SCAN_INTERVAL_MS` (default: `3000`)
- `SCAN_TIMEOUT_MS` (default: `2500`, automatically clamped to be slightly less than `SCAN_INTERVAL_MS`)
- `PASSIVE_SCAN` (default: `true`)
- `PORT` (default: `9783`)
- `BIND_ADDRESS` (default: `127.0.0.1`)
- `LOG_FILE_PATH` (default: `/var/log/switchbox-temp.log`; set to an empty value to disable file logging)
- `LOG_ROTATE_SIZE_BYTES` (default: `4194304`, 4 MB)
- `HISTORY_LIMIT` (default: `240` averaged readings retained in memory for the dashboard plot)
- `HISTORY_QUERY_LIMIT` (default: `5000` maximum rows returned from `/history`)
- `DATABASE_PATH` (default: `data/switchbox-temp.sqlite`; set to an empty value to disable persistence)

## Run the server

Start the temperature/humidity server:

```bash
npm start
```

Or run directly:

```bash
node src/index.mjs
```

The repository also includes a management helper for installing and uninstalling the service and CLI wrappers.

## Dashboard

When the service is running, open the built-in dashboard:

```text
http://127.0.0.1:9783/
```

The same page is also available at `/dashboard`. It refreshes from `/state` every 5 seconds and shows the latest averaged temperature, humidity, RSSI, device status, scan-window counters, and a history plot.

The history plot supports date/time range selection, quick ranges, drag-to-zoom directly on the chart, cursor tooltips that snap to samples, and visible missing-data markers when a polling window has no successful BLE reading. Historical readings are also available as JSON:

```text
http://127.0.0.1:9783/history?from=2026-05-27T00:00:00.000Z&to=2026-05-28T00:00:00.000Z
```

## Scan and discovery helpers

- `npm run test:ble-read` — read BLE advertisement data from a SwitchBot meter and print temperature/humidity
- `npm run discover` — discover BLE devices using `node-switchbot`
- `npm run scan:raw` — raw BLE scan output for nearby advertisements

## Manage script

A management helper is available at `manage.mjs` and exposed as an npm script:

```bash
npm run manage -- install
npm run manage -- uninstall
```

Other supported commands:

```bash
npm run manage -- install-service
npm run manage -- uninstall-service
npm run manage -- install-scripts
npm run manage -- uninstall-scripts
```

Common options:

- `--install-dir <dir>` — repository install path (default: repo root)
- `--bin-dir <dir>` — wrapper script install path (default: `/usr/local/bin`)
- `--service-name <name>` — systemd unit name (default: `switchbox-temp.service`)
- `--no-start` — install service without starting/restarting it
- `--dry-run` — show actions without changing anything

> Tip: use `sudo npm run manage -- install` to install both the service and wrapper CLI scripts.

## Systemd service

A sample systemd unit is available in `systemd/switchbox-temp.service`.

Adjust the paths and environment variables before enabling:

```ini
[Service]
WorkingDirectory=/opt/switchbox-temp-service
ExecStart=/usr/bin/env node /opt/switchbox-temp-service/src/index.mjs
Environment=ENABLE_BLE=true
Environment=POLL_INTERVAL_MS=30000
Environment=PORT=9783
Environment=BIND_ADDRESS=127.0.0.1
# Environment=SWITCHBOT_DEVICE_ID=your-device-id
# Environment=SWITCHBOT_DEVICE_NAME=Meter
EnvironmentFile=-/etc/default/switchbox-temp
```

To bind only to a private/VPN address without committing that IP to the repo, put the override in `/etc/default/switchbox-temp`:

```ini
BIND_ADDRESS=10.x.y.z
```

Enable and start the service:

```bash
sudo systemctl daemon-reload
sudo systemctl enable switchbox-temp.service
sudo systemctl start switchbox-temp.service
```

## Troubleshooting

- If the BLE adapter stays in `unknown`, verify Bluetooth is running:
  - `sudo systemctl status bluetooth`
  - `hciconfig`
  - `rfkill list`
- If the BLE adapter is blocked:
  - `sudo rfkill unblock bluetooth`
- If the process cannot scan, run with root or grant Node raw socket access:
  - `sudo setcap cap_net_raw+eip "$(which node)"`

## Notes

- The service currently focuses on reading SwitchBot meter temperature and humidity over BLE.
- The scanner runs frequently and averages readings over a 30-second window, while emitting a single log entry every 30 seconds.
- Passive scanning is enabled by default and the scan window is tuned for a 3-second cadence.
- The app writes JSON log lines to `/var/log/switchbox-temp-<starttime>.log` by default, rotating into a new file once a log hits 4 MB.
- Keep `src/discover.mjs` and `src/raw-scan.mjs` for device discovery and BLE scanning helper workflows.
