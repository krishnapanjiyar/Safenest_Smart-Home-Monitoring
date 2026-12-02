# F2 traceability and integration notes

## APIs (Table 28)

| ID | Endpoint | Code | Tests |
|----|----------|------|-------|
| V1 | `POST /api/v1/houses/{id}/devices` (Idempotency-Key) | `api.register` → `DeviceService.create` | `test_devices.py` |
| V2 | `GET /api/v1/houses/{id}/devices?status&roomId&type&page&size` | `DeviceService.list` | `test_list_joins_live_state` |
| V3 | `GET /api/v1/devices/{id}` | `DeviceService.view` | `test_device_view_has_versions` |
| V4 | `PUT /api/v1/devices/{id}` (version) | `DeviceService.update` | `test_update_with_version_check`, `test_target_firmware_sends_update_when_online` |
| V5 | `DELETE /api/v1/devices/{id}?reason=` | `DeviceService.close` | `test_delete_*` |
| V6 | `GET /api/v1/devices/{id}/config?history=` | `api.get_config` | `test_history_and_rollback_makes_new_version` |
| V7 | `PUT /api/v1/devices/{id}/config` → 202 | `ConfigService.propose` | `test_config.py` |
| V8 | `POST /api/v1/devices/{id}/config/rollback` | `ConfigService.rollback` | same |
| V9 | `POST /api/v1/devices/{id}/commands` | `CommandService.dispatch` | `test_commands.py` |
| V10 | `GET /api/v1/commands/{commandId}` | `api.get_command` | `test_command_acked` |
| V11 | `POST /api/v1/devices/{id}/wifi-test` | `CommandService.wifi_test` | `test_wifi_test_*` |
| V12 | `GET /api/v1/devices/{id}/state?from&to&step` | `api.state_history` | `test_state_history_v12` |
| V13 | `POST /api/v1/devices/{id}/credentials/rotate` | `DeviceService.rotate` | `test_rotate_credentials` |
| V14 | `GET /api/v1/houses/{id}/gateway` | `api.gateway` | `test_gateway_state_v14` |
| V15 | `GET /health` | `Runtime.health` | `test_health_v15` |

Extra read-only endpoints for the console: `/houses`, `/houses/{id}/rooms`,
`/devices/{id}/commands`, `/device-events`, `/audit-logs`, and `/demo/tokens`
(only when `DEMO_TOKENS=true`).

Errors use the shared body `{"error": {"code", "message", "requestId", "details"}}`
(Table 14), plus `DEVICE_OFFLINE` (409) and, from this build, `COMMAND_RUNNING`,
`STREAM_RUNNING` (409) and `TIMEOUT` (408).

## MQTT (Table 29)

| Topic | From | Payload |
|-------|------|---------|
| `sn/{h}/{d}/telemetry` | device, QoS 0 | `ts, signalDbm, cpu, battery, firmware, configVersion, streaming`; the gateway adds `outboxSize, lastSync, linkState` |
| `sn/{h}/{d}/status` | broker last will | `offline` |
| `sn/{h}/{d}/event` | device/gateway, QoS 1 | `eventId, houseId, deviceId, ts, type, label, description, level_db, durationSec, clip` |
| `sn/{h}/{d}/cmd` | cloud, QoS 1 | `schema, commandId, cmd, args, config{version,params}, expiresAt` |
| `sn/{h}/{d}/ack` | device, QoS 1 | `commandId, ok, error, appliedVersion, …result` |
| `sn/{h}/{d}/provision` | cloud, retained | `config{version:1, params}, wifi, heartbeatSec`; cleared after the device acks `commandId: "provision"` |

The service subscribes through shared subscriptions (`$share/f2/...`,
`$share/f2-ingest/.../event`), so several instances can run behind the load
balancer. Command timers read the stored record before retrying, so an ack that
another instance handled stops the retry here too.

Broker security (Mosquitto dynamic security): each device gets its own user and
a role that allows only `sn/{houseId}/{deviceId}/#`. A gateway gets
`sn/{houseId}/#`, because it relays for its house. Deleting or rotating a key
disconnects the live session. Two broker behaviors were found in testing and
are handled in `DynsecBrokerAdmin.bootstrap`:
1. Adding a role to a connected client makes the broker disconnect that client.
2. The `#` pattern does not match `$share/...`, so shared subscriptions need
   their own rule.

## Design rules checked by tests

- Configuration counts as applied only when the device acknowledges it (Rule 1, 3.9).
- A command is sent at most 3 times, is refused while the device is offline, and expires after 10 minutes.
  Devices answer a repeated `commandId` without running the command again.
- 3 missed heartbeats (90 s) mean offline. Signal under −80 dBm or battery under 15 % means degraded.
- A device never exists in the broker without a record. Registration rolls the record back if the broker refuses.
- The key is shown once and stored only as a SHA-256 hash.
- No camera in a bathroom. A bedroom camera stays off until the room's camera lock is opened.
- The edge keeps at most 24 h of unsent data and drops the oldest first. Replay goes in batches of 50 and stops at the first failure.

## Integration notes for the team

**F4 (Krishna): missing endpoints.** F2 stores its data through
`F4Store` (`service/app/f4_gateway.py`) when `DATA_BACKEND=f4`. It calls P4, P5,
P6, P11, P16 and P20 as specified in Table 48. Only P16 exists in F4 today, so
F2 defaults to its own SQLite file with the same fields (Table 32). Once these
are built, switch with `DATA_BACKEND=f4`:
- `GET/POST /devices`, `GET/PUT/DELETE /devices/{id}`
- `GET/POST /device-configs`, `PATCH /device-configs/{id}`
- `POST /telemetry`, `GET /devices/{id}/telemetry`
- `GET/POST /command-log`, `PATCH /command-log/{id}`
- `GET /houses/{id}/rooms`

The F4 `devices` table also lacks `name`, `wifi_ssid`, `target_firmware`,
`applied_version`, `version`, `cred_key_hash`, `closed_at` and `close_reason`,
and there is no `device_configs` table yet. Tokens are compatible: same HS256
secret and claims (`sub`, `role`, `houses`).

**F3 (Kunal): event bridge.**
- F3 takes events at `POST /events` rather than over MQTT. F2's `EventBridge`
  holds the shared subscription on `sn/+/+/event` and forwards each event in
  F3's `EventIn` format.
- F3 accepts only devices in its own seed: D-210, D-211, D-212 in H-1042. A
  device registered in F2 under a new ID gets `404 Unknown device` from F3,
  which shows as `event.refused` in the console. Table 57 says F3 should read
  devices from F2 (V3), so F3 needs to look up or sync F2's device list. Until
  then, the demo imports those three IDs with a staff-only fixed `deviceId`.
- `device.missed` is published on Redis `evt:device:missed` and also posted to
  `POST /devices/{id}/missed`.
- F3 alerts only when the device has been offline for more than 10 minutes at
  the time of the call, and it has no timer of its own. So F2 re-sends
  `device.missed` every `MISSED_REPEAT_SEC` (300 s) while the device stays
  offline.
- For demos, `F3_MISSED_FAST_FORWARD=true` leaves out `offlineSince`, which
  makes F3 use its fast-forward mode.

**F1 (Nikhil).** `device.state` events go on Redis `evt:house:{houseId}` with
`deviceId, houseId, state, signalDbm, lastSeen`, plus `appliedVersion`,
`wantedVersion` and `applyState` on configuration changes (Table 10). The device
pages exist as a working console at `ui/index.html` (Figures 54 and 55), which
F1 can embed or copy.

## Deviations from the design

| Design | Build | Why |
|--------|-------|-----|
| EMQX broker | Mosquitto 2 with dynamic security | Same per-device users and ACLs; lighter; already named in the design for the edge |
| Data through F4 | Local SQLite by default, F4 client ready | F4 endpoints not built yet (see above) |
| Ingest workers of F3 on MQTT | F2 EventBridge → F3 HTTP | Matches the F3 build |
| Raw audio clips to S3 | Event carries a sound description and level; clip ref is a local path | F3 classifies text descriptions (its DECISIONS.md) |
| Escalation timers in Redis | Command timers in-process, re-armed from the store at start-up | Enough for one instance; the store check makes several instances safe |
| TLS on 8883 | Supported (`MQTT_TLS`, `gen_certs.sh`), plain 1883 in the local demo | No certificates on a laptop demo |
