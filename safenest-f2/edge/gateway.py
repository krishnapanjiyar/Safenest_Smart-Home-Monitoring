"""Edge gateway of one house (F2.10, Fig. 41 and 47).

Devices in the house publish to a local Mosquitto broker using the same topic
scheme as the cloud (sn/{houseId}/{deviceId}/...):

  local  .../chunk      audio summary from a microphone (level, label/description)
  local  .../telemetry  heartbeat
  local  .../ack        command result
  local  .../status     last will of the device ("offline")

The gateway
  * gates audio chunks (EventGate): quiet audio never leaves the house,
  * turns a loud chunk into an event with a unique eventId, keeps it in
    local_events (24 h) and puts it in the outbox,
  * forwards acks and status changes through the outbox (ordered, durable),
  * forwards heartbeats directly while the link is up (stale heartbeats are
    worthless after an outage, so they are not buffered),
  * relays cloud commands and provisioning (sn/{houseId}/+/cmd|provision)
    to the local broker, and handles the commands addressed to itself.

CloudLink link states (Fig. 47): connected -> buffering (link lost)
-> replaying (link up) -> connected (outbox empty). Replay is Algorithm 10:
batches of 50, stop on the first failure, keep the rest for later. The cloud
ignores an eventId it has already seen, so a repeated message is harmless.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import time
import uuid
from datetime import datetime, timezone

import aiomqtt

from .store import EdgeDB, LocalDevices, LocalEvents, Outbox

log = logging.getLogger("edge")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EventGate:
    """Lets a chunk through only if its level is above the threshold."""

    def __init__(self, threshold_db: float = 55.0):
        self.threshold = threshold_db

    def pass_(self, chunk: dict) -> bool:
        try:
            return float(chunk.get("level_db", chunk.get("levelDb", 0))) >= self.threshold
        except (TypeError, ValueError):
            return False

    def should_upload(self, ev: dict) -> bool:
        return bool(ev.get("eventId")) and self.pass_(ev)


class CloudLink:
    BATCH = 50

    def __init__(self, outbox: Outbox, publish):
        self.outbox = outbox
        self._publish = publish  # async (topic, payload, qos) -> None; raises on failure
        self.up = False
        self.state = "buffering"
        self.last_sync: str | None = None
        self._kick = asyncio.Event()

    def send(self, topic: str, payload: dict, qos: int = 1) -> None:
        """Every message goes through the outbox, so order survives an outage."""
        self.outbox.put(topic, payload, qos)
        self._kick.set()

    def on_down(self) -> None:
        if self.up:
            log.warning("cloud link lost: buffering")
        self.up = False
        self.state = "buffering"

    def on_up(self) -> None:
        self.up = True
        self.state = "replaying" if self.outbox.size() else "connected"
        self._kick.set()

    async def flush(self) -> int:
        """Algorithm 10. Returns the number of messages sent."""
        sent = 0
        while self.up:
            batch = self.outbox.next_batch(self.BATCH)
            if not batch:
                break
            done: list[int] = []
            try:
                for m in batch:
                    await self._publish(m["topic"], m["payload"], m["qos"])
                    done.append(m["id"])
            except Exception as e:
                log.warning("replay stopped after %d messages: %s", len(done), e)
                self.outbox.mark_sent(done)
                sent += len(done)
                self.on_down()
                return sent
            self.outbox.mark_sent(done)
            sent += len(done)
            self.last_sync = now_iso()
        if self.up:
            self.state = "connected"
        return sent

    async def run(self) -> None:
        while True:
            await self._kick.wait()
            self._kick.clear()
            if self.up:
                n = await self.flush()
                if n:
                    log.info("sent %d buffered message(s) to the cloud", n)


class EdgeManager:
    def __init__(self, house_id: str, gateway_id: str, key: str, cloud_host: str, cloud_port: int,
                 local_host: str, local_port: int, db_path: str, gate_db: float = 55.0,
                 heartbeat_sec: int = 30, tls: bool = False, ca_file: str = ""):
        self.house, self.gw, self.key = house_id, gateway_id, key
        self.cloud = (cloud_host, cloud_port)
        self.local = (local_host, local_port)
        self.tls, self.ca_file = tls, ca_file
        self.db = EdgeDB(db_path)
        self.outbox = Outbox(self.db)
        self.events = LocalEvents(self.db)
        self.devices = LocalDevices(self.db)
        self.gate = EventGate(gate_db)
        self.heartbeat_sec = heartbeat_sec
        self.config_version = 0
        self.cloud_client: aiomqtt.Client | None = None
        self.local_client: aiomqtt.Client | None = None
        self.link = CloudLink(self.outbox, self._cloud_publish)
        self.started = time.time()
        self.forced_down = False  # demo: simulate an Internet outage without killing the broker
        self._seen_cmds: dict[str, dict] = {}

    # ------------------------------------------------------------ cloud side
    async def _cloud_publish(self, topic: str, payload, qos: int = 1, retain: bool = False) -> None:
        if self.cloud_client is None or not self.link.up or self.forced_down:
            raise ConnectionError("cloud link down")
        data = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
        await self.cloud_client.publish(topic, data, qos=qos, retain=retain, timeout=5)

    async def _cloud_loop(self) -> None:
        backoff = 1
        tls = aiomqtt.TLSParameters(ca_certs=self.ca_file or None) if self.tls else None
        will = aiomqtt.Will(f"sn/{self.house}/{self.gw}/status", "offline", qos=1)
        while True:
            if self.forced_down:
                self.link.on_down()
                await asyncio.sleep(1)
                continue
            try:
                async with aiomqtt.Client(self.cloud[0], self.cloud[1], username=self.gw, password=self.key,
                                          identifier=f"gw-{self.gw}", will=will, tls_params=tls,
                                          keepalive=20, clean_session=False) as c:
                    self.cloud_client = c
                    await c.subscribe(f"sn/{self.house}/+/cmd", qos=1)
                    await c.subscribe(f"sn/{self.house}/+/provision", qos=1)
                    log.info("connected to cloud broker %s:%s as %s", *self.cloud, self.gw)
                    self.link.on_up()
                    await self._heartbeat()
                    backoff = 1
                    async for m in c.messages:
                        if self.forced_down:
                            continue  # simulated outage: nothing gets through
                        await self._on_cloud(str(m.topic), bytes(m.payload or b""), m.retain)
            except aiomqtt.MqttError as e:
                log.warning("cloud broker unreachable: %s (retry in %ss)", e, backoff)
            finally:
                self.cloud_client = None
                self.link.on_down()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _on_cloud(self, topic: str, payload: bytes, retain: bool) -> None:
        parts = topic.split("/")
        if len(parts) != 4:
            return
        _, house, device, suffix = parts
        if house != self.house:
            return
        if device == self.gw:
            if payload:
                await self._own_message(suffix, json.loads(payload))
            return
        # relay to the device on the local network; keep provisioning retained there too
        if self.local_client is not None:
            await self.local_client.publish(topic, payload, qos=1, retain=(suffix == "provision"))

    async def _own_message(self, suffix: str, msg: dict) -> None:
        if suffix == "provision":
            self._apply(msg.get("config", {}))
            self.link.send(f"sn/{self.house}/{self.gw}/ack",
                           {"commandId": "provision", "ok": True, "appliedVersion": msg.get("config", {}).get("version", 1)})
            return
        cid = msg.get("commandId", "")
        if cid in self._seen_cmds:  # a retry of a command we already ran: answer again, do not run again
            self.link.send(f"sn/{self.house}/{self.gw}/ack", self._seen_cmds[cid])
            return
        exp = msg.get("expiresAt")
        if exp and datetime.fromisoformat(exp.replace("Z", "+00:00")) < datetime.now(timezone.utc):
            return  # never execute after expiry
        cmd = msg.get("cmd")
        ack = {"commandId": cid, "ok": True}
        if cmd == "applyConfig":
            self._apply(msg.get("config", {}))
            ack["appliedVersion"] = self.config_version
        elif cmd == "wifiTest":
            ack.update(signalDbm=-45 - random.randint(0, 10), latencyMs=random.randint(15, 60), message="gateway link ok")
        elif cmd == "reboot":
            ack["message"] = "gateway restart simulated"
        elif cmd == "update":
            ack["firmware"] = msg.get("args", {}).get("firmware")
        self._seen_cmds[cid] = ack
        self.link.send(f"sn/{self.house}/{self.gw}/ack", ack)

    def _apply(self, cfg: dict) -> None:
        params = cfg.get("params", {})
        if "gateDb" in params:
            self.gate.threshold = float(params["gateDb"])
        if "heartbeatSec" in params:
            self.heartbeat_sec = int(params["heartbeatSec"])
        self.config_version = int(cfg.get("version", self.config_version))
        log.info("gateway config v%s applied: gate %.0f dB, heartbeat %ss", self.config_version,
                 self.gate.threshold, self.heartbeat_sec)

    async def _heartbeat(self) -> None:
        if not self.link.up:
            return
        try:
            await self._cloud_publish(f"sn/{self.house}/{self.gw}/telemetry", {
                "ts": now_iso(), "signalDbm": -50, "cpu": 12, "battery": 100, "firmware": "gw-1.0.0",
                "configVersion": self.config_version, "outboxSize": self.outbox.size(),
                "lastSync": self.link.last_sync, "linkState": self.link.state,
            }, qos=0)
        except Exception:
            pass

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_sec)
            await self._heartbeat()

    # ------------------------------------------------------------ house side
    async def _local_loop(self) -> None:
        while True:
            try:
                async with aiomqtt.Client(self.local[0], self.local[1], identifier=f"gw-local-{self.gw}") as c:
                    self.local_client = c
                    for suffix in ("chunk", "telemetry", "ack", "status"):
                        await c.subscribe(f"sn/{self.house}/+/{suffix}", qos=1)
                    log.info("listening to the local broker %s:%s", *self.local)
                    async for m in c.messages:
                        await self.on_device_msg(str(m.topic), bytes(m.payload or b""))
            except aiomqtt.MqttError as e:
                log.warning("local broker unreachable: %s", e)
            finally:
                self.local_client = None
            await asyncio.sleep(2)

    async def on_device_msg(self, topic: str, payload: bytes) -> None:
        parts = topic.split("/")
        if len(parts) != 4 or parts[1] != self.house:
            return
        device, suffix = parts[2], parts[3]
        if suffix == "status":
            state = payload.decode(errors="replace").strip()
            self.devices.seen(device, state)
            self.link.send(f"sn/{self.house}/{device}/status", state if state else "offline")  # type: ignore[arg-type]
            return
        try:
            msg = json.loads(payload)
        except ValueError:
            return
        if suffix == "telemetry":
            self.devices.seen(device, "online", msg.get("signalDbm"), msg.get("battery"))
            if self.link.up:
                try:
                    await self._cloud_publish(topic, msg, qos=0)
                except Exception:
                    pass
        elif suffix == "ack":
            self.link.send(topic, msg)
        elif suffix == "chunk":
            if not self.gate.pass_(msg):
                return  # quiet audio never leaves the house
            ev = {
                "schema": "sn.event/1", "eventId": msg.get("eventId") or f"E-{uuid.uuid4().hex[:12]}",
                "houseId": self.house, "deviceId": device, "ts": msg.get("ts") or now_iso(),
                "type": msg.get("type", "audio_clip"), "label": msg.get("label"),
                "description": msg.get("description"), "level_db": msg.get("level_db"),
                "durationSec": msg.get("durationSec", 3),
                "clip": f"local://{self.house}/{device}/{int(time.time())}.opus",
            }
            self.events.add(ev)
            self.link.send(f"sn/{self.house}/{device}/event", ev)
            log.info("event %s from %s passed the gate (%.0f dB) -> %s", ev["eventId"], device,
                     float(msg.get("level_db", 0)), "cloud" if self.link.up else "outbox")

    # ------------------------------------------------------------ outage switch for the demo
    async def _control_loop(self) -> None:
        """Local topic sn/{house}/{gw}/edgectl: {"link": "down"|"up"} simulates an Internet outage."""
        while True:
            try:
                async with aiomqtt.Client(self.local[0], self.local[1], identifier=f"gw-ctl-{self.gw}") as c:
                    await c.subscribe(f"edgectl/{self.house}", qos=1)
                    async for m in c.messages:
                        cmd = json.loads(m.payload or b"{}")
                        if cmd.get("link") == "down":
                            log.warning("DEMO: Internet outage simulated")
                            self.forced_down = True
                            self.link.on_down()
                        elif cmd.get("link") == "up":
                            log.warning("DEMO: Internet back")
                            self.forced_down = False
                            if self.cloud_client is not None:
                                self.link.on_up()  # replay the outbox (Algorithm 10)
                                await self._heartbeat()
            except aiomqtt.MqttError:
                await asyncio.sleep(2)

    async def run(self) -> None:
        await asyncio.gather(self._local_loop(), self._cloud_loop(), self.link.run(), self._heartbeat_loop(),
                             self._control_loop())


def main() -> None:
    p = argparse.ArgumentParser(description="SafeNest edge gateway (F2.10)")
    p.add_argument("--house", default=os.environ.get("HOUSE_ID", "H-1042"))
    p.add_argument("--gateway-id", default=os.environ.get("GATEWAY_ID"))
    p.add_argument("--key", default=os.environ.get("GATEWAY_KEY"))
    p.add_argument("--creds", default=os.environ.get("GATEWAY_CREDS"), help="JSON file with deviceId and mqtt.key")
    p.add_argument("--cloud-host", default=os.environ.get("CLOUD_MQTT_HOST", "localhost"))
    p.add_argument("--cloud-port", type=int, default=int(os.environ.get("CLOUD_MQTT_PORT", "1883")))
    p.add_argument("--local-host", default=os.environ.get("LOCAL_MQTT_HOST", "localhost"))
    p.add_argument("--local-port", type=int, default=int(os.environ.get("LOCAL_MQTT_PORT", "1884")))
    p.add_argument("--db", default=os.environ.get("EDGE_DB", "./data/edge.db"))
    p.add_argument("--gate-db", type=float, default=float(os.environ.get("GATE_DB", "55")))
    p.add_argument("--heartbeat", type=int, default=int(os.environ.get("HEARTBEAT_SEC", "30")))
    p.add_argument("--tls", action="store_true", default=os.environ.get("CLOUD_MQTT_TLS") == "true")
    p.add_argument("--ca-file", default=os.environ.get("CLOUD_MQTT_CA", ""))
    a = p.parse_args()
    if a.creds:
        with open(a.creds) as f:
            c = json.load(f)
        a.gateway_id = a.gateway_id or c["deviceId"]
        a.key = a.key or c["mqtt"]["key"]
    if not a.gateway_id or not a.key:
        p.error("--gateway-id and --key (or --creds) are required; register the gateway with V1 first")
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    mgr = EdgeManager(a.house, a.gateway_id, a.key, a.cloud_host, a.cloud_port, a.local_host, a.local_port,
                      a.db, a.gate_db, a.heartbeat, a.tls, a.ca_file)
    try:
        asyncio.run(mgr.run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
