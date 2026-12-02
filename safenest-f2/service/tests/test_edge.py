"""Edge gateway (F2.10): EventGate, outbox order, 24 h limit, replay (Algorithm 10), device simulator."""
import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from edge.gateway import CloudLink, EdgeManager, EventGate  # noqa: E402
from edge.store import EdgeDB, Outbox  # noqa: E402
from simulator.devices import DeviceSim  # noqa: E402


def test_event_gate():
    g = EventGate(55)
    assert g.pass_({"level_db": 92})
    assert not g.pass_({"level_db": 40})
    assert not g.pass_({"level_db": "loud"})
    assert g.should_upload({"eventId": "E", "level_db": 70}) and not g.should_upload({"level_db": 70})


def test_outbox_keeps_order_and_marks_sent():
    ob = Outbox(EdgeDB(":memory:"))
    for i in range(120):
        ob.put("t", {"i": i})
    b1 = ob.next_batch(50)
    assert [m["payload"]["i"] for m in b1] == list(range(50))
    ob.mark_sent([m["id"] for m in b1])
    assert ob.next_batch(1)[0]["payload"]["i"] == 50 and ob.size() == 70


def test_outbox_drops_data_older_than_24h_oldest_first():
    clock = [1000.0]
    ob = Outbox(EdgeDB(":memory:"), clock=lambda: clock[0])
    ob.put("t", {"i": "old"})
    clock[0] += 3600
    ob.put("t", {"i": "new"})
    clock[0] += 23 * 3600 + 1  # old one is now just over 24 h
    assert [m["payload"]["i"] for m in ob.next_batch(10)] == ["new"]


async def test_replay_stops_on_failure_and_keeps_the_rest():
    ob = Outbox(EdgeDB(":memory:"))
    sent = []

    async def publish(topic, payload, qos):
        if len(sent) == 70:
            raise ConnectionError("link lost")
        sent.append(payload["i"])

    link = CloudLink(ob, publish)
    for i in range(100):
        link.send("t", {"i": i})
    link.on_up()
    assert link.state == "replaying"
    n = await link.flush()
    assert n == 70 and not link.up and link.state == "buffering"
    assert ob.size() == 30 and ob.next_batch(1)[0]["payload"]["i"] == 70  # nothing lost, order kept
    sent.clear()

    async def publish_ok(topic, payload, qos):
        sent.append(payload["i"])
    link._publish = publish_ok
    link.on_up()
    assert await link.flush() == 30 and sent == list(range(70, 100)) and link.state == "connected"


async def test_gateway_gates_chunks_and_buffers_while_down(tmp_path):
    m = EdgeManager("H-1042", "D-GW", "k", "x", 1, "x", 1, str(tmp_path / "edge.db"), gate_db=55)
    assert not m.link.up
    await m.on_device_msg("sn/H-1042/D-210/chunk", json.dumps({"level_db": 40, "label": "tv"}).encode())
    assert m.outbox.size() == 0  # quiet audio never leaves the house
    await m.on_device_msg("sn/H-1042/D-210/chunk", json.dumps(
        {"level_db": 92, "label": "glass_break", "description": "glass"}).encode())
    batch = m.outbox.next_batch(10)
    assert len(batch) == 1 and batch[0]["topic"] == "sn/H-1042/D-210/event"
    ev = batch[0]["payload"]
    assert ev["eventId"].startswith("E-") and ev["houseId"] == "H-1042" and ev["level_db"] == 92
    assert m.events.recent(1)[0]["event_id"] == ev["eventId"]
    await m.on_device_msg("sn/H-2001/D-300/chunk", json.dumps({"level_db": 99}).encode())  # other house
    assert m.outbox.size() == 1


async def test_gateway_handles_own_commands_once(tmp_path):
    m = EdgeManager("H-1042", "D-GW", "k", "x", 1, "x", 1, str(tmp_path / "edge.db"))
    cmd = {"commandId": "C-1", "cmd": "applyConfig", "config": {"version": 2, "params": {"gateDb": 70, "heartbeatSec": 10}},
           "expiresAt": "2999-01-01T00:00:00Z"}
    await m._own_message("cmd", cmd)
    await m._own_message("cmd", cmd)  # retry
    acks = [b["payload"] for b in m.outbox.next_batch(10)]
    assert acks == [{"commandId": "C-1", "ok": True, "appliedVersion": 2}] * 2
    assert m.gate.threshold == 70 and m.heartbeat_sec == 10
    await m._own_message("cmd", {"commandId": "C-2", "cmd": "reboot", "expiresAt": "2000-01-01T00:00:00Z"})
    assert m.outbox.size() == 2  # expired: not executed, not acked


class Rec(DeviceSim):
    def __init__(self, **kw):
        super().__init__("H-1042", "D-210", "x", 1, **kw)
        self.out = []

    async def _pub(self, suffix, payload, qos=1):
        self.out.append((suffix, payload))


async def test_device_sim_commands():
    s = Rec()
    await s.on_cmd("provision", {"config": {"version": 1, "params": {"sensitivity": 3}}})
    assert s.out[-1] == ("ack", {"commandId": "provision", "ok": True, "appliedVersion": 1})
    c = {"commandId": "C-9", "cmd": "applyConfig", "config": {"version": 4, "params": {"sensitivity": 5}},
         "expiresAt": "2999-01-01T00:00:00Z"}
    await s.on_cmd("cmd", c)
    await s.on_cmd("cmd", c)
    assert s.config_version == 4 and s.out[-1] == s.out[-2]
    await s.on_cmd("cmd", {"commandId": "C-10", "cmd": "reboot", "expiresAt": "2000-01-01T00:00:00Z"})
    assert s.out[-1][1]["commandId"] == "C-9"  # expired command ignored
    s.signal = -90
    await s.on_cmd("cmd", {"commandId": "C-11", "cmd": "wifiTest", "args": {"ssid": "x"}})
    assert s.out[-1][1]["ok"] is False


async def test_device_sim_direct_mode_gates_itself():
    s = Rec(mode="direct", gate_db=55)
    await s.emit_event("tv", 40, "tv")
    await s.emit_event("glass_break", 92, "glass")
    assert [x[0] for x in s.out] == ["event"]
    assert s.out[0][1]["eventId"].startswith("E-") and s.out[0][1]["deviceId"] == "D-210"


async def test_link_up_after_simulated_outage_triggers_replay(tmp_path):
    m = EdgeManager("H-1042", "D-GW", "k", "x", 1, "x", 1, str(tmp_path / "edge.db"))
    m.link.send("t", {"i": 1})
    m.forced_down = True
    m.link.on_down()
    m.cloud_client = object()  # still connected to the broker
    sent = []

    async def pub(topic, payload, qos=1, retain=False):
        sent.append(payload)
    m.link._publish = pub
    m.forced_down = False
    m.link.on_up()
    assert await m.link.flush() == 1 and sent == [{"i": 1}]
