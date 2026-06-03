#!/usr/bin/env python3
import os, time
from pathlib import Path
HOST_PROC = Path(os.environ.get('HOST_PROC', '/proc'))
HOST_SYS = Path(os.environ.get('HOST_SYS', '/sys'))

def esc(s): return str(s).replace(' ', '\\ ').replace(',', '\\,').replace('=', '\\=')
def line(meas, tags, fields, ts=None):
    tag = ''.join(f',{esc(k)}={esc(v)}' for k,v in tags.items())
    vals=[]
    for k,v in fields.items():
        if v is None: continue
        if isinstance(v, int): vals.append(f'{esc(k)}={v}i')
        else: vals.append(f'{esc(k)}={float(v)}')
    if vals:
        print(f'{meas}{tag} {",".join(vals)}' + (f' {ts}' if ts else ''))

def read(path):
    try: return Path(path).read_text().strip()
    except Exception: return None

# Linux PSI
for resource in ('cpu','memory','io'):
    p = HOST_PROC / 'pressure' / resource
    if not p.exists(): continue
    for raw in p.read_text().splitlines():
        parts=raw.split(); cat=parts[0]; fields={}
        for item in parts[1:]:
            k,v=item.split('=',1)
            fields[k] = int(v) if k == 'total' else float(v)
        line('linux_psi', {'resource': resource, 'pressure': cat}, fields)

# CPU temperature fallback/max from sysfs
vals=[]
for base in (HOST_SYS / 'class' / 'thermal', HOST_SYS / 'class' / 'hwmon'):
    if base.exists():
        for pat in ('thermal_zone*/temp','**/temp*_input'):
            for p in base.glob(pat):
                raw=read(p)
                if not raw: continue
                try:
                    v=float(raw); v = v/1000 if v > 1000 else v
                    if -40 <= v <= 130: vals.append(v)
                except ValueError: pass
if vals:
    line('cpu_thermal', {'sensor':'max'}, {'temp_c': max(vals)})

# Intel RAPL if /sys/class/powercap exists. Usually absent on this host unless enabled.
for zone in (HOST_SYS / 'class' / 'powercap').glob('intel-rapl:*'):
    name = read(zone / 'name') or zone.name
    energy = read(zone / 'energy_uj')
    max_energy = read(zone / 'max_energy_range_uj')
    try:
        fields={'energy_uj': int(energy)}
        if max_energy: fields['max_energy_range_uj'] = int(max_energy)
        line('rapl_energy', {'zone': name, 'path': zone.name}, fields)
    except Exception:
        pass
