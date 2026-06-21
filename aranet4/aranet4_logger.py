#!/usr/bin/env python3
"""Async Aranet4 BLE logger.

Scans for a specific Aranet4 by MAC address, reads the current-reading GATT
characteristic, logs readings to SQLite, and optionally writes them directly to
InfluxDB v2 using line protocol.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sqlite3
import struct
import time
from logging.handlers import RotatingFileHandler
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from bleak import BleakClient, BleakScanner

DETAILED_READING_UUID = "f0cd3001-95da-4f4b-9ac8-aa55d312af0c"
BASIC_READING_UUID = "f0cd1503-95da-4f4b-9ac8-aa55d312af0c"
CURRENT_READING_UUID = DETAILED_READING_UUID
BATTERY_UUID = "00002a19-0000-1000-8000-00805f9b34fb"
MODEL_UUID = "00002a24-0000-1000-8000-00805f9b34fb"
SERIAL_UUID = "00002a25-0000-1000-8000-00805f9b34fb"
FIRMWARE_UUID = "00002a26-0000-1000-8000-00805f9b34fb"
MANUFACTURER_UUID = "00002a29-0000-1000-8000-00805f9b34fb"
DEVICE_INFO_UUIDS = {
    MODEL_UUID: "model",
    SERIAL_UUID: "serial",
    FIRMWARE_UUID: "firmware",
    MANUFACTURER_UUID: "manufacturer",
}
READING_UUIDS = {
    "detailed": DETAILED_READING_UUID,
    "basic": BASIC_READING_UUID,
}
ARANET_MANUFACTURER_ID = 1794
DEFAULT_ADDRESS = ""
DEFAULT_DB = Path("data/aranet4.sqlite")
DEFAULT_LOG = Path("logs/aranet4.log")
DEFAULT_LOG_MAX_BYTES = 1_048_576
DEFAULT_LOG_BACKUPS = 1

logger = logging.getLogger("aranet4")


@dataclass(frozen=True)
class DiscoveredAranet:
    device: object
    address: str
    name: Optional[str]
    rssi: Optional[int]


class ScanTimeoutError(TimeoutError):
    """Raised when the target is not seen during the BLE scan phase."""


class ConnectTimeoutError(TimeoutError):
    """Raised when connecting to the discovered device times out."""


class GattReadTimeoutError(TimeoutError):
    """Raised when reading the Aranet4 GATT characteristic times out."""


class GattReadError(RuntimeError):
    """Raised when reading the Aranet4 GATT characteristic fails."""


class ReadAttemptsError(RuntimeError):
    """Raised when all read attempts fail in a known phase."""


def normalize_address(address: str) -> str:
    return address.strip().casefold()


def env_bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on"}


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


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_reading_payload(raw: bytes, logged_at: datetime, mode: str) -> tuple[dict[str, int | float], datetime]:
    if mode == "detailed":
        if len(raw) < struct.calcsize("<HHHBBBHH"):
            raise ValueError(f"Unexpected detailed Aranet4 payload length: {len(raw)} bytes ({raw.hex()})")
        co2, temp_raw, pressure_raw, humidity, battery, status, interval, age = struct.unpack(
            "<HHHBBBHH", bytes(raw[:13])
        )
    elif mode == "basic":
        if len(raw) < struct.calcsize("<HHHBBB"):
            raise ValueError(f"Unexpected basic Aranet4 payload length: {len(raw)} bytes ({raw.hex()})")
        co2, temp_raw, pressure_raw, humidity, battery, status = struct.unpack("<HHHBBB", bytes(raw[:9]))
        interval = 0
        age = 0
    else:
        raise ValueError(f"Unknown Aranet4 reading mode: {mode}")

    measured_at = datetime.fromtimestamp(logged_at.timestamp() - int(age), timezone.utc)
    fields = {
        "co2_ppm": int(co2),
        "temperature_c": round(temp_raw / 20.0, 2),
        "pressure_hpa": round(pressure_raw / 10.0, 1),
        "humidity_pct": int(humidity),
        "battery_pct": int(battery),
        "status": int(status),
        "interval_s": int(interval),
        "age_s": int(age),
    }
    return fields, measured_at


def parse_reading(raw: bytes, discovered: DiscoveredAranet, mode: str) -> AranetReading:
    logged_at = utc_now()
    fields, measured_at = parse_reading_payload(raw, logged_at, mode)
    return AranetReading(
        logged_at=logged_at,
        measured_at=measured_at,
        address=discovered.address,
        name=discovered.name,
        rssi=discovered.rssi,
        co2_ppm=int(fields["co2_ppm"]),
        temperature_c=float(fields["temperature_c"]),
        pressure_hpa=float(fields["pressure_hpa"]),
        humidity_pct=int(fields["humidity_pct"]),
        battery_pct=int(fields["battery_pct"]),
        status=int(fields["status"]),
        interval_s=int(fields["interval_s"]),
        age_s=int(fields["age_s"]),
    )



def parse_advertisement_reading(raw_manufacturer_data: bytes, logged_at: datetime) -> tuple[dict[str, int | float], datetime, dict[str, object]]:
    """Parse Aranet4 manufacturer-data readings from BLE advertisements.

    Firmware >=1.2 with Smart Home integrations enabled broadcasts the current
    reading directly in manufacturer data, which avoids GATT reads and pairing.
    Layout mirrors Anrijs/Aranet4-Python's advertisement decoder.
    """
    raw = bytearray(raw_manufacturer_data)
    if len(raw) < 5:
        raise ValueError(f"Aranet manufacturer data too short: {len(raw)} bytes ({bytes(raw).hex()})")

    # Aranet4 advertisements commonly omit the leading device-type byte when
    # the local name already identifies the model. Insert Aranet4 type=0 so
    # offsets match the documented extended format.
    raw.insert(0, 0)

    flags, patch, minor, major = struct.unpack("<BBBB", raw[1:5])
    integrations = bool(flags & (1 << 5))
    disconnected = bool(flags & 1)
    version = f"v{major}.{minor}.{patch}"
    meta = {"integrations": integrations, "disconnected": disconnected, "version": version}

    if not integrations:
        raise ValueError(f"Aranet Smart Home integrations are not enabled in advertisement data ({version})")

    fmt = "<xxxxxxxxxHHHBBBHH"
    need = struct.calcsize(fmt)
    if len(raw) < need:
        raise ValueError(f"Aranet advertisement has no full reading payload: {len(raw)} bytes need {need} ({bytes(raw).hex()})")

    co2, temp_raw, pressure_raw, humidity, battery, status, interval, age = struct.unpack(fmt, bytes(raw[:need]))
    measured_at = datetime.fromtimestamp(logged_at.timestamp() - int(age), timezone.utc)
    fields = {
        "co2_ppm": int(co2),
        "temperature_c": round(temp_raw / 20.0, 2),
        "pressure_hpa": round(pressure_raw / 10.0, 1),
        "humidity_pct": int(humidity),
        "battery_pct": int(battery),
        "status": int(status),
        "interval_s": int(interval),
        "age_s": int(age),
    }
    return fields, measured_at, meta


async def read_advertisement_once(
    address: str,
    scan_timeout: float,
    allow_name_fallback: bool = False,
) -> AranetReading:
    target_address = normalize_address(address)
    loop = asyncio.get_running_loop()
    found = asyncio.Event()
    matched: Optional[AranetReading] = None
    fallback: Optional[AranetReading] = None
    last_error: Optional[str] = None
    seen_count = 0

    def make_reading(device, advertisement_data) -> AranetReading:
        device_address = getattr(device, "address", "") or ""
        adv_name = getattr(advertisement_data, "local_name", None) or getattr(device, "name", None)
        adv_rssi = getattr(advertisement_data, "rssi", None)
        manufacturer_data = getattr(advertisement_data, "manufacturer_data", {}) or {}
        if ARANET_MANUFACTURER_ID not in manufacturer_data:
            raise ValueError(f"missing Aranet manufacturer id {ARANET_MANUFACTURER_ID}")

        logged_at = utc_now()
        fields, measured_at, meta = parse_advertisement_reading(bytes(manufacturer_data[ARANET_MANUFACTURER_ID]), logged_at)
        logger.info(
            "BLE advertisement reading matched address=%s name=%r rssi=%s version=%s integrations=%s disconnected=%s",
            device_address,
            adv_name,
            adv_rssi,
            meta.get("version"),
            meta.get("integrations"),
            meta.get("disconnected"),
        )
        return AranetReading(
            logged_at=logged_at,
            measured_at=measured_at,
            address=device_address,
            name=adv_name,
            rssi=adv_rssi,
            co2_ppm=int(fields["co2_ppm"]),
            temperature_c=float(fields["temperature_c"]),
            pressure_hpa=float(fields["pressure_hpa"]),
            humidity_pct=int(fields["humidity_pct"]),
            battery_pct=int(fields["battery_pct"]),
            status=int(fields["status"]),
            interval_s=int(fields["interval_s"]),
            age_s=int(fields["age_s"]),
        )

    def detection_callback(device, advertisement_data) -> None:
        nonlocal matched, fallback, last_error, seen_count
        seen_count += 1
        device_address = getattr(device, "address", "") or ""
        adv_name = getattr(advertisement_data, "local_name", None) or getattr(device, "name", None)
        is_target = normalize_address(device_address) == target_address
        is_fallback = allow_name_fallback and adv_name and "aranet4" in adv_name.casefold()
        if not is_target and not is_fallback:
            return

        try:
            reading = make_reading(device, advertisement_data)
        except Exception as exc:
            last_error = str(exc) or exc.__class__.__name__
            if is_target:
                logger.warning("BLE advertisement target seen but not parseable: %s", last_error)
            return

        if is_target:
            matched = reading
            loop.call_soon_threadsafe(found.set)
        elif is_fallback:
            fallback = reading

    logger.info(
        "BLE advertisement scan starting target_address=%s timeout=%.1fs name_fallback=%s",
        address,
        scan_timeout,
        "enabled" if allow_name_fallback else "disabled",
    )
    scanner = BleakScanner(detection_callback=detection_callback)
    await scanner.start()
    try:
        try:
            await asyncio.wait_for(found.wait(), timeout=scan_timeout)
        except asyncio.TimeoutError as exc:
            if fallback is not None:
                logger.warning("BLE advertisement scan using name fallback address=%s name=%r rssi=%s", fallback.address, fallback.name, fallback.rssi)
                return fallback
            suffix = f"; last parse error: {last_error}" if last_error else ""
            raise ScanTimeoutError(
                f"BLE advertisement reading timeout: Aranet4 address {address} not found with parseable readings "
                f"after {scan_timeout:.1f}s ({seen_count} advertisements observed){suffix}"
            ) from exc
    finally:
        try:
            await asyncio.wait_for(scanner.stop(), timeout=5)
        except asyncio.TimeoutError:
            logger.warning("BLE advertisement scanner stop timed out after match/timeout")

    if matched is None:
        raise ScanTimeoutError(f"BLE advertisement scan ended without a parseable Aranet4 reading address={address}")
    return matched

def setup_logging(log_file: Path, max_bytes: int, backup_count: int) -> None:
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)sZ %(levelname)s %(message)s", datefmt="%Y-%m-%dT%H:%M:%S")

    file_handler = RotatingFileHandler(
        log_file,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)

    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.propagate = False


def init_db(path: Path) -> sqlite3.Connection:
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


def save_sqlite(con: sqlite3.Connection, reading: AranetReading) -> None:
    con.execute(
        """
        INSERT INTO readings (
            logged_at, measured_at, address, name, rssi, co2_ppm, temperature_c,
            pressure_hpa, humidity_pct, battery_pct, status, interval_s, age_s
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            iso(reading.logged_at),
            iso(reading.measured_at),
            reading.address,
            reading.name,
            reading.rssi,
            reading.co2_ppm,
            reading.temperature_c,
            reading.pressure_hpa,
            reading.humidity_pct,
            reading.battery_pct,
            reading.status,
            reading.interval_s,
            reading.age_s,
        ),
    )
    con.commit()


def esc_tag(value: object) -> str:
    return str(value).replace(" ", "\\ ").replace(",", "\\,").replace("=", "\\=")


def reading_to_line(reading: AranetReading) -> str:
    ts_ns = int(reading.measured_at.timestamp() * 1_000_000_000)
    name_tag = f",name={esc_tag(reading.name)}" if reading.name else ""
    rssi_field = f",rssi={reading.rssi}i" if reading.rssi is not None else ""
    return (
        f"aranet4_reading,device=aranet4,address={esc_tag(reading.address)}{name_tag} "
        f"co2_ppm={reading.co2_ppm}i,"
        f"temperature_c={reading.temperature_c},"
        f"pressure_hpa={reading.pressure_hpa},"
        f"humidity_pct={reading.humidity_pct}i,"
        f"battery_pct={reading.battery_pct}i,"
        f"status={reading.status}i,"
        f"interval_s={reading.interval_s}i,"
        f"age_s={reading.age_s}i"
        f"{rssi_field} {ts_ns}"
    )


def post_influx_sync(reading: AranetReading, url: str, org: str, bucket: str, token: str) -> None:
    endpoint = (
        f"{url.rstrip('/')}/api/v2/write?"
        f"org={urllib.parse.quote(org)}&bucket={urllib.parse.quote(bucket)}&precision=ns"
    )
    req = urllib.request.Request(
        endpoint,
        data=(reading_to_line(reading) + "\n").encode(),
        method="POST",
        headers={
            "Authorization": f"Token {token}",
            "Content-Type": "text/plain; charset=utf-8",
        },
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status >= 300:
            raise RuntimeError(f"InfluxDB write failed HTTP {resp.status}")


async def post_influx(reading: AranetReading, url: str, org: str, bucket: str, token: str) -> None:
    await asyncio.to_thread(post_influx_sync, reading, url, org, bucket, token)


async def find_device(address: str, timeout: float, allow_name_fallback: bool = False) -> DiscoveredAranet:
    """Find the configured Aranet4 with an explicit scanner callback.

    BleakScanner.find_device_by_address can miss devices on some BlueZ setups even
    when normal advertisement callbacks see them. Keep the matching logic here
    simple and phase-specific: address is authoritative; optional name fallback is
    deliberately opt-in.
    """
    target_address = normalize_address(address)
    loop = asyncio.get_running_loop()
    found = asyncio.Event()
    matched: Optional[DiscoveredAranet] = None
    fallback: Optional[DiscoveredAranet] = None
    seen_count = 0

    def detection_callback(device, advertisement_data) -> None:
        nonlocal matched, fallback, seen_count
        seen_count += 1
        device_address = getattr(device, "address", "") or ""
        adv_name = getattr(advertisement_data, "local_name", None) or getattr(device, "name", None)
        adv_rssi = getattr(advertisement_data, "rssi", None)
        discovered = DiscoveredAranet(device=device, address=device_address, name=adv_name, rssi=adv_rssi)

        if normalize_address(device_address) == target_address:
            matched = discovered
            logger.info(
                "BLE scan matched address=%s name=%r rssi=%s",
                device_address,
                adv_name,
                adv_rssi,
            )
            loop.call_soon_threadsafe(found.set)
            return

        if allow_name_fallback and adv_name and "aranet4" in adv_name.casefold():
            fallback = discovered

    logger.info(
        "BLE scan starting target_address=%s timeout=%.1fs name_fallback=%s",
        address,
        timeout,
        "enabled" if allow_name_fallback else "disabled",
    )
    scanner = BleakScanner(detection_callback=detection_callback)
    await scanner.start()
    try:
        try:
            await asyncio.wait_for(found.wait(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            if fallback is not None:
                logger.warning(
                    "BLE scan did not see target address=%s; using name fallback address=%s name=%r rssi=%s",
                    address,
                    fallback.address,
                    fallback.name,
                    fallback.rssi,
                )
                return fallback
            raise ScanTimeoutError(
                f"BLE scan timeout: Aranet4 address {address} not found after {timeout:.1f}s "
                f"({seen_count} advertisements observed)"
            ) from exc
    finally:
        try:
            await asyncio.wait_for(scanner.stop(), timeout=5)
        except asyncio.TimeoutError:
            logger.warning("BLE scanner stop timed out after match/timeout")

    if matched is None:
        raise ScanTimeoutError(f"BLE scan ended without a matched Aranet4 address={address}")
    return matched


async def connect_client(discovered: DiscoveredAranet, connect_timeout: float) -> BleakClient:
    client = BleakClient(discovered.device, timeout=connect_timeout)
    logger.info("BLE connect starting address=%s timeout=%.1fs", discovered.address, connect_timeout)
    try:
        await asyncio.wait_for(client.connect(), timeout=connect_timeout)
    except asyncio.TimeoutError as exc:
        raise ConnectTimeoutError(
            f"BLE connect timeout: address {discovered.address} after {connect_timeout:.1f}s"
        ) from exc
    except Exception:
        try:
            if client.is_connected:
                await asyncio.wait_for(client.disconnect(), timeout=5)
        except Exception:
            pass
        raise

    logger.info(
        "BLE connected address=%s name=%r is_connected=%s",
        discovered.address,
        discovered.name,
        client.is_connected,
    )
    return client


async def read_raw_once(
    address: str,
    uuid: str,
    scan_timeout: float,
    connect_timeout: float,
    gatt_timeout: float,
    allow_name_fallback: bool = False,
) -> tuple[bytes, DiscoveredAranet]:
    discovered = await find_device(address, scan_timeout, allow_name_fallback=allow_name_fallback)
    client = await connect_client(discovered, connect_timeout)
    try:
        logger.info("BLE GATT read starting uuid=%s timeout=%.1fs", uuid, gatt_timeout)
        try:
            raw = await asyncio.wait_for(client.read_gatt_char(uuid), timeout=gatt_timeout)
        except asyncio.TimeoutError as exc:
            raise GattReadTimeoutError(
                f"BLE GATT read timeout: address {discovered.address} uuid {uuid} "
                f"after {gatt_timeout:.1f}s"
            ) from exc
        except Exception as exc:
            raise GattReadError(
                f"BLE GATT read failed: address {discovered.address} uuid {uuid}: {exc}"
            ) from exc
        raw_bytes = bytes(raw)
        logger.info("BLE GATT read success uuid=%s len=%s raw_hex=%s", uuid, len(raw_bytes), raw_bytes.hex())
        return raw_bytes, discovered
    finally:
        if client.is_connected:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception:
                pass


async def read_raw_with_retries(
    address: str,
    uuid: str,
    scan_timeout: float,
    connect_timeout: float,
    gatt_timeout: float,
    read_attempts: int,
    allow_name_fallback: bool = False,
) -> tuple[bytes, DiscoveredAranet]:
    attempts = max(1, read_attempts)
    last_exc: Optional[BaseException] = None
    last_phase = "unknown"

    for attempt in range(1, attempts + 1):
        try:
            logger.info("BLE read attempt %s/%s starting uuid=%s", attempt, attempts, uuid)
            return await read_raw_once(
                address,
                uuid,
                scan_timeout,
                connect_timeout,
                gatt_timeout,
                allow_name_fallback=allow_name_fallback,
            )
        except ConnectTimeoutError as exc:
            last_exc = exc
            last_phase = "connect"
        except (GattReadTimeoutError, GattReadError) as exc:
            last_exc = exc
            last_phase = "GATT read"
        except Exception as exc:
            last_exc = exc
            last_phase = "connect" if isinstance(exc, ScanTimeoutError) else "GATT read"

        detail = str(last_exc) or last_exc.__class__.__name__
        if attempt >= attempts:
            raise ReadAttemptsError(f"BLE {last_phase} failed after {attempts} attempt(s): {detail}") from last_exc

        logger.warning(
            "BLE %s attempt %s/%s failed uuid=%s: %s; rediscovering after backoff",
            last_phase,
            attempt,
            attempts,
            uuid,
            detail,
        )
        await asyncio.sleep(min(2.0, 0.5 * attempt))

    raise ReadAttemptsError(f"BLE {last_phase} failed after {attempts} attempt(s)") from last_exc


async def read_once(
    address: str,
    scan_timeout: float,
    connect_timeout: float,
    gatt_timeout: float,
    read_attempts: int,
    allow_name_fallback: bool = False,
    reading_mode: str = "detailed",
) -> AranetReading:
    uuid = READING_UUIDS[reading_mode]
    raw, discovered = await read_raw_with_retries(
        address,
        uuid,
        scan_timeout,
        connect_timeout,
        gatt_timeout,
        read_attempts,
        allow_name_fallback=allow_name_fallback,
    )
    return parse_reading(raw, discovered, reading_mode)


def service_uuid(value: object) -> str:
    return str(getattr(value, "uuid", value))


def characteristic_uuid(value: object) -> str:
    return str(getattr(value, "uuid", value))


async def list_services(args: argparse.Namespace) -> int:
    discovered = await find_device(args.address, args.scan_timeout, allow_name_fallback=args.allow_name_fallback)
    client = await connect_client(discovered, args.connect_timeout)
    try:
        services = None
        getter = getattr(client, "get_services", None)
        if getter is not None:
            maybe = getter()
            services = await maybe if hasattr(maybe, "__await__") else maybe
        if services is None:
            services = getattr(client, "services", None)
        if services is None:
            raise RuntimeError("BLE service listing unavailable in this Bleak version/backend")

        try:
            service_iter = list(services)
        except TypeError:
            service_iter = []
        if not service_iter and hasattr(services, "services"):
            service_iter = list(getattr(services, "services", {}).values())
        if not service_iter and hasattr(services, "values"):
            service_iter = list(services.values())

        lines = [f"Services for {discovered.address} name={discovered.name!r}:"]
        for service in service_iter:
            lines.append(f"service {service_uuid(service)}")
            chars = getattr(service, "characteristics", []) or []
            for char in chars:
                props = getattr(char, "properties", None)
                props_text = f" properties={','.join(props)}" if props else ""
                lines.append(f"  characteristic {characteristic_uuid(char)}{props_text}")

        if len(lines) == 1:
            lines.append("(no services reported)")
        for line in lines:
            logger.info(line)
            print(line)
        return 0
    finally:
        if client.is_connected:
            try:
                await asyncio.wait_for(client.disconnect(), timeout=5)
            except Exception:
                pass




def decode_text_value(raw: bytes) -> str:
    return raw.rstrip(b"\x00").decode("utf-8", errors="replace")


def format_reading_summary(raw: bytes, mode: str) -> str:
    fields, measured_at = parse_reading_payload(raw, utc_now(), mode)
    missing = "" if mode == "detailed" else " interval_s=missing age_s=missing"
    return (
        f"{mode}_reading co2_ppm={fields['co2_ppm']} "
        f"temperature_c={fields['temperature_c']} pressure_hpa={fields['pressure_hpa']} "
        f"humidity_pct={fields['humidity_pct']} battery_pct={fields['battery_pct']} "
        f"status={fields['status']} interval_s={fields['interval_s']} age_s={fields['age_s']} "
        f"measured_at={iso(measured_at)}{missing}"
    )


def format_raw_read(uuid: str, raw: bytes) -> str:
    normalized_uuid = uuid.casefold()
    parts = [f"uuid={uuid}", f"len={len(raw)}", f"raw_hex={raw.hex()}"]
    if len(raw) == 1:
        value = raw[0]
        if normalized_uuid == BATTERY_UUID:
            parts.append(f"battery_pct={value}")
        else:
            parts.append(f"uint8={value}")
    try:
        if normalized_uuid == BASIC_READING_UUID:
            parts.append(format_reading_summary(raw, "basic"))
        elif normalized_uuid == DETAILED_READING_UUID:
            parts.append(format_reading_summary(raw, "detailed"))
        elif normalized_uuid in DEVICE_INFO_UUIDS:
            label = DEVICE_INFO_UUIDS[normalized_uuid]
            parts.append(f"{label}={decode_text_value(raw)!r}")
    except Exception as exc:
        parts.append(f"parse_error={str(exc) or exc.__class__.__name__!r}")
    return " ".join(parts)


async def read_uuid(args: argparse.Namespace, uuid: str) -> tuple[bytes, DiscoveredAranet]:
    raw, discovered = await read_raw_with_retries(
        args.address,
        uuid,
        args.scan_timeout,
        args.connect_timeout,
        args.gatt_timeout,
        args.read_attempts,
        allow_name_fallback=args.allow_name_fallback,
    )
    line = f"Read success address={discovered.address} name={discovered.name!r} {format_raw_read(uuid, raw)}"
    logger.info(line)
    print(line)
    return raw, discovered


async def diagnose_reads(args: argparse.Namespace) -> int:
    failures = 0
    checks = (
        ("battery", BATTERY_UUID),
        ("model", MODEL_UUID),
        ("firmware", FIRMWARE_UUID),
        ("basic reading", BASIC_READING_UUID),
        ("detailed reading", DETAILED_READING_UUID),
    )
    for label, uuid in checks:
        print(f"Diagnosing {label} read uuid={uuid}")
        logger.info("Diagnosing %s read uuid=%s", label, uuid)
        try:
            raw, discovered = await read_uuid(args, uuid)
            logger.info(
                "diagnose %s read ok address=%s uuid=%s len=%s raw_hex=%s",
                label,
                discovered.address,
                uuid,
                len(raw),
                raw.hex(),
            )
            print(f"Read ok label={label} uuid={uuid} len={len(raw)}")
        except Exception as exc:
            failures += 1
            detail = str(exc) or exc.__class__.__name__
            line = f"Read failed label={label} uuid={uuid}: {detail}"
            logger.error(line)
            print(line)
    return 1 if failures else 0


async def run(args: argparse.Namespace) -> int:
    if args.list_services:
        try:
            return await list_services(args)
        except Exception as exc:
            detail = str(exc) or exc.__class__.__name__
            logger.error("aranet4 list-services error: %s", detail)
            return 1

    if args.read_uuid:
        try:
            await read_uuid(args, args.read_uuid)
            return 0
        except Exception as exc:
            detail = str(exc) or exc.__class__.__name__
            logger.error("aranet4 read-uuid error uuid=%s: %s", args.read_uuid, detail)
            print(f"Read failed uuid={args.read_uuid}: {detail}")
            return 1

    if args.diagnose_reads:
        return await diagnose_reads(args)

    con = init_db(args.db)
    influx_enabled = bool(args.influx_url and args.influx_org and args.influx_bucket and args.influx_token)

    if args.once:
        readings = 1
    else:
        readings = None

    count = 0
    while readings is None or count < readings:
        started = time.monotonic()
        try:
            if args.source == "advertisement":
                reading = await read_advertisement_once(
                    args.address,
                    args.scan_timeout,
                    allow_name_fallback=args.allow_name_fallback,
                )
            else:
                reading = await read_once(
                    args.address,
                    args.scan_timeout,
                    args.connect_timeout,
                    args.gatt_timeout,
                    args.read_attempts,
                    allow_name_fallback=args.allow_name_fallback,
                    reading_mode=args.reading_mode,
                )
            save_sqlite(con, reading)
            if influx_enabled:
                await post_influx(reading, args.influx_url, args.influx_org, args.influx_bucket, args.influx_token)
            logger.info(
                "Aranet4 %s: CO2=%sppm temp=%.2fC humidity=%s%% pressure=%.1fhPa battery=%s%% age=%ss rssi=%s %s",
                reading.address,
                reading.co2_ppm,
                reading.temperature_c,
                reading.humidity_pct,
                reading.pressure_hpa,
                reading.battery_pct,
                reading.age_s,
                reading.rssi,
                "wrote=influx+sqlite" if influx_enabled else "wrote=sqlite",
            )
            count += 1
        except Exception as exc:
            detail = str(exc) or exc.__class__.__name__
            logger.error("aranet4 logger error: %s", detail)
            if args.once:
                return 1

        if readings is None:
            elapsed = time.monotonic() - started
            await asyncio.sleep(max(0.0, args.poll_seconds - elapsed))

    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Log Aranet4 readings over BLE using asyncio + BleakScanner")
    parser.add_argument("--address", default=os.environ.get("ARANET4_ADDRESS", DEFAULT_ADDRESS))
    parser.add_argument("--db", type=Path, default=Path(os.environ.get("ARANET4_DB", DEFAULT_DB)))
    parser.add_argument("--poll-seconds", type=float, default=float(os.environ.get("ARANET4_POLL_SECONDS", "60")))
    parser.add_argument("--scan-timeout", type=float, default=float(os.environ.get("ARANET4_SCAN_TIMEOUT", "20")))
    parser.add_argument("--connect-timeout", type=float, default=float(os.environ.get("ARANET4_CONNECT_TIMEOUT", "20")))
    parser.add_argument("--gatt-timeout", type=float, default=float(os.environ.get("ARANET4_GATT_TIMEOUT", "25")))
    parser.add_argument("--read-attempts", type=int, default=int(os.environ.get("ARANET4_READ_ATTEMPTS", "2")))
    parser.add_argument(
        "--source",
        choices=("advertisement", "gatt"),
        default=os.environ.get("ARANET4_SOURCE", "advertisement"),
        help="normal logger data source: advertisement uses BleakScanner manufacturer data (default), gatt connects and reads a characteristic",
    )
    parser.add_argument(
        "--reading-mode",
        choices=("detailed", "basic"),
        default=os.environ.get("ARANET4_READING_MODE", "detailed"),
        help="GATT reading characteristic to use when --source=gatt: detailed=f0cd3001 (default), basic=f0cd1503",
    )
    parser.add_argument("--list-services", action="store_true", help="discover/connect, print BLE services and characteristics, then exit")
    parser.add_argument("--read-uuid", help="discover/connect, read one arbitrary characteristic UUID, print raw diagnostics, then exit")
    parser.add_argument("--diagnose-reads", action="store_true", help="try battery, model, firmware, basic reading, and detailed reading UUIDs, then exit")
    parser.add_argument("--once", action="store_true", help="read one sample, write it, then exit")
    parser.add_argument(
        "--allow-name-fallback",
        action="store_true",
        default=env_bool("ARANET4_ALLOW_NAME_FALLBACK", False),
        help="if the configured address is not seen, use the first advertisement whose name contains Aranet4",
    )
    parser.add_argument("--log-file", type=Path, default=Path(os.environ.get("ARANET4_LOG_FILE", DEFAULT_LOG)))
    parser.add_argument("--log-max-bytes", type=int, default=int(os.environ.get("ARANET4_LOG_MAX_BYTES", str(DEFAULT_LOG_MAX_BYTES))))
    parser.add_argument("--log-backups", type=int, default=int(os.environ.get("ARANET4_LOG_BACKUPS", str(DEFAULT_LOG_BACKUPS))))
    parser.add_argument("--influx-url", default=os.environ.get("INFLUXDB_URL", ""))
    parser.add_argument("--influx-org", default=os.environ.get("INFLUXDB_ORG", ""))
    parser.add_argument("--influx-bucket", default=os.environ.get("INFLUXDB_BUCKET", ""))
    parser.add_argument("--influx-token", default=os.environ.get("INFLUXDB_TOKEN", os.environ.get("INFLUXDB_ADMIN_TOKEN", "")))
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    setup_logging(args.log_file, args.log_max_bytes, args.log_backups)
    logger.info(
        "starting Aranet4 logger address=%s db=%s log_file=%s log_max_bytes=%s log_backups=%s name_fallback=%s source=%s gatt_timeout=%.1fs read_attempts=%s reading_mode=%s list_services=%s read_uuid=%s diagnose_reads=%s",
        args.address,
        args.db,
        args.log_file,
        args.log_max_bytes,
        args.log_backups,
        args.allow_name_fallback,
        args.source,
        args.gatt_timeout,
        args.read_attempts,
        args.reading_mode,
        args.list_services,
        args.read_uuid,
        args.diagnose_reads,
    )
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
