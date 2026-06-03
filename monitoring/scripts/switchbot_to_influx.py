#!/usr/bin/env python3
import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

URL = os.environ.get('INFLUXDB_URL', 'http://influxdb:8086').rstrip('/')
ORG = os.environ['INFLUXDB_ORG']
BUCKET = os.environ['INFLUXDB_BUCKET']
TOKEN = os.environ['INFLUXDB_TOKEN']
DB = Path(os.environ.get('SWITCHBOT_DB', '/data/switchbox-temp.sqlite'))
POLL = float(os.environ.get('POLL_SECONDS', '15'))
STATE = Path('/tmp/switchbot_to_influx_state.json')


def esc_tag(v):
    return str(v).replace(' ', '\\ ').replace(',', '\\,').replace('=', '\\=')


def esc_str(v):
    return '"' + str(v).replace('\\', '\\\\').replace('"', '\\"') + '"'


def ts_ns(iso):
    return int(datetime.fromisoformat(iso.replace('Z', '+00:00')).timestamp() * 1_000_000_000)


def load_state():
    try:
        return json.loads(STATE.read_text())
    except Exception:
        return {'last_reading_id': 0, 'last_gap_id': 0, 'bootstrapped': False}


def save_state(state):
    STATE.write_text(json.dumps(state))


def line(measurement, tags, fields, timestamp_ns):
    tag_part = ''.join(f',{esc_tag(k)}={esc_tag(v)}' for k, v in tags.items())
    field_parts = []
    for k, v in fields.items():
        if v is None:
            continue
        if isinstance(v, int):
            field_parts.append(f'{esc_tag(k)}={v}i')
        elif isinstance(v, float):
            field_parts.append(f'{esc_tag(k)}={v}')
        else:
            field_parts.append(f'{esc_tag(k)}={esc_str(v)}')
    if not field_parts:
        return None
    return f'{measurement}{tag_part} {",".join(field_parts)} {timestamp_ns}'


def post(lines):
    if not lines:
        return
    endpoint = f'{URL}/api/v2/write?org={urllib.parse.quote(ORG)}&bucket={urllib.parse.quote(BUCKET)}&precision=ns'
    req = urllib.request.Request(endpoint, data=('\n'.join(lines) + '\n').encode(), method='POST')
    req.add_header('Authorization', f'Token {TOKEN}')
    req.add_header('Content-Type', 'text/plain; charset=utf-8')
    with urllib.request.urlopen(req, timeout=10) as resp:
        if resp.status >= 300:
            raise RuntimeError(f'InfluxDB write failed HTTP {resp.status}')


def connect():
    con = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    return con


def sync_once(state):
    if not DB.exists():
        print(f'waiting for {DB}', flush=True)
        return state
    con = connect()
    try:
        if not state.get('bootstrapped'):
            # Import all existing history once; future container restarts resume by id.
            state['last_reading_id'] = 0
            state['last_gap_id'] = 0
            state['bootstrapped'] = True
        reading_rows = con.execute(
            'select id,time,temperature_c,humidity_pct,rssi,scans_in_window from readings where id > ? order by id limit 5000',
            (int(state.get('last_reading_id', 0)),)
        ).fetchall()
        gap_rows = con.execute(
            'select id,time,error,scans_attempted,successful_scans,failed_scans from reading_gaps where id > ? order by id limit 5000',
            (int(state.get('last_gap_id', 0)),)
        ).fetchall()
    finally:
        con.close()
    lines=[]
    for r in reading_rows:
        lines.append(line('switchbot_reading', {'device':'switchbox'}, {
            'temperature_c': float(r['temperature_c']),
            'humidity_pct': float(r['humidity_pct']),
            'rssi': float(r['rssi']) if r['rssi'] is not None else None,
            'scans_in_window': int(r['scans_in_window']),
        }, ts_ns(r['time'])))
        state['last_reading_id'] = max(int(state.get('last_reading_id', 0)), int(r['id']))
    for r in gap_rows:
        lines.append(line('switchbot_gap', {'device':'switchbox'}, {
            'gap': 1,
            'error': r['error'],
            'scans_attempted': int(r['scans_attempted']),
            'successful_scans': int(r['successful_scans']),
            'failed_scans': int(r['failed_scans']),
        }, ts_ns(r['time'])))
        state['last_gap_id'] = max(int(state.get('last_gap_id', 0)), int(r['id']))
    post([x for x in lines if x])
    if lines:
        print(f'wrote {len(lines)} switchbot points; reading_id={state["last_reading_id"]} gap_id={state["last_gap_id"]}', flush=True)
    save_state(state)
    return state


def wait_influx():
    for _ in range(60):
        try:
            with urllib.request.urlopen(f'{URL}/health', timeout=3) as resp:
                if resp.status < 500:
                    return
        except Exception:
            pass
        time.sleep(2)


def main():
    wait_influx()
    state = load_state()
    while True:
        try:
            state = sync_once(state)
        except Exception as e:
            print(f'switchbot sync error: {e}', flush=True)
        time.sleep(POLL)

if __name__ == '__main__':
    main()
