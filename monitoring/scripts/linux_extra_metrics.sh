#!/bin/sh
HOST_PROC=${HOST_PROC:-/proc}
HOST_SYS=${HOST_SYS:-/sys}

emit_psi() {
  res="$1"; file="$HOST_PROC/pressure/$res"
  [ -r "$file" ] || return 0
  while read -r pressure rest; do
    [ -n "$pressure" ] || continue
    avg10=$(printf '%s\n' "$rest" | awk '{for(i=1;i<=NF;i++){split($i,a,"="); if(a[1]=="avg10") print a[2]}}')
    avg60=$(printf '%s\n' "$rest" | awk '{for(i=1;i<=NF;i++){split($i,a,"="); if(a[1]=="avg60") print a[2]}}')
    avg300=$(printf '%s\n' "$rest" | awk '{for(i=1;i<=NF;i++){split($i,a,"="); if(a[1]=="avg300") print a[2]}}')
    total=$(printf '%s\n' "$rest" | awk '{for(i=1;i<=NF;i++){split($i,a,"="); if(a[1]=="total") print a[2]}}')
    printf 'linux_psi,resource=%s,pressure=%s avg10=%s,avg60=%s,avg300=%s,total=%si\n' "$res" "$pressure" "$avg10" "$avg60" "$avg300" "$total"
  done < "$file"
}

emit_psi cpu
emit_psi memory
emit_psi io

now_ns=$(date +%s%N)
for zone in "$HOST_SYS"/class/powercap/intel-rapl:*; do
  [ -d "$zone" ] || continue
  name=$(cat "$zone/name" 2>/dev/null || basename "$zone")
  energy=$(cat "$zone/energy_uj" 2>/dev/null) || continue
  path=$(basename "$zone")
  safe=$(printf '%s_%s' "$path" "$name" | tr -c 'A-Za-z0-9_' '_')
  state_file="/tmp/rapl_${safe}.state"
  if [ -r "$state_file" ]; then
    read -r prev_ns prev_energy < "$state_file"
    delta_e=$((energy - prev_energy))
    delta_ns=$((now_ns - prev_ns))
    if [ "$delta_e" -ge 0 ] 2>/dev/null && [ "$delta_ns" -gt 0 ] 2>/dev/null; then
      watts=$(awk -v e="$delta_e" -v ns="$delta_ns" 'BEGIN{print (e / 1000000.0) / (ns / 1000000000.0)}')
      printf 'cpu_power,zone=%s power_w=%s\n' "$name" "$watts"
    fi
  fi
  printf '%s %s\n' "$now_ns" "$energy" > "$state_file"
done

# Physical interface counters + rates from host sysfs.
now_ns_net=$(date +%s%N)
for iface_path in "$HOST_SYS"/class/net/*; do
  [ -e "$iface_path" ] || continue
  iface=$(basename "$iface_path")
  real=$(readlink -f "$iface_path" 2>/dev/null || true)
  case "$real" in *'/virtual/'*) continue ;; esac
  [ "$(cat "$iface_path/type" 2>/dev/null)" = "1" ] || continue
  rx=$(cat "$iface_path/statistics/rx_bytes" 2>/dev/null) || continue
  tx=$(cat "$iface_path/statistics/tx_bytes" 2>/dev/null) || continue
  printf 'net_physical,interface=%s rx_bytes=%si,tx_bytes=%si\n' "$iface" "$rx" "$tx"
  safe=$(printf '%s' "$iface" | tr -c 'A-Za-z0-9_' '_')
  state_file="/tmp/net_${safe}.state"
  if [ -r "$state_file" ]; then
    read -r prev_ns prev_rx prev_tx < "$state_file"
    delta_ns=$((now_ns_net - prev_ns))
    delta_rx=$((rx - prev_rx))
    delta_tx=$((tx - prev_tx))
    if [ "$delta_ns" -gt 0 ] 2>/dev/null; then
      rx_bps=$(awk -v b="$delta_rx" -v ns="$delta_ns" 'BEGIN{v=(b*8)/(ns/1000000000.0); if(v<0)v=0; print v}')
      tx_bps=$(awk -v b="$delta_tx" -v ns="$delta_ns" 'BEGIN{v=(b*8)/(ns/1000000000.0); if(v<0)v=0; print v}')
      printf 'net_physical_rate,interface=%s rx_bps=%s,tx_bps=%s\n' "$iface" "$rx_bps" "$tx_bps"
    fi
  fi
  printf '%s %s %s\n' "$now_ns_net" "$rx" "$tx" > "$state_file"
done
