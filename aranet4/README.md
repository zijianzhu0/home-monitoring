# Aranet4 logger

Async BLE logger for Aranet4 using `asyncio` and `BleakScanner` advertisement readings by default. GATT reads via `BleakClient` are still available for diagnostics or fallback.

Set `ARANET4_ADDRESS` to your device MAC address, or pass `--address`.

## Setup

From the repo root:

```bash
python3 -m venv .venv
.venv/bin/pip install -r aranet4/requirements.txt
```

## Run once

```bash
.venv/bin/python aranet4/aranet4_logger.py --once
```

The logger defaults to `--source advertisement`, which parses Aranet4 manufacturer data from BLE advertisements. This requires Smart Home integrations to be enabled on the device, but avoids GATT pairing/read issues.

To force GATT reads instead:

```bash
.venv/bin/python aranet4/aranet4_logger.py --once --source gatt
```

GATT mode scans, connects, then reads the detailed current-reading characteristic (`f0cd3001-95da-4f4b-9ac8-aa55d312af0c`). Use `--reading-mode basic` to read the shorter basic current-reading characteristic (`f0cd1503-95da-4f4b-9ac8-aa55d312af0c`) instead; basic readings do not include interval/age, so those columns are written as `0`.

In GATT mode it allows 20s for scan, 20s for connect, 25s for the GATT read, and tries the read flow twice total. If the first GATT read times out/fails, it disconnects, waits briefly, rediscovers/reconnects, then retries.

## BLE diagnostics

To verify what the device exposes without parsing or writing a reading:

```bash
.venv/bin/python aranet4/aranet4_logger.py --list-services
```

This discovers/connects, prints/logs services and characteristic UUIDs, then exits.

To test a single characteristic read and print/log the raw bytes:

```bash
.venv/bin/python aranet4/aranet4_logger.py --read-uuid 00002a19-0000-1000-8000-00805f9b34fb
```

For known characteristics (battery, Aranet4 basic/detailed readings, and common device-info strings), the diagnostic output also prints a friendly parsed summary.

To run a bounded read diagnostic that tries battery, model, firmware, basic reading, then detailed reading:

```bash
.venv/bin/python aranet4/aranet4_logger.py --diagnose-reads
```

All diagnostic reads use the same `--scan-timeout`, `--connect-timeout`, `--gatt-timeout`, and `--read-attempts` retry flow as normal reads.

## Troubleshooting BLE read timeouts

If even the standard battery characteristic (`00002a19-0000-1000-8000-00805f9b34fb`) times out, the Aranet4 may require pairing/trust on the host or it may already be busy with another central device.

Try this sequence:

1. Close the Aranet phone app, or temporarily disable Bluetooth on the phone/tablet that normally connects to the sensor.
2. Pair and trust the Aranet4 from the Linux host:

```bash
bluetoothctl
scan on
# wait until you see the Aranet4 address, then:
pair <ARANET4_ADDRESS>
trust <ARANET4_ADDRESS>
connect <ARANET4_ADDRESS>
quit
```

3. Retry the logger or diagnostics:

```bash
.venv/bin/python aranet4/aranet4_logger.py --diagnose-reads
```

## Continuous SQLite logging

```bash
.venv/bin/python aranet4/aranet4_logger.py --poll-seconds 60
```

Readings go to `data/aranet4.sqlite` by default.

Runtime logs go to `logs/aranet4.log` by default. The file rotates at 1 MiB and keeps one old file (`logs/aranet4.log.1`); when it rotates again, the oldest file is deleted/replaced.

Check logs:

```bash
tail -f logs/aranet4.log
```

Override logging:

```bash
.venv/bin/python aranet4/aranet4_logger.py --poll-seconds 60 \
  --log-file logs/aranet4.log \
  --log-max-bytes 1048576 \
  --log-backups 1
```

## Optional direct InfluxDB write

If these env vars are set, each reading is also written to InfluxDB measurement
`aranet4_reading`:

```bash
export INFLUXDB_URL=http://127.0.0.1:8086
export INFLUXDB_ORG=home
export INFLUXDB_BUCKET=home_metrics
export INFLUXDB_TOKEN='...'
.venv/bin/python aranet4/aranet4_logger.py --poll-seconds 60
```

## Useful env vars

- `ARANET4_ADDRESS` (required unless `--address` is passed)
- `ARANET4_DB` (default `data/aranet4.sqlite`)
- `ARANET4_POLL_SECONDS` (default `60`)
- `ARANET4_SCAN_TIMEOUT` (default `20`)
- `ARANET4_SOURCE` (`advertisement` or `gatt`; default `advertisement`)
- `ARANET4_CONNECT_TIMEOUT` (default `20`)
- `ARANET4_GATT_TIMEOUT` (default `25`)
- `ARANET4_READ_ATTEMPTS` (default `2`)
- `ARANET4_READING_MODE` (`detailed` or `basic`; default `detailed`)
- `ARANET4_LOG_FILE` (default `logs/aranet4.log`)
- `ARANET4_LOG_MAX_BYTES` (default `1048576`)
- `ARANET4_LOG_BACKUPS` (default `1`)
