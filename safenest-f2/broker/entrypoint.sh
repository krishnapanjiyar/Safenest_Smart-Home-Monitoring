#!/bin/sh
# Creates the dynamic-security file with the F2 admin user on first start.
set -e
F=/mosquitto/data/dynamic-security.json
if [ ! -f "$F" ]; then
  mosquitto_ctrl dynsec init "$F" "${MQTT_ADMIN_USER:-f2admin}" "${MQTT_ADMIN_PASSWORD:-f2admin-pass}"
  chown mosquitto:mosquitto "$F" 2>/dev/null || true
fi
exec mosquitto -c /mosquitto/config/mosquitto.conf
