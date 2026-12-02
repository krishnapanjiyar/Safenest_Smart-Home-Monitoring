"""EventBridge: MQTT sn/{houseId}/{deviceId}/event -> alert monitor (F3).

The design hands /event to F3's ingest workers over MQTT (Table 29: "passed on
to the alert monitor; not handled here"). The F3 build of Deliverable #3 takes
events at POST /events instead (its DECISIONS.md: "MQTT -> HTTP"). This bridge
joins the two: it holds a shared subscription ($share/f2-ingest), checks that
the topic, the payload and the device record agree, and forwards the event in
F3's EventIn format. F3 de-duplicates on eventId, so the edge replay after an
outage can repeat an event without a second alert.
"""
from __future__ import annotations

import asyncio
import logging

import httpx

log = logging.getLogger("f2.bridge")

# What the on-device audio front end reports when it sends only a label.
LABEL_TEXT = {
    "glass_break": "Sharp crash of shattering glass followed by two seconds of silence",
    "fall": "Heavy thud then a groan as if someone fell",
    "scream": "Someone screaming loudly",
    "cough": "A dry cough repeated three times",
    "door": "Front door latch clicking open",
    "smoke_alarm": "High-pitched beeping of a smoke alarm",
    "help": "A person calling for help",
}


def to_f3(house_id: str, device_id: str, msg: dict) -> dict:
    desc = msg.get("description") or LABEL_TEXT.get(msg.get("label", "")) or \
        f"{msg.get('type', 'audio')} event, {msg.get('label', 'unlabelled sound')}"
    return {
        "eventId": msg["eventId"],
        "houseId": house_id,
        "deviceId": device_id,
        "ts": msg.get("ts"),
        "description": desc,
        "levelDb": float(msg.get("level_db", msg.get("levelDb", 0)) or 0),
        "durationSec": float(msg.get("durationSec", 0) or 0),
    }


class EventBridge:
    def __init__(self, rt, http: httpx.AsyncClient | None):
        self.rt = rt
        self.http = http
        self.stats = {"received": 0, "forwarded": 0, "duplicates": 0, "rejected": 0, "failed": 0}

    async def on_event(self, house_id: str, device_id: str, msg: dict) -> dict:
        self.stats["received"] += 1
        device = await self.rt.store.get_device(device_id)
        problem = None
        if not msg.get("eventId"):
            problem = "missing eventId"
        elif not device or device["houseId"] != house_id:
            problem = "unknown device for this house"
        elif device["status"] == "closed":
            problem = "device is closed"
        elif msg.get("houseId", house_id) != house_id or msg.get("deviceId", device_id) != device_id:
            problem = "payload ids do not match the topic"
        if problem:
            self.stats["rejected"] += 1
            await self.rt.bus.note("event.rejected", deviceId=device_id, houseId=house_id, reason=problem)
            return {"forwarded": False, "reason": problem}
        body = to_f3(house_id, device_id, msg)
        if not self.rt.settings.f3_url or self.http is None:
            await self.rt.bus.note("event.received", deviceId=device_id, eventId=body["eventId"],
                                   description=body["description"], levelDb=body["levelDb"], forwarded=False)
            return {"forwarded": False, "reason": "F3_URL not set"}
        url = self.rt.settings.f3_url.rstrip("/") + "/events"
        headers = {"Authorization": f"Bearer {self.rt.settings.f3_token}"}
        for attempt in range(4):
            try:
                r = await self.http.post(url, json=body, headers=headers, timeout=15)
                if r.status_code < 300:
                    out = r.json()
                    dup = bool(out.get("duplicate"))
                    self.stats["duplicates" if dup else "forwarded"] += 1
                    await self.rt.bus.note("event.forwarded", deviceId=device_id, eventId=body["eventId"],
                                           description=body["description"], duplicate=dup,
                                           alertId=out.get("alertId"))
                    return {"forwarded": True, "duplicate": dup, "f3": out}
                if r.status_code < 500:
                    self.stats["failed"] += 1
                    log.warning("F3 refused event %s: %s %s", body["eventId"], r.status_code, r.text[:200])
                    await self.rt.bus.note("event.refused", deviceId=device_id, eventId=body["eventId"],
                                           status=r.status_code, detail=r.text[:200])
                    return {"forwarded": False, "status": r.status_code}
            except httpx.HTTPError as e:
                log.warning("F3 not reachable (attempt %d): %s", attempt + 1, e)
            await asyncio.sleep(0.5 * 2 ** attempt)
        self.stats["failed"] += 1
        await self.rt.bus.note("event.failed", deviceId=device_id, eventId=body["eventId"])
        return {"forwarded": False, "reason": "F3 unavailable"}
