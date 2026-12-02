"""Device simulator (F2.12, Fig. 41): DeviceSim and SimRunner.

Two modes:
  gateway (default) - devices talk to the local broker of the house; the edge
                      gateway gates audio and forwards to the cloud.
  direct            - every device connects to the cloud broker with its own
                      credentials (from V1), gates audio itself and publishes
                      /event. Used for load tests with many houses.

Each DeviceSim sends a heartbeat every HEARTBEAT seconds, a quiet background
chunk now and then (the gate drops it), answers commands on /cmd with /ack,
applies /provision and applyConfig, refuses expired commands, and answers a
repeated commandId without running it twice.

Demo control (gateway mode): publish to the local broker topic
simctl/{deviceId}, e.g. {"action": "event", "scenario": "glass"}. See ctl.py.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import uuid
from datetime import datetime, timezone

import aiomqtt

log = logging.getLogger("sim")

SCENARIOS = {
    "glass": ("glass_break", 92, "Sharp crash of shattering glass followed by two seconds of silence"),
    "fall": ("fall", 88, "Heavy thud then a groan as if someone fell in the bathroom"),
    "scream": ("scream", 90, "Someone screaming loudly in the bathroom"),
    "cough": ("cough", 62, "A dry cough repeated three times"),
    "door": ("door", 65, "Front door latch clicking open"),
    "help": ("help", 80, "An older woman calling for help from the bedroom"),
    "tv": ("tv", 50, "Television dialogue at normal volume"),
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class DeviceSim:
    def __init__(self, house: str, device_id: str, host: str, port: int, *, username: str | None = None,
                 password: str | None = None, mode: str = "gateway", heartbeat: float = 30, gate_db: float = 55,
                 noise_every: float = 20, firmware: str = "1.0.0", tls: bool = False):
        self.house, self.id = house, device_id
        self.host, self.port = host, port
        self.username, self.password = username, password
        self.mode = mode
        self.heartbeat = heartbeat
        self.gate_db = gate_db
        self.noise_every = noise_every
        self.firmware = firmware
        self.tls = tls
        self.signal, self.battery = -50 - random.randint(0, 10), 95.0
        self.config_version = 0
        self.config: dict = {}
        self.streaming = False
        self.running = True
        self.paused = False
        self._seen: dict[str, dict] = {}
        self.client: aiomqtt.Client | None = None
        self.prefix = f"sn/{house}/{device_id}"
        self.stats = {"beats": 0, "events": 0, "acks": 0}

    async def _pub(self, suffix: str, payload, qos: int = 1) -> None:
        if self.client is None:
            return
        data = payload if isinstance(payload, (str, bytes)) else json.dumps(payload)
        await self.client.publish(f"{self.prefix}/{suffix}", data, qos=qos)

    async def heartbeat_once(self) -> None:
        self.battery = max(0.0, self.battery - 0.01)
        await self._pub("telemetry", {"ts": now_iso(), "signalDbm": self.signal + random.randint(-2, 2),
                                      "cpu": random.randint(5, 25), "battery": round(self.battery, 1),
                                      "firmware": self.firmware, "configVersion": self.config_version,
                                      "streaming": self.streaming}, qos=0)
        self.stats["beats"] += 1

    async def emit_event(self, label: str, level_db: float, description: str, duration: float = 3) -> None:
        chunk = {"ts": now_iso(), "label": label, "level_db": level_db, "description": description,
                 "durationSec": duration, "type": "audio_clip"}
        if self.mode == "gateway":
            await self._pub("chunk", chunk)  # the gateway gates and forwards
        elif level_db >= self.gate_db:
            await self._pub("event", {"eventId": f"E-{uuid.uuid4().hex[:12]}", "houseId": self.house,
                                      "deviceId": self.id, **chunk})
        self.stats["events"] += 1

    async def on_cmd(self, suffix: str, msg: dict) -> None:
        if suffix == "provision":
            cfg = msg.get("config", {})
            self.config, self.config_version = cfg.get("params", {}), cfg.get("version", 1)
            log.info("%s provisioned with config v%s", self.id, self.config_version)
            await self._pub("ack", {"commandId": "provision", "ok": True, "appliedVersion": self.config_version})
            return
        cid = msg.get("commandId", "")
        if cid in self._seen:
            await self._pub("ack", self._seen[cid])  # retry: answer again, never run twice
            return
        exp = msg.get("expiresAt")
        if exp and datetime.fromisoformat(exp.replace("Z", "+00:00")) < datetime.now(timezone.utc):
            log.info("%s refuses expired command %s", self.id, cid)
            return
        cmd = msg.get("cmd")
        ack: dict = {"commandId": cid, "ok": True}
        if cmd == "applyConfig":
            cfg = msg.get("config", {})
            self.config, self.config_version = cfg.get("params", {}), cfg.get("version", self.config_version)
            ack["appliedVersion"] = self.config_version
            log.info("%s applied config v%s %s", self.id, self.config_version, self.config)
        elif cmd == "reboot":
            ack["message"] = "rebooting"
            self._seen[cid] = ack
            await self._pub("ack", ack)
            self.stats["acks"] += 1
            asyncio.create_task(self._reboot())
            return
        elif cmd == "startStream":
            self.streaming = True
        elif cmd == "stopStream":
            self.streaming = False
        elif cmd == "wifiTest":
            ssid = (msg.get("args") or {}).get("ssid")
            ok = self.signal > -85
            ack.update(ok=ok, signalDbm=self.signal, latencyMs=random.randint(12, 70),
                       message=f"joined {ssid}" if ssid and ok else ("link ok" if ok else "signal too weak"))
            if not ok:
                ack["error"] = "signal too weak"
        elif cmd == "update":
            fw = (msg.get("args") or {}).get("firmware")
            await asyncio.sleep(1)
            self.firmware = fw or self.firmware
            ack["firmware"] = self.firmware
        elif cmd == "decommission":
            self.running = False
            ack["message"] = "stopping"
        else:
            ack = {"commandId": cid, "ok": False, "error": f"unknown command {cmd}"}
        self._seen[cid] = ack
        await self._pub("ack", ack)
        self.stats["acks"] += 1

    async def _reboot(self) -> None:
        log.info("%s rebooting (5 s)", self.id)
        self.paused = True
        await asyncio.sleep(5)
        self.paused = False
        await self.heartbeat_once()

    async def on_ctl(self, msg: dict) -> None:
        a = msg.get("action")
        if a == "event":
            label, db, text = SCENARIOS.get(msg.get("scenario", "glass"), SCENARIOS["glass"])
            await self.emit_event(label, float(msg.get("db", db)), msg.get("text", text))
        elif a == "signal":
            self.signal = int(msg.get("dbm", -85))
        elif a == "battery":
            self.battery = float(msg.get("pct", 10))
        elif a == "offline":
            self.running = False  # leaves without a clean disconnect -> last will
        log.info("%s control: %s", self.id, msg)

    async def _loops(self, c: aiomqtt.Client) -> None:
        async def beats():
            while self.running:
                if not self.paused:
                    await self.heartbeat_once()
                await asyncio.sleep(self.heartbeat)

        async def noise():
            while self.running:
                await asyncio.sleep(self.noise_every * random.uniform(0.5, 1.5))
                await self.emit_event("background", random.uniform(30, 45), "quiet room tone")

        async def inbox():
            async for m in c.messages:
                topic = str(m.topic)
                if not m.payload:
                    continue
                msg = json.loads(m.payload)
                if topic.startswith("simctl/"):
                    await self.on_ctl(msg)
                else:
                    await self.on_cmd(topic.rsplit("/", 1)[1], msg)
                if not self.running:
                    return

        tasks = [asyncio.create_task(x()) for x in (beats, noise, inbox)]
        while self.running:
            await asyncio.sleep(0.2)
        for t in tasks:
            t.cancel()

    async def start(self) -> None:
        will = aiomqtt.Will(f"{self.prefix}/status", "offline", qos=1)
        tls = aiomqtt.TLSParameters() if self.tls else None
        backoff = 1
        while self.running:
            try:
                async with aiomqtt.Client(self.host, self.port, username=self.username, password=self.password,
                                          identifier=f"sim-{self.id}", will=will, keepalive=15, tls_params=tls) as c:
                    self.client = c
                    await c.subscribe(f"{self.prefix}/cmd", qos=1)
                    await c.subscribe(f"{self.prefix}/provision", qos=1)
                    if self.mode == "gateway":
                        await c.subscribe(f"simctl/{self.id}", qos=1)
                    await self.heartbeat_once()  # first heartbeat at once: device shows online quickly
                    log.info("%s connected (%s mode) to %s:%s", self.id, self.mode, self.host, self.port)
                    await self._loops(c)
                    if not self.running:
                        # drop the socket without DISCONNECT so the broker sends the last will
                        c._client.socket().close()  # noqa: SLF001
                        return
            except aiomqtt.MqttError as e:
                if not self.running:
                    return
                log.warning("%s: broker error %s (retry in %ss)", self.id, e, backoff)
            except OSError:
                return
            self.client = None
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)


class SimRunner:
    """Spawns many DeviceSim objects (load test, F2.12)."""

    def __init__(self, sims: list[DeviceSim]):
        self.sims = sims
        self.tasks: list[asyncio.Task] = []

    async def spawn(self) -> None:
        for s in self.sims:
            self.tasks.append(asyncio.create_task(s.start()))
            await asyncio.sleep(0.01)  # do not open all sockets in the same millisecond

    async def stop(self) -> None:
        for s in self.sims:
            s.running = False
        await asyncio.gather(*self.tasks, return_exceptions=True)


def main() -> None:
    p = argparse.ArgumentParser(description="SafeNest device simulator (F2.12)")
    p.add_argument("--house", default=os.environ.get("HOUSE_ID", "H-1042"))
    p.add_argument("--devices", default=os.environ.get("SIM_DEVICES", "D-210,D-211,D-212"),
                   help="comma-separated device ids (gateway mode)")
    p.add_argument("--creds", help="JSON list of V1 answers for direct mode (from scripts/provision.py)")
    p.add_argument("--mode", choices=["gateway", "direct"], default=os.environ.get("SIM_MODE", "gateway"))
    p.add_argument("--host", default=os.environ.get("SIM_MQTT_HOST", "localhost"))
    p.add_argument("--port", type=int, default=int(os.environ.get("SIM_MQTT_PORT", "1884")))
    p.add_argument("--heartbeat", type=float, default=float(os.environ.get("HEARTBEAT_SEC", "30")))
    p.add_argument("--event-every", type=float, default=0, help="random loud event about every N s per device; total rate = devices / N per second (0 = off)")
    a = p.parse_args()
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    sims: list[DeviceSim] = []
    if a.mode == "direct":
        with open(a.creds) as f:
            creds = json.load(f)
        for c in creds:
            sims.append(DeviceSim(c["houseId"], c["deviceId"], a.host, a.port, username=c["mqtt"]["username"],
                                  password=c["mqtt"]["key"], mode="direct", heartbeat=a.heartbeat))
    else:
        for d in a.devices.split(","):
            sims.append(DeviceSim(a.house, d.strip(), a.host, a.port, heartbeat=a.heartbeat))

    async def run():
        runner = SimRunner(sims)
        await runner.spawn()
        log.info("%d simulated device(s) started", len(sims))
        if a.event_every > 0:
            async def storm():
                while True:
                    await asyncio.sleep(a.event_every / max(1, len(sims)))
                    s = random.choice(sims)
                    label, db, text = random.choice(list(SCENARIOS.values()))
                    await s.emit_event(label, db, text)
            asyncio.create_task(storm())
        await asyncio.gather(*runner.tasks)

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
