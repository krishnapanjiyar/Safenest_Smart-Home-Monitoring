#!/usr/bin/env bash
# Runs the whole F2 component on one machine without Docker:
#   cloud Mosquitto (1883, dynamic security) + house Mosquitto (1884)
#   F2 device service (8002) + edge gateway + 3 simulated microphones
# Needs: mosquitto 2 (brew install mosquitto / apt install mosquitto) and `make setup`.
# Set F3_URL=http://localhost:8000 to forward events to a running alert monitor.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$(pwd)
PY="$ROOT/.venv/bin/python"
D="$ROOT/data"; L="$D/logs"; mkdir -p "$D/broker" "$L"
: > "$D/pids"

MOSQ=$(command -v mosquitto || ls /opt/homebrew/opt/mosquitto/sbin/mosquitto /usr/local/opt/mosquitto/sbin/mosquitto /usr/sbin/mosquitto 2>/dev/null | head -1 || true)
CTRL=$(command -v mosquitto_ctrl || ls /opt/homebrew/opt/mosquitto/bin/mosquitto_ctrl /usr/local/opt/mosquitto/bin/mosquitto_ctrl /usr/bin/mosquitto_ctrl 2>/dev/null | head -1 || true)
PLUGIN=$(ls /opt/homebrew/opt/mosquitto/lib/mosquitto_dynamic_security.so /usr/local/opt/mosquitto/lib/mosquitto_dynamic_security.so /usr/lib/x86_64-linux-gnu/mosquitto_dynamic_security.so /usr/lib/mosquitto_dynamic_security.so 2>/dev/null | head -1 || true)
[ -n "$MOSQ" ] && [ -n "$PLUGIN" ] || { echo "mosquitto 2 with the dynamic security plugin is required"; exit 1; }

export JWT_SECRET=${JWT_SECRET:-demo-secret-change-me}
export MQTT_ADMIN_USER=${MQTT_ADMIN_USER:-f2admin} MQTT_ADMIN_PASSWORD=${MQTT_ADMIN_PASSWORD:-f2admin-pass}
HB=${HEARTBEAT_SEC:-10}   # faster than the design's 30 s so the demo moves

if [ ! -f "$D/broker/dynamic-security.json" ]; then
  "$CTRL" dynsec init "$D/broker/dynamic-security.json" "$MQTT_ADMIN_USER" "$MQTT_ADMIN_PASSWORD" >/dev/null
fi
cat > "$D/broker/cloud.conf" <<EOF
per_listener_settings false
allow_anonymous false
listener 1883
plugin $PLUGIN
plugin_opt_config_file $D/broker/dynamic-security.json
persistence false
log_type error
log_type warning
EOF
cat > "$D/broker/edge.conf" <<EOF
listener 1884 127.0.0.1
allow_anonymous true
persistence false
EOF

start() { local name=$1; shift; "$@" > "$L/$name.log" 2>&1 & echo "$! $name" >> "$D/pids"; echo "started $name (pid $!, log data/logs/$name.log)"; }

start cloud-broker "$MOSQ" -c "$D/broker/cloud.conf"
start edge-broker "$MOSQ" -c "$D/broker/edge.conf"
sleep 1

export F2_DB_PATH="$D/f2.db" DEMO_TOKENS=${DEMO_TOKENS:-true} HEARTBEAT_SEC=$HB
export OFFLINE_AFTER_SEC=${OFFLINE_AFTER_SEC:-$((HB * 3))} SWEEP_SEC=${SWEEP_SEC:-5}
export F3_URL=${F3_URL:-} F3_TOKEN=${F3_TOKEN:-staff-token}
# demo: let F3 fast-forward its 10-minute offline clock so the device alert shows at once
export F3_MISSED_FAST_FORWARD=${F3_MISSED_FAST_FORWARD:-true} MISSED_REPEAT_SEC=${MISSED_REPEAT_SEC:-60}
(cd service && start device-service "$PY" -m uvicorn app.main:app --host 0.0.0.0 --port 8002)

for i in $(seq 1 30); do curl -fs localhost:8002/health >/dev/null 2>&1 && break; sleep 0.5; done
curl -fs localhost:8002/health || { echo "device service did not become healthy, see data/logs/device-service.log"; exit 1; }
echo
"$PY" scripts/demo_setup.py --api http://localhost:8002 --out "$D"

start edge-gateway "$PY" -m edge.gateway --creds "$D/gateway.json" --cloud-port 1883 --local-port 1884 --db "$D/edge.db" --heartbeat "$HB"
start simulator "$PY" -m simulator.devices --mode gateway --port 1884 --devices D-210,D-211,D-212 --heartbeat "$HB"

cat <<EOF

F2 is running.
  Device console   http://localhost:8002   (click "Device team" or "Staff")
  API docs         http://localhost:8002/docs
  Demo controls    .venv/bin/python -m simulator.ctl event D-210 glass
                   .venv/bin/python -m simulator.ctl offline D-212
                   .venv/bin/python -m simulator.ctl link down | up
  Stop             scripts/stop_local.sh
EOF
