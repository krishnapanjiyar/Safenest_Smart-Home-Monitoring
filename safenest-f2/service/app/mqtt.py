"""MQTT side of the cloud device service.

MqttHandler  - one client to the cloud broker; publishes commands and receives
               telemetry, status, ack and (for the bridge) events. Topic
               scheme of Table 29: sn/{houseId}/{deviceId}/<suffix>.
BrokerAdmin  - CredentialService's port to the broker. DynsecBrokerAdmin uses
               the Mosquitto dynamic-security plugin ($CONTROL topic), so every
               device gets its own user and an access rule limited to its own
               prefix. MemoryBrokerAdmin is used in tests.
"""
from __future__ import annotations

import asyncio
import json
import logging
import ssl
import uuid
from typing import Awaitable, Callable, Protocol

import aiomqtt

log = logging.getLogger("f2.mqtt")

DYNSEC = "$CONTROL/dynamic-security/v1"
SHARE = "$share/f2"
SERVICE_ROLE = "f2-service"


class BrokerDown(Exception):
    pass


class Publisher(Protocol):
    connected: bool

    async def publish(self, topic: str, payload: dict | str | bytes, qos: int = 1, retain: bool = False) -> None: ...


def device_topics(house_id: str, device_id: str) -> str:
    return f"sn/{house_id}/{device_id}"


def parse_topic(topic: str) -> tuple[str, str, str] | None:
    parts = topic.split("/")
    if len(parts) != 4 or parts[0] != "sn":
        return None
    return parts[1], parts[2], parts[3]


class MqttHandler:
    def __init__(self, host: str, port: int, username: str, password: str,
                 on_message: Callable[[str, bytes], Awaitable[None]],
                 tls: bool = False, ca_file: str = "", subscribe_events: bool = True):
        self.host, self.port = host, port
        self.username, self.password = username, password
        self.on_message = on_message
        self.tls, self.ca_file = tls, ca_file
        self.subscribe_events = subscribe_events
        self.client: aiomqtt.Client | None = None
        self.connected = False
        self.ready = asyncio.Event()
        self._stop = False
        self._handlers: set[asyncio.Task] = set()
        self.on_connect: Callable[[], Awaitable[None]] | None = None

    def _tls(self):
        if not self.tls:
            return None
        return aiomqtt.TLSParameters(ca_certs=self.ca_file or None, cert_reqs=ssl.CERT_REQUIRED)

    async def run(self) -> None:
        backoff = 1.0
        while not self._stop:
            try:
                async with aiomqtt.Client(self.host, self.port, username=self.username, password=self.password,
                                          identifier=f"f2-svc-{uuid.uuid4().hex[:6]}", tls_params=self._tls(),
                                          keepalive=30) as client:
                    self.client = client
                    await client.subscribe(f"{DYNSEC}/response", qos=1)
                    self.connected = True
                    self.ready.set()
                    if self.on_connect:
                        # A task, not an await: on_connect may wait for broker answers,
                        # and those arrive through the message loop below.
                        t0 = asyncio.create_task(self._dispatch_connect())
                        self._handlers.add(t0)
                        t0.add_done_callback(self._handlers.discard)
                    subs = [(f"{SHARE}/sn/+/+/telemetry", 0), (f"{SHARE}/sn/+/+/status", 1), (f"{SHARE}/sn/+/+/ack", 1)]
                    if self.subscribe_events:
                        subs.append(("$share/f2-ingest/sn/+/+/event", 1))
                    for t, q in subs:
                        await client.subscribe(t, qos=q)
                    log.info("connected to broker %s:%s", self.host, self.port)
                    backoff = 1.0
                    async for msg in client.messages:
                        t = asyncio.create_task(self._dispatch(str(msg.topic), bytes(msg.payload or b"")))
                        self._handlers.add(t)
                        t.add_done_callback(self._handlers.discard)
            except aiomqtt.MqttError as e:
                if self.connected:
                    log.warning("broker connection lost: %s", e)
                else:
                    log.warning("broker not reachable (%s); retry in %.0fs", e, backoff)
            except asyncio.CancelledError:
                break
            finally:
                self.connected = False
                self.client = None
                self.ready.clear()
            if self._stop:
                break
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 15)

    async def _dispatch_connect(self) -> None:
        try:
            await self.on_connect()
        except Exception as e:
            log.warning("on_connect hook failed: %s", e)

    async def _dispatch(self, topic: str, payload: bytes) -> None:
        try:
            await self.on_message(topic, payload)
        except Exception:
            log.exception("handler failed for %s", topic)

    async def publish(self, topic: str, payload: dict | str | bytes, qos: int = 1, retain: bool = False) -> None:
        if not self.connected or self.client is None:
            raise BrokerDown("MQTT broker is not connected")
        if isinstance(payload, dict):
            payload = json.dumps(payload)
        try:
            await self.client.publish(topic, payload, qos=qos, retain=retain, timeout=5)
        except aiomqtt.MqttError as e:
            raise BrokerDown(str(e)) from e

    def stop(self) -> None:
        self._stop = True


# --------------------------------------------------------------------- admin
class BrokerAdmin(Protocol):
    async def bootstrap(self) -> None: ...
    async def create_user(self, username: str, password: str, topic_prefix: str) -> None: ...
    async def set_password(self, username: str, password: str) -> None: ...
    async def revoke(self, username: str) -> None: ...


class MemoryBrokerAdmin:
    """Keeps users in memory. Used by tests and when BROKER_ADMIN=memory."""

    def __init__(self):
        self.users: dict[str, dict] = {}
        self.fail_next = False

    async def bootstrap(self) -> None:
        return None

    async def create_user(self, username, password, topic_prefix):
        if self.fail_next:
            self.fail_next = False
            raise BrokerDown("simulated broker failure")
        self.users[username] = {"password": password, "acl": topic_prefix}

    async def set_password(self, username, password):
        self.users[username]["password"] = password

    async def revoke(self, username):
        self.users.pop(username, None)


class DynsecBrokerAdmin:
    """Mosquitto dynamic security over MQTT. Responses arrive on $CONTROL/.../response."""

    def __init__(self, mqtt: MqttHandler, timeout: float = 5.0):
        self.mqtt = mqtt
        self.timeout = timeout
        self.ready = False
        self._waiting: dict[str, asyncio.Future] = {}

    async def on_response(self, payload: bytes) -> None:
        try:
            data = json.loads(payload)
        except ValueError:
            return
        for resp in data.get("responses", []):
            fut = self._waiting.pop(resp.get("correlationData", ""), None)
            if fut and not fut.done():
                fut.set_result(resp)

    async def _cmd(self, command: dict, ok_errors: tuple[str, ...] = ()) -> dict:
        if not self.mqtt.connected:
            raise BrokerDown("MQTT broker is not connected")
        cid = uuid.uuid4().hex
        fut = asyncio.get_running_loop().create_future()
        self._waiting[cid] = fut
        await self.mqtt.publish(DYNSEC, {"commands": [{**command, "correlationData": cid}]})
        try:
            resp = await asyncio.wait_for(fut, self.timeout)
        except asyncio.TimeoutError as e:
            self._waiting.pop(cid, None)
            raise BrokerDown(f"broker did not answer {command['command']}") from e
        err = resp.get("error")
        if err and not any(o in err for o in ok_errors):
            raise BrokerDown(f"{command['command']}: {err}")
        return resp

    async def bootstrap(self) -> None:
        """Give the service user the right to publish commands and provisioning on sn/#.

        Adding a role to a connected client makes Mosquitto disconnect it, so
        the role is added only when it is missing; the handler reconnects and
        calls bootstrap again, which then finds the role and returns.
        """
        me = await self._cmd({"command": "getClient", "username": self.mqtt.username})
        roles = [r.get("rolename") for r in (me.get("data", {}).get("client", {}).get("roles") or [])]
        if SERVICE_ROLE in roles:
            self.ready = True
            return
        # '#' does not match topics that start with '$', so shared
        # subscriptions ($share/...) need their own rule.
        await self._cmd({"command": "createRole", "rolename": SERVICE_ROLE, "acls": [
            {"acltype": "publishClientSend", "topic": "sn/#", "allow": True},
            {"acltype": "subscribePattern", "topic": "sn/#", "allow": True},
            {"acltype": "subscribePattern", "topic": "$share/#", "allow": True},
        ]}, ok_errors=("already exists",))
        log.info("granting %s to %s; the broker will reconnect this client", SERVICE_ROLE, self.mqtt.username)
        try:
            await self._cmd({"command": "addClientRole", "username": self.mqtt.username, "rolename": SERVICE_ROLE},
                            ok_errors=("already",))
        except BrokerDown:
            pass  # expected: the broker drops us while answering

    async def create_user(self, username: str, password: str, topic_prefix: str) -> None:
        role = f"dev-{username}"
        acls = [
            {"acltype": "publishClientSend", "topic": f"{topic_prefix}/#", "allow": True},
            {"acltype": "subscribePattern", "topic": f"{topic_prefix}/#", "allow": True},
        ]
        await self._cmd({"command": "deleteClient", "username": username}, ok_errors=("not found",))
        await self._cmd({"command": "deleteRole", "rolename": role}, ok_errors=("not found",))
        await self._cmd({"command": "createRole", "rolename": role, "acls": acls})
        await self._cmd({"command": "createClient", "username": username, "password": password,
                         "roles": [{"rolename": role}]})

    async def set_password(self, username: str, password: str) -> None:
        await self._cmd({"command": "setClientPassword", "username": username, "password": password})

    async def revoke(self, username: str) -> None:
        # deleteClient also disconnects an open session of that user.
        await self._cmd({"command": "deleteClient", "username": username}, ok_errors=("not found",))
        await self._cmd({"command": "deleteRole", "rolename": f"dev-{username}"}, ok_errors=("not found",))
