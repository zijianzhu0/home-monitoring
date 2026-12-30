# Monitoring access migration

## Before deploying

- Keep the running stack online. Record its project name, image IDs, Grafana volume, InfluxDB bind path, BLE database paths, port and proxy settings. Save the actual Compose file, provisioning, Telegraf config, local edits and .env in a private backup outside Git. Back up InfluxDB and Grafana consistently and verify recovery in isolation. Do not proceed without working admin logins and a tested restore.
- The active mqtt checkout differs from main. Preserve its SwitchBot database filename, mounts and local changes. Apply these changes to that checkout after review. Never replace it wholesale with main or start a second Compose project against the same data.
- Grafana defaults to loopback port 3000 for Caddy and Tunnel. Set GRAFANA_HOST_PORT=9785 to preserve older main installations. Inventory direct LAN writers before restricting InfluxDB to loopback. Check any existing Caddy and Tailscale routes separately.
- Check for copies of the admin secret in legacy switchbox-temp/.env and other clients. Migrate those before rotating it.

## Credentials

For a fresh install only, replace template passwords and the bootstrap token with strong random secrets, then start only the database using temporary non-secret interpolation values:

```sh
INFLUXDB_GRAFANA_TOKEN=pending1 INFLUXDB_BLE_TOKEN=pending2 \
INFLUXDB_TELEGRAF_TOKEN=pending3 INFLUXDB_RAPL_TOKEN=pending4 \
docker compose up -d --no-deps influxdb
```

For both existing and new databases use the InfluxDB UI via loopback to create four custom tokens for the configured bucket. Give Grafana read only and give Telegraf, BLE and RAPL separate write-only grants. Store in the four new .env fields (mode 600). Keep the old token valid through the rollback window.

## Staged rollout

Run `python3 bin/check-monitoring.py`. This checks configuration only. Verify grants in InfluxDB. Avoid printing resolved Compose settings. Recreate one service at a time with `docker compose up -d --no-deps SERVICE` using the original project name and data paths. Start with grafana, then telegraf, rapl-power-sync and unified-ble-logger. Check admin sign-in, dashboard data and fresh measurements for each producer over two polling intervals. Anonymous /api/search must return 401 or 403. Confirm Tunnel access. Only recreate influxdb in a maintenance window if its binding needs changing, then repeat all checks. Confirm local-only ports with `docker compose ps`. Rotate the old shared token only after an independent administrator credential is verified.

## Rollback

Stop at the first failure. Restore the backed-up files including .env, keeping the same project, image IDs and volumes. Recreate only changed services using the previous Compose file and `up -d --no-deps`. Check dashboard queries and fresh samples again. Never run down -v. If the old credential has already been revoked, issue replacements before reverting. Restrict access at the firewall before restoring legacy anonymous or wildcard listeners.

## Adapting the deployed mqtt checkout

From this PR's clean checkout run `bash bin/stage-mqtt.sh ~/repositories/home-monitoring`. The script reads only the three deployment configs and generates a private review directory in /tmp. It checks the rendered Compose model with dummy credentials and does not deploy. Review the three file diffs locally. An unexpected difference outside the preserved BLE section stops staging. Review the complete BLE section separately.

For the audited deployment verify that both 3000 and 8086 become IPv4 loopback-only, that the BLE writer still uses 127.0.0.1:8086, and that /switchbot-data/switchbot.sqlite, the ./data/switchbot fallback and SWITCHBOT_LOG_PAYLOADS remain intact. After approval, apply only the three reviewed file changes to the original project alongside the new .env fields. Run the PR's check-monitoring.py from the original project directory before the staged rollout above. Do not use the legacy main redeploy helper for mqtt.
