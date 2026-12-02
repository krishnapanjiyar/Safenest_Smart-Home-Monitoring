# SafeNest F2 — Home IoT Device Manager

**Component owner:** Charan Sai Gandham
**Course:** CMPE 281 · Fall 2026 · Group I
**Design:** component design document, section III (Tables 27–36, Figures 40–55)

F2 knows every camera, microphone and sensor in every house. It registers a
device and gives it its own MQTT credentials. It stores the device's settings as
numbered versions and sends it commands. It follows the device's health and
removes it when it is no longer used. F2 also includes the **edge gateway** that
runs in each house and keeps data safe during an Internet outage, plus a
**device simulator**, so the platform can be tested without hardware.

```
 house H-1042                                     cloud
 ┌───────────────────────────────┐               ┌─────────────────────────────────────────────┐
 │ mic D-210 ─┐                  │  MQTT, per-   │ Mosquitto (dynamic security:                │
 │ mic D-211 ─┼─ local broker ── edge gateway ───┼─▶ one user + ACL per device)                 │
 │ mic D-212 ─┘   (1884)   EventGate · Outbox    │      │ $share/f2/...      ▲ /cmd /provision │
 │                         SQLite · CloudLink    │      ▼                    │                  │
 └───────────────────────────────┘               │ F2 device service (FastAPI :8002)           │
                                                 │  V1–V15 REST · StateTracker · CommandService│
                                                 │  ConfigService · CredentialService          │
                                                 │  EventBridge ──POST /events──────▶ F3 alerts│
                                                 │  device.state → Redis evt:house:{id} ─▶ F1  │
                                                 │  device.missed → evt:device:missed ──▶ F3   │
                                                 │  records → SQLite (default) | F4 API        │
                                                 └─────────────────────────────────────────────┘
```

## What is implemented

| ID | Function (Table 27) | Where |
|----|---------------------|-------|
| F2.1 | Register device: serial check, record, broker credentials, first config on `/provision` | `service/app/services/devices.py` `DeviceService.create` |
| F2.2 | Update device (name, room, target firmware) with version check | `DeviceService.update` |
| F2.3 | Delete device: revoke credentials, tell it to stop, keep history | `DeviceService.close` |
| F2.4 | List devices joined with live state | `DeviceService.list` |
| F2.5 | Configuration versions, applied **only on ack**, pending while offline, rollback | `services/configs.py` |
| F2.6 | Commands: 30 s ack timeout, max 3 attempts, 10 min expiry, failed ack counts | `services/commands.py` |
| F2.7 | Wi-Fi setup and connectivity test | `CommandService.wifi_test` |
| F2.8 | Heartbeats, last will, offline sweep (90 s), degraded (< −80 dBm or < 15 % battery) | `services/state.py` |
| F2.9 | Credentials: one broker user per device, ACL on its own prefix, key stored as hash, rotate, revoke | `services/credentials.py`, `app/mqtt.py` |
| F2.10 | Edge data manager: EventGate, ordered SQLite outbox, 24 h limit, replay in batches of 50 | `edge/` |
| F2.11 | Firmware target, update sent when the device is online/reconnects | `DeviceService.update`, `StateTracker._on_reconnect` |
| F2.12 | Device simulator, gateway mode and direct (load-test) mode | `simulator/` |

All four decision tables (33–36) are pure functions in `service/app/rules.py`,
and every row has a unit test. APIs V1–V15 (Table 28) are in
`service/app/api.py`; the MQTT topics follow Table 29. See
[`docs/TRACEABILITY.md`](docs/TRACEABILITY.md) for the full mapping and the
integration notes for F1, F3 and F4.

## Quick start (no Docker)

Needs Python 3.12 and Mosquitto 2 (`brew install mosquitto` or `apt install mosquitto`).

```bash
cd safenest-f2
make setup            # creates .venv and installs everything into it
make test             # 104 tests, no broker needed
make run              # cloud broker, house broker, device service, gateway, 3 simulated mics
open http://localhost:8002            # device console (click "Device team")
```

To forward events to the alert monitor (F3), start F3 on port 8000 first
(`make seed && make run` in its repo), then run `make run-f3` here instead of
`make run`. Stop everything with `make stop`.

## Demo script (≈ 4 minutes)

| # | Do | What you see |
|---|----|--------------|
| 1 | Open the console, sign in as **Device team** | 3 microphones and the gateway online, signal and battery, config v1 |
| 2 | **+ Add device** → camera, Living room → Wi-Fi → Register | Credentials shown **once**; "waiting for first heartbeat" |
| 3 | Try a camera in **Bathroom** | Refused: restrooms have microphones only |
| 4 | D-210 → Configuration → sensitivity 2 → Save | `sent` → **applied** only when the device acks (Rule 1) |
| 5 | History → Roll back to v1 | New v3 that copies v1; history is never rewritten |
| 6 | Commands → Reboot, Test Wi-Fi | Command log `sent → acked`; signal and latency |
| 7 | `python -m simulator.ctl event D-210 glass` | `event.forwarded` → F3 **emergency** alert id in the live feed |
| 8 | `python -m simulator.ctl event D-211 tv` | Nothing: 50 dB is under the gate, quiet audio never leaves the house |
| 9 | `python -m simulator.ctl signal D-212 -88` | D-212 **degraded** (yellow, with text) |
| 10 | `python -m simulator.ctl offline D-212` | Last will → **offline** → `device.missed` → F3 device alert; Reboot now refused with `DEVICE_OFFLINE` |
| 11 | `python -m simulator.ctl link down`, two events, `link up` | Gateway card shows buffered items; on link up the outbox replays in order and F3 gets both events |
| 12 | Start stream, then Delete | Refused with `STREAM_RUNNING`; stop stream, delete with reason → key revoked at once |

(Run the `simulator.ctl` commands with `.venv/bin/python -m ...` from `safenest-f2/`.)

## Verified end to end (Dec 2, 2026)

Run on a laptop with two real Mosquitto 2.1 brokers and the F3 alert monitor
from `kunal768/safenest-alert-monitor` (mock AI adapter):

- glass break on D-210 → edge gate → cloud broker → F2 bridge → F3 alert
  `glass_break / emergency / notified`; a 50 dB TV sound was dropped at the gate
- config change applied by the device (`applied v2`), reboot/stream/Wi-Fi commands acked on the first attempt
- weak signal → `degraded`; killed device → last will → `offline` in < 1 s → F3 `device_offline` alert
- Internet outage: 3 events buffered in the outbox → link up → replayed in order, outbox empty, F3 alerts created;
  events buffered before a gateway restart survived it (SQLite) and were sent after
- the broker ACL dropped a device's publish to another house's topic; a revoked or rotated key was disconnected and refused
- 300 devices connected directly with their own credentials: all online; the service used ~73 MB and ~19 % CPU while
  the bridge handled ~200 events/s

## Tests

```bash
make test
```

The suite covers the decision tables, ConfigRules, registration, tenant
isolation, idempotency, config versioning and rollback, retries and expiry, the
Wi-Fi test, state tracking and the sweep, Redis key/channel formats (fakeredis),
the F3 bridge (mock F3), the F4 gateway (mock F4, circuit breaker), and the edge
outbox, gate and replay.

## Docker

`docker compose up -d --build` starts the cloud broker, Redis, the device
service, a house broker, the edge gateway and the simulator, and registers the
demo devices on first start. Every image has a health check (team rule). The
compose file was written for the EC2 deployment, but **it has not been run yet**
because Docker was not available on the build machine. The same processes are
tested by `make run`.

## Configuration

See `.env.example`. Key switches: `DATA_BACKEND=local|f4`, `F3_URL`,
`REDIS_URL`, `MQTT_TLS` / `MQTT_CA_FILE` (`scripts/gen_certs.sh` makes demo certificates
for the 8883 listener), and `HEARTBEAT_SEC` / `OFFLINE_AFTER_SEC`. The design values are
30 s and 90 s; `make run` uses 10 s and 30 s so the demo moves faster.

## Ports

| Service | Port |
|---------|------|
| Device service + console | 8002 |
| Cloud MQTT broker | 1883 (8883 with TLS) |
| House broker (local only) | 1884 |
