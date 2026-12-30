"""Check resolved Compose settings without printing credentials or starting services."""
import json
import subprocess
import sys


def check(services):
    admin = services["influxdb"]["environment"]["DOCKER_INFLUXDB_INIT_ADMIN_TOKEN"]
    seen = {admin}
    for service in ("telegraf", "rapl-power-sync", "unified-ble-logger", "grafana"):
        env = services[service]["environment"]
        token = env.get("INFLUXDB_TOKEN")
        if not token or token in seen or "INFLUXDB_ADMIN_TOKEN" in env:
            sys.exit(f"{service}: separate scoped token required")
        seen.add(token)
    for name in ("grafana", "influxdb"):
        ports = services[name]["ports"]
        if not ports or any(p.get("host_ip") != "127.0.0.1" for p in ports):
            sys.exit(f"{name}: loopback binding required")
    env = services["grafana"]["environment"]
    for key in ("GF_AUTH_ANONYMOUS_ENABLED", "GF_USERS_ALLOW_SIGN_UP"):
        if env.get(key) != "false":
            sys.exit(f"grafana: disable {key}")


if __name__ == "__main__":
    result = subprocess.run(["docker", "compose", "config", "--format", "json"],
                            capture_output=True)
    if result.returncode:
        sys.exit("Invalid Compose config. Check required .env settings.")
    check(json.loads(result.stdout)["services"])
    print("Compose boundaries OK. Verify token scopes separately.")
