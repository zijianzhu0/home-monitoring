#!/usr/bin/env python3
import os, time, urllib.parse, urllib.request
from pathlib import Path
URL=os.environ.get('INFLUXDB_URL','http://influxdb:8086').rstrip('/')
ORG=os.environ['INFLUXDB_ORG']; BUCKET=os.environ['INFLUXDB_BUCKET']; TOKEN=os.environ['INFLUXDB_TOKEN']
SYS=Path(os.environ.get('HOST_SYS','/host/sys'))
POLL=float(os.environ.get('POLL_SECONDS','5'))
prev={}
def esc(v): return str(v).replace(' ', '\\ ').replace(',', '\\,').replace('=', '\\=')
def post(lines):
    if not lines: return
    u=f"{URL}/api/v2/write?org={urllib.parse.quote(ORG)}&bucket={urllib.parse.quote(BUCKET)}&precision=ns"
    req=urllib.request.Request(u, data=('\n'.join(lines)+'\n').encode(), method='POST')
    req.add_header('Authorization', f'Token {TOKEN}')
    with urllib.request.urlopen(req, timeout=5) as r: r.read()
def zones():
    for z in (SYS/'class/powercap').glob('intel-rapl:*'):
        try:
            name=(z/'name').read_text().strip()
            energy=int((z/'energy_uj').read_text().strip())
            yield z.name, name, energy
        except Exception: pass
while True:
    now=time.time_ns(); lines=[]
    for path,name,energy in zones():
        key=(path,name)
        if key in prev:
            last_ns,last_energy=prev[key]
            de=energy-last_energy; dt=(now-last_ns)/1e9
            if de>=0 and dt>0:
                watts=(de/1e6)/dt
                lines.append(f"cpu_power,zone={esc(name)},path={esc(path)} power_w={watts} {now}")
        prev[key]=(now,energy)
    try: post(lines)
    except Exception as e: print(f'rapl sync error: {e}', flush=True)
    time.sleep(POLL)
