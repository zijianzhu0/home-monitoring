#!/usr/bin/env python3
"""Unified BLE advertisement logger for Aranet4 + SwitchBot meter.

One long-lived BleakScanner listens to all advertisements and periodically writes
both sensors to their existing SQLite schemas and InfluxDB measurements. This
avoids multiple containers repeatedly starting/stopping scans on one adapter.
"""
from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
import struct
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from bleak import BleakScanner

ARANET_MANUFACTURER_ID = 1794  # 0x0702
SWITCHBOT_COMPANY_IDS = {0x6909, 0x0969}

logger = logging.getLogger("unified_ble")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_address(address: str) -> str:
    return str(address or "").lower().replace(":", "").strip()


def esc_tag(value: object) -> str:
    return str(value).replace(" ", "\\ ").replace(",", "\\,").replace("=", "\\=")


def setup_logging(log_file: Path, max_bytes: int, backup_count: int) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S")
    file_handler = RotatingFileHandler(log_file, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
    file_handler.setFormatter(formatter)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.propagate = False


@dataclass(frozen=True)
class AranetReading:
    logged_at: datetime
    measured_at: datetime
    address: str
    name: Optional[str]
    rssi: Optional[int]
    co2_ppm: int
    temperature_c: float
    pressure_hpa: float
    humidity_pct: int
    battery_pct: int
    status: int
    interval_s: int
    age_s: int


@dataclass(frozen=True)
class SwitchBotReading:
    time: datetime
    address: str
    temperature_c: float
    humidity_pct: float
    rssi: Optional[int]


class SharedState:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.latest_aranet: Optional[AranetReading] = None
        self.latest_switchbot: Optional[SwitchBotReading] = None
        self.aranet_seen = 0
        self.switchbot_seen = 0


def init_aranet_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            logged_at TEXT NOT NULL,
            measured_at TEXT NOT NULL,
            address TEXT NOT NULL,
            name TEXT,
            rssi INTEGER,
            co2_ppm INTEGER NOT NULL,
            temperature_c REAL NOT NULL,
            pressure_hpa REAL NOT NULL,
            humidity_pct INTEGER NOT NULL,
            battery_pct INTEGER NOT NULL,
            status INTEGER NOT NULL,
            interval_s INTEGER NOT NULL,
            age_s INTEGER NOT NULL
        )
        """
    )
    con.commit()
    return con


def init_switchbot_db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS readings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            time TEXT NOT NULL,
            temperature_c REAL NOT NULL,
            humidity_pct REAL NOT NULL,
            rssi REAL,
            scans_in_window INTEGER NOT NULL
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_readings_time ON readings(time)")
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS reading_gaps (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            time TEXT NOT NULL,
            error TEXT NOT NULL,
            scans_attempted INTEGER NOT NULL,
            successful_scans INTEGER NOT NULL,
            failed_scans INTEGER NOT NULL
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_reading_gaps_time ON reading_gaps(time)")
    con.commit()
    return con


def save_aranet(con: sqlite3.Connection, r: AranetReading) -> None:
    con.execute(
        """
        INSERT INTO readings (logged_at, measured_at, address, name, rssi, co2_ppm, temperature_c,
                              pressure_hpa, humidity_pct, battery_pct, status, interval_s, age_s)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (iso(r.logged_at), iso(r.measured_at), r.address, r.name, r.rssi, r.co2_ppm, r.temperature_c,
         r.pressure_hpa, r.humidity_pct, r.battery_pct, r.status, r.interval_s, r.age_s),
    )
    con.commit()


def save_switchbot(con: sqlite3.Connection, r: SwitchBotReading, scans_in_window: int) -> None:
    con.execute(
        "INSERT INTO readings (time, temperature_c, humidity_pct, rssi, scans_in_window) VALUES (?, ?, ?, ?, ?)",
        (iso(r.time), r.temperature_c, r.humidity_pct, r.rssi, scans_in_window),
    )
    con.commit()


def save_switchbot_gap(con: sqlite3.Connection, error: str, attempted: int, successful: int, failed: int) -> None:
    con.execute(
        "INSERT INTO reading_gaps (time, error, scans_attempted, successful_scans, failed_scans) VALUES (?, ?, ?, ?, ?)",
        (iso(utc_now()), error, attempted, successful, failed),
    )
    con.commit()


def parse_aranet(raw_manufacturer_data: bytes, logged_at: datetime) -> tuple[dict[str, int | float], datetime, dict[str, object]]:
    raw = bytearray(raw_manufacturer_data)
    if len(raw) < 5:
        raise ValueError(f"Aranet manufacturer data too short: {len(raw)} bytes")
    raw.insert(0, 0)
    flags, patch, minor, major = struct.unpack("<BBBB", raw[1:5])
    integrations = bool(flags & (1 << 5))
    disconnected = bool(flags & 1)
    version = f"v{major}.{minor}.{patch}"
    if not integrations:
        raise ValueError(f"Aranet Smart Home integrations disabled ({version})")
    fmt = "<xxxxxxxxxHHHBBBHH"
    need = struct.calcsize(fmt)
    if len(raw) < need:
        raise ValueError(f"Aranet advertisement too short: {len(raw)} need {need}")
    co2, temp_raw, pressure_raw, humidity, battery, status, interval, age = struct.unpack(fmt, bytes(raw[:need]))
    measured_at = datetime.fromtimestamp(logged_at.timestamp() - int(age), timezone.utc)
    return {
        "co2_ppm": int(co2),
        "temperature_c": round(temp_raw / 20.0, 2),
        "pressure_hpa": round(pressure_raw / 10.0, 1),
        "humidity_pct": int(humidity),
        "battery_pct": int(battery),
        "status": int(status),
        "interval_s": int(interval),
        "age_s": int(age),
    }, measured_at, {"integrations": integrations, "disconnected": disconnected, "version": version}


def parse_switchbot_payload(payload: bytes) -> Optional[tuple[float, float]]:
    if len(payload) < 5:
        return None
    temperature = float((payload[3] & 0x7F) + ((payload[2] & 0x0F) * 0.1))
    humidity = float(payload[4] & 0x7F)
    if temperature < -40 or temperature > 60 or humidity < 0 or humidity > 100:
        return None
    return temperature, humidity


def format_mac(raw: bytes) -> str:
    return ":".join(f"{b:02X}" for b in raw)


def aranet_line(r: AranetReading) -> str:
    ts_ns = int(r.measured_at.timestamp() * 1_000_000_000)
    name_tag = f",name={esc_tag(r.name)}" if r.name else ""
    rssi_field = f",rssi={r.rssi}i" if r.rssi is not None else ""
    return (
        f"aranet4_reading,device=aranet4,address={esc_tag(r.address)}{name_tag} "
        f"co2_ppm={r.co2_ppm}i,temperature_c={r.temperature_c},pressure_hpa={r.pressure_hpa},"
        f"humidity_pct={r.humidity_pct}i,battery_pct={r.battery_pct}i,status={r.status}i,"
        f"interval_s={r.interval_s}i,age_s={r.age_s}i{rssi_field} {ts_ns}"
    )


def switchbot_line(r: SwitchBotReading, scans_in_window: int) -> str:
    ts_ns = int(r.time.timestamp() * 1_000_000_000)
    fields = f"temperature_c={r.temperature_c},humidity_pct={r.humidity_pct},scans_in_window={scans_in_window}i"
    if r.rssi is not None:
        fields += f",rssi={float(r.rssi)}"
    return f"switchbot_reading,device=switchbox {fields} {ts_ns}"


def switchbot_gap_line(error: str, attempted: int, successful: int, failed: int, when: datetime) -> str:
    ts_ns = int(when.timestamp() * 1_000_000_000)
    safe_error = str(error).replace('\\', '\\\\').replace('"', '\\"')
    return (
        "switchbot_gap,device=switchbox "
        f"gap=1i,error=\"{safe_error}\",scans_attempted={attempted}i,"
        f"successful_scans={successful}i,failed_scans={failed}i {ts_ns}"
    )


def post_influx(lines: list[str], url: str, org: str, bucket: str, token: str) -> None:
    if not lines or not (url and org and bucket and token):
        return
    endpoint = f"{url.rstrip('/')}/api/v2/write?org={urllib.parse.quote(org)}&bucket={urllib.parse.quote(bucket)}&precision=ns"
    req = urllib.request.Request(
        endpoint,
        data=("\n".join(lines) + "\n").encode(),
        method="POST",
        headers={"Authorization": f"Token {token}", "Content-Type": "text/plain; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"InfluxDB write failed HTTP {resp.status}")


async def start_scanner(state: SharedState, aranet_address: str, switchbot_address: str) -> BleakScanner:
    aranet_target = normalize_address(aranet_address)
    switchbot_target = normalize_address(switchbot_address)

    def callback(device, adv) -> None:
        address = getattr(device, "address", "") or ""
        address_norm = normalize_address(address)
        name = getattr(adv, "local_name", None) or getattr(device, "name", None)
        rssi = getattr(adv, "rssi", None)
        mfg = getattr(adv, "manufacturer_data", {}) or {}
        now = utc_now()

        if address_norm == aranet_target and ARANET_MANUFACTURER_ID in mfg:
            try:
                fields, measured_at, meta = parse_aranet(bytes(mfg[ARANET_MANUFACTURER_ID]), now)
                reading = AranetReading(
                    logged_at=now, measured_at=measured_at, address=address, name=name, rssi=rssi,
                    co2_ppm=int(fields["co2_ppm"]), temperature_c=float(fields["temperature_c"]),
                    pressure_hpa=float(fields["pressure_hpa"]), humidity_pct=int(fields["humidity_pct"]),
                    battery_pct=int(fields["battery_pct"]), status=int(fields["status"]),
                    interval_s=int(fields["interval_s"]), age_s=int(fields["age_s"]),
                )
            except Exception as exc:
                logger.warning("Aranet advertisement parse failed address=%s error=%s", address, exc)
            else:
                async def set_aranet() -> None:
                    async with state.lock:
                        state.latest_aranet = reading
                        state.aranet_seen += 1
                asyncio.get_running_loop().create_task(set_aranet())

        for company_id, data in mfg.items():
            value = bytes(data)
            if company_id not in SWITCHBOT_COMPANY_IDS or len(value) < 11:
                continue
            embedded_mac = format_mac(value[:6])
            if address_norm != switchbot_target and normalize_address(embedded_mac) != switchbot_target:
                continue
            parsed = parse_switchbot_payload(value[6:])
            if not parsed:
                logger.warning("SwitchBot payload parse failed address=%s embedded_mac=%s data=%s", address, embedded_mac, value.hex())
                continue
            temp_c, humidity_pct = parsed
            reading = SwitchBotReading(now, address, temp_c, humidity_pct, rssi)
            async def set_switchbot() -> None:
                async with state.lock:
                    state.latest_switchbot = reading
                    state.switchbot_seen += 1
            asyncio.get_running_loop().create_task(set_switchbot())

    scanner = BleakScanner(callback)
    await scanner.start()
    logger.info("Unified BLE scanner started aranet=%s switchbot=%s", aranet_address, switchbot_address)
    return scanner


async def periodic_writer(args, state: SharedState) -> None:
    aranet_con = init_aranet_db(args.aranet_db)
    switchbot_con = init_switchbot_db(args.switchbot_db)
    last_aranet_seen = 0
    last_switchbot_seen = 0
    consecutive_both_gaps = 0
    while True:
        await asyncio.sleep(args.poll_seconds)
        lines: list[str] = []
        async with state.lock:
            aranet = state.latest_aranet
            aranet_seen = state.aranet_seen
            switchbot = state.latest_switchbot
            switchbot_seen = state.switchbot_seen
            state.latest_aranet = None
            state.latest_switchbot = None

        aranet_delta = aranet_seen - last_aranet_seen
        switchbot_delta = switchbot_seen - last_switchbot_seen
        last_aranet_seen = aranet_seen
        last_switchbot_seen = switchbot_seen

        try:
            should_restart = False
            if aranet:
                save_aranet(aranet_con, aranet)
                lines.append(aranet_line(aranet))
                logger.info(
                    "Aranet saved address=%s CO2=%s temp=%.2fC humidity=%s%% rssi=%s seen_in_window=%s",
                    aranet.address, aranet.co2_ppm, aranet.temperature_c, aranet.humidity_pct, aranet.rssi, aranet_delta,
                )
            else:
                logger.error("Aranet gap: no matching advertisement in %.1fs window", args.poll_seconds)

            if switchbot:
                save_switchbot(switchbot_con, switchbot, max(1, switchbot_delta))
                lines.append(switchbot_line(switchbot, max(1, switchbot_delta)))
                logger.info(
                    "SwitchBot saved address=%s temp=%.1fC humidity=%.0f%% rssi=%s seen_in_window=%s",
                    switchbot.address, switchbot.temperature_c, switchbot.humidity_pct, switchbot.rssi, switchbot_delta,
                )
            else:
                error = "No successful scans in this window"
                save_switchbot_gap(switchbot_con, error, 1, 0, 1)
                lines.append(switchbot_gap_line(error, 1, 0, 1, utc_now()))
                logger.error("SwitchBot gap: no matching advertisement in %.1fs window", args.poll_seconds)

            if aranet or switchbot:
                consecutive_both_gaps = 0
            else:
                consecutive_both_gaps += 1
                logger.error(
                    "Both BLE sensors missing for %s consecutive window(s); restart threshold=%s",
                    consecutive_both_gaps,
                    args.restart_after_both_gaps,
                )
                if args.restart_after_both_gaps > 0 and consecutive_both_gaps >= args.restart_after_both_gaps:
                    should_restart = True
                    logger.critical(
                        "Both BLE sensors have been missing for %.1fs; exiting so Docker restart policy resets Bleak/BlueZ state",
                        args.poll_seconds * consecutive_both_gaps,
                    )

            await asyncio.to_thread(post_influx, lines, args.influx_url, args.influx_org, args.influx_bucket, args.influx_token)
            if should_restart:
                raise SystemExit(75)
        except Exception as exc:
            logger.error("Unified BLE write/post error: %s", str(exc) or exc.__class__.__name__)


def parse_args():
    import argparse
    p = argparse.ArgumentParser(description="Unified BLE advertisement logger for Aranet4 + SwitchBot")
    p.add_argument("--aranet-address", default=os.environ.get("ARANET4_ADDRESS", ""))
    p.add_argument("--switchbot-address", default=os.environ.get("SWITCHBOT_DEVICE_ID", os.environ.get("MAC_ADDRESS", "")))
    p.add_argument("--aranet-db", type=Path, default=Path(os.environ.get("ARANET4_DB", "/data/aranet4.sqlite")))
    p.add_argument("--switchbot-db", type=Path, default=Path(os.environ.get("SWITCHBOT_DB", "/switchbot-data/switchbox-temp.sqlite")))
    p.add_argument("--poll-seconds", type=float, default=float(os.environ.get("UNIFIED_BLE_POLL_SECONDS", "60")))
    p.add_argument("--log-file", type=Path, default=Path(os.environ.get("UNIFIED_BLE_LOG_FILE", "/logs/unified-ble.log")))
    p.add_argument("--log-max-bytes", type=int, default=int(os.environ.get("UNIFIED_BLE_LOG_MAX_BYTES", "1048576")))
    p.add_argument("--log-backups", type=int, default=int(os.environ.get("UNIFIED_BLE_LOG_BACKUPS", "2")))
    p.add_argument(
        "--restart-after-both-gaps",
        type=int,
        default=int(os.environ.get("UNIFIED_BLE_RESTART_AFTER_BOTH_GAPS", "3")),
        help="Exit after this many consecutive windows where both sensors are missing; Docker restart policy recovers the process. 0 disables.",
    )
    p.add_argument("--influx-url", default=os.environ.get("INFLUXDB_URL", ""))
    p.add_argument("--influx-org", default=os.environ.get("INFLUXDB_ORG", ""))
    p.add_argument("--influx-bucket", default=os.environ.get("INFLUXDB_BUCKET", ""))
    p.add_argument("--influx-token", default=os.environ.get("INFLUXDB_TOKEN", os.environ.get("INFLUXDB_ADMIN_TOKEN", "")))
    return p.parse_args()


async def main_async() -> int:
    args = parse_args()
    setup_logging(args.log_file, args.log_max_bytes, args.log_backups)
    logger.info(
        "starting unified BLE logger aranet=%s switchbot=%s aranet_db=%s switchbot_db=%s poll=%.1fs influx=%s",
        args.aranet_address, args.switchbot_address, args.aranet_db, args.switchbot_db, args.poll_seconds, bool(args.influx_url),
    )
    state = SharedState()
    scanner = await start_scanner(state, args.aranet_address, args.switchbot_address)
    try:
        await periodic_writer(args, state)
    finally:
        await scanner.stop()
    return 0


def main() -> int:
    return asyncio.run(main_async())


if __name__ == "__main__":
    raise SystemExit(main())
