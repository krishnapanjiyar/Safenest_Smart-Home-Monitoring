"""Wires the services of the cloud device service together (Fig. 40)."""
from __future__ import annotations

import asyncio
import json
import logging

import httpx

from .cache import StateCache
from .config import Settings
from .events import EventBus
from .mqtt import DYNSEC, BrokerAdmin, DynsecBrokerAdmin, MemoryBrokerAdmin, MqttHandler, Publisher, parse_topic
from .services.bridge import EventBridge
from .services.commands import CommandService
from .services.configs import ConfigService
from .services.credentials import CredentialService
from .services.devices import DeviceService
from .services.state import StateTracker
from .store import SqliteStore

log = logging.getLogger("f2.runtime")

# Demo data shared with F3 (alert monitor seed) and F4 (seed.py): house
# H-1042, rooms and the three microphones F3 already knows.
DEMO_HOUSES = [("H-1042", "Lopez home"), ("H-2001", "Chen home")]
DEMO_ROOMS = [
    ("R-KIT", "H-1042", "Kitchen", "kitchen", True),
    ("R-BED", "H-1042", "Bedroom", "bedroom", False),
    ("R-BATH", "H-1042", "Bathroom", "bathroom", False),
    ("R-LIV1", "H-1042", "Living room", "living", True),
    ("R-LIV", "H-2001", "Living Room", "living", True),
]


class NullPublisher:
    """Used when ENABLE_MQTT=false: records what would be sent."""

    def __init__(self):
        self.connected = True
        self.sent: list[tuple[str, object, int, bool]] = []

    async def publish(self, topic, payload, qos=1, retain=False):
        self.sent.append((topic, payload, qos, retain))


class Runtime:
    def __init__(self, settings: Settings | None = None, *, store=None, publisher: Publisher | None = None,
                 admin: BrokerAdmin | None = None, redis_client=None, http: httpx.AsyncClient | None = None):
        self.settings = s = settings or Settings()
        if store is None:
            if s.data_backend == "f4":
                from .f4_gateway import F4Store
                store = F4Store(s.f4_url, s.f4_token)
            else:
                store = SqliteStore(s.db_path)
        self.store = store
        if redis_client is None and s.redis_url:
            import redis.asyncio as aioredis
            redis_client = aioredis.from_url(s.redis_url, decode_responses=True)
        self.redis = redis_client
        self.http = http or httpx.AsyncClient()
        self.cache = StateCache(redis_client, s.state_ttl_sec)
        self.bus = EventBus(redis_client, s.f3_url, s.f3_token, self.http, s.f3_missed_fast_forward)

        self.mqtt: MqttHandler | None = None
        if publisher is None and s.enable_mqtt:
            self.mqtt = MqttHandler(s.mqtt_host, s.mqtt_port, s.mqtt_admin_user, s.mqtt_admin_password,
                                    self.on_message, tls=s.mqtt_tls, ca_file=s.mqtt_ca_file,
                                    subscribe_events=s.event_bridge)
            publisher = self.mqtt
        self.publisher = publisher or NullPublisher()
        if admin is None:
            if self.mqtt is not None and s.broker_admin == "dynsec":
                admin = DynsecBrokerAdmin(self.mqtt)
                self.mqtt.on_connect = admin.bootstrap
            else:
                admin = MemoryBrokerAdmin()
        self.admin = admin

        self.state = StateTracker(self)
        self.commands = CommandService(self)
        self.configs = ConfigService(self)
        self.credentials = CredentialService(admin, store)
        self.devices = DeviceService(self)
        self.bridge = EventBridge(self, self.http)
        self._tasks: list[asyncio.Task] = []

    # ------------------------------------------------------------ MQTT routing
    async def on_message(self, topic: str, payload: bytes) -> None:
        if topic.startswith(DYNSEC) and isinstance(self.admin, DynsecBrokerAdmin):
            await self.admin.on_response(payload)
            return
        parsed = parse_topic(topic)
        if not parsed:
            return
        house_id, device_id, suffix = parsed
        if suffix == "status":
            await self.state.on_status(house_id, device_id, payload.decode(errors="replace"))
            return
        if suffix not in ("telemetry", "ack", "event"):
            return
        try:
            msg = json.loads(payload or b"{}")
            if not isinstance(msg, dict):
                raise ValueError("not an object")
        except ValueError:
            log.info("bad JSON on %s", topic)
            return
        if suffix == "telemetry":
            await self.state.on_telemetry(house_id, device_id, msg)
        elif suffix == "ack":
            await self.commands.on_ack(house_id, device_id, msg)
        elif suffix == "event" and self.settings.event_bridge:
            await self.bridge.on_event(house_id, device_id, msg)

    # ------------------------------------------------------------ lifecycle
    async def seed_demo(self) -> None:
        if not isinstance(self.store, SqliteStore):
            return
        for hid, name in DEMO_HOUSES:
            await self.store.upsert_house(hid, name)
        for rid, hid, name, rtype, cam in DEMO_ROOMS:
            await self.store.upsert_room(rid, hid, name, rtype, cam)

    async def start(self) -> None:
        if self.settings.seed_demo:
            await self.seed_demo()
        if self.mqtt is not None:
            self._tasks.append(asyncio.create_task(self.mqtt.run()))
        self._tasks.append(asyncio.create_task(self.state.run_sweeper()))
        await self.commands.recover()

    async def stop(self) -> None:
        if self.mqtt is not None:
            self.mqtt.stop()
        await self.commands.shutdown()
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.bus.drain()
        await self.http.aclose()

    async def health(self) -> dict:
        deps: dict[str, str] = {}
        if self.mqtt is not None:
            ok = self.mqtt.connected and (not isinstance(self.admin, DynsecBrokerAdmin) or self.admin.ready)
            deps["broker"] = "up" if ok else "down"
        else:
            deps["broker"] = "disabled"
        try:
            deps["redis"] = "up" if await self.cache.ping() else "down"
            if self.redis is None:
                deps["redis"] = "in-memory"
        except Exception:
            deps["redis"] = "down"
        try:
            ok = await self.store.ping()
            deps["f4" if self.settings.data_backend == "f4" else "store"] = "up" if ok else "down"
        except Exception:
            deps["f4" if self.settings.data_backend == "f4" else "store"] = "down"
        healthy = all(v in ("up", "disabled", "in-memory") for v in deps.values())
        return {"status": "ok" if healthy else "degraded", "component": "F2", "deps": deps,
                "bridge": self.bridge.stats, "events": self.bus.stats}
