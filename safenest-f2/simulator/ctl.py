"""Demo control for the simulated house (gateway mode).

  python -m simulator.ctl event D-210 glass        # loud glass break -> passes the gate -> F3 alert
  python -m simulator.ctl event D-211 tv           # 50 dB TV -> dropped by the gate (never leaves the house)
  python -m simulator.ctl signal D-211 -88         # weak Wi-Fi -> device turns degraded
  python -m simulator.ctl signal D-211 -50         # recovers
  python -m simulator.ctl offline D-212            # device dies -> last will -> offline -> device.missed
  python -m simulator.ctl link down                # Internet outage at the house: events buffer in the outbox
  python -m simulator.ctl link up                  # link back: outbox replays in order
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os

import aiomqtt


async def send(host: str, port: int, topic: str, body: dict) -> None:
    async with aiomqtt.Client(host, port, identifier=None) as c:
        await c.publish(topic, json.dumps(body), qos=1)
    print(f"sent {body} -> {topic}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("action", choices=["event", "signal", "battery", "offline", "link"])
    p.add_argument("target", help="device id, or up/down for link")
    p.add_argument("value", nargs="?", help="scenario name, dBm or battery %%")
    p.add_argument("--db", type=float, help="override the sound level")
    p.add_argument("--house", default=os.environ.get("HOUSE_ID", "H-1042"))
    p.add_argument("--host", default=os.environ.get("LOCAL_MQTT_HOST", "localhost"))
    p.add_argument("--port", type=int, default=int(os.environ.get("LOCAL_MQTT_PORT", "1884")))
    a = p.parse_args()
    if a.action == "link":
        asyncio.run(send(a.host, a.port, f"edgectl/{a.house}", {"link": a.target}))
        return
    body: dict = {"action": a.action}
    if a.action == "event":
        body["scenario"] = a.value or "glass"
        if a.db is not None:
            body["db"] = a.db
    elif a.action == "signal":
        body["dbm"] = int(a.value or -88)
    elif a.action == "battery":
        body["pct"] = float(a.value or 10)
    asyncio.run(send(a.host, a.port, f"simctl/{a.target}", body))


if __name__ == "__main__":
    main()
