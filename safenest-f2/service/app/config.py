"""Settings for the F2 device service, read from environment variables.

Every timing value comes from the component design (Tables 27-36). They are
configurable so tests and the live demo can run them faster.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _bool(name: str, default: bool) -> bool:
    return _env(name, "true" if default else "false").lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    # Auth: the same HS256 secret and claims as F4 (sub, role, houses).
    jwt_secret: str = field(default_factory=lambda: _env("JWT_SECRET", "demo-secret-change-me"))

    # Data backend: "local" = SQLite owned by this service (default, works today);
    # "f4" = the F4 data access API (P4, P5, P6, P11, P16, P20 of Table 48).
    data_backend: str = field(default_factory=lambda: _env("DATA_BACKEND", "local"))
    db_path: str = field(default_factory=lambda: _env("F2_DB_PATH", "./data/f2.db"))
    f4_url: str = field(default_factory=lambda: _env("F4_URL", "http://localhost:8005/api/v1"))
    f4_token: str = field(default_factory=lambda: _env("F4_TOKEN", ""))

    # Neighbours.
    f3_url: str = field(default_factory=lambda: _env("F3_URL", ""))  # e.g. http://localhost:8000
    f3_token: str = field(default_factory=lambda: _env("F3_TOKEN", "staff-token"))
    redis_url: str = field(default_factory=lambda: _env("REDIS_URL", ""))

    # MQTT broker (cloud side). The service connects as the dynsec admin user.
    enable_mqtt: bool = field(default_factory=lambda: _bool("ENABLE_MQTT", True))
    mqtt_host: str = field(default_factory=lambda: _env("MQTT_HOST", "localhost"))
    mqtt_port: int = field(default_factory=lambda: int(_env("MQTT_PORT", "1883")))
    mqtt_tls: bool = field(default_factory=lambda: _bool("MQTT_TLS", False))
    mqtt_ca_file: str = field(default_factory=lambda: _env("MQTT_CA_FILE", ""))
    mqtt_admin_user: str = field(default_factory=lambda: _env("MQTT_ADMIN_USER", "f2admin"))
    mqtt_admin_password: str = field(default_factory=lambda: _env("MQTT_ADMIN_PASSWORD", "f2admin-pass"))
    # What devices are told to connect to (returned by V1).
    mqtt_public_host: str = field(default_factory=lambda: _env("MQTT_PUBLIC_HOST", "localhost"))
    mqtt_public_port: int = field(default_factory=lambda: int(_env("MQTT_PUBLIC_PORT", "1883")))
    broker_admin: str = field(default_factory=lambda: _env("BROKER_ADMIN", "dynsec"))  # dynsec | memory
    event_bridge: bool = field(default_factory=lambda: _bool("EVENT_BRIDGE", True))

    # Timings (design values in comments).
    heartbeat_sec: int = field(default_factory=lambda: int(_env("HEARTBEAT_SEC", "30")))          # 30 s
    offline_after_sec: int = field(default_factory=lambda: int(_env("OFFLINE_AFTER_SEC", "90")))  # 3 missed
    sweep_sec: float = field(default_factory=lambda: float(_env("SWEEP_SEC", "15")))              # 15 s
    ack_timeout_sec: float = field(default_factory=lambda: float(_env("ACK_TIMEOUT_SEC", "30")))  # 30 s
    max_attempts: int = field(default_factory=lambda: int(_env("MAX_ATTEMPTS", "3")))            # 3 tries
    command_expiry_sec: int = field(default_factory=lambda: int(_env("COMMAND_EXPIRY_SEC", "600")))  # 10 min
    wifi_test_timeout_sec: float = field(default_factory=lambda: float(_env("WIFI_TEST_TIMEOUT_SEC", "10")))
    telemetry_save_every: int = field(default_factory=lambda: int(_env("TELEMETRY_SAVE_EVERY", "10")))
    state_ttl_sec: int = field(default_factory=lambda: int(_env("STATE_TTL_SEC", "300")))        # 5 min

    # Thresholds of Table 35.
    degraded_signal_dbm: int = -80
    degraded_battery_pct: int = 15

    # GET /api/v1/demo/tokens hands out demo JWTs for the console. Never enable in production.
    demo_tokens: bool = field(default_factory=lambda: _bool("DEMO_TOKENS", False))
    # While a device stays offline, device.missed is sent again this often, so the
    # alert monitor can see it pass its 10-minute threshold (it has no timer of its own).
    missed_repeat_sec: int = field(default_factory=lambda: int(_env("MISSED_REPEAT_SEC", "300")))
    # Demo only: leave offlineSince out of the F3 call so F3 fast-forwards its offline clock.
    f3_missed_fast_forward: bool = field(default_factory=lambda: _bool("F3_MISSED_FAST_FORWARD", False))
    seed_demo: bool = field(default_factory=lambda: _bool("SEED_DEMO", True))
    serve_ui: bool = field(default_factory=lambda: _bool("SERVE_UI", True))
