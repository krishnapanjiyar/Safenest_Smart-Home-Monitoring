"""Install the demo house H-1042 through the F2 API (safe to run again).

1. Imports the three microphones the alert monitor (F3) already knows:
   D-210 kitchen, D-211 bedroom, D-212 bathroom (staff import with fixed ids).
2. Registers the edge gateway of the house and writes its credentials to
   data/gateway.json (if it exists already, its key is rotated with V13).
3. Optionally (--load N) registers N extra microphones for a direct-mode
   load test and writes their credentials to data/load_creds.json.

Usage: python scripts/demo_setup.py [--api http://localhost:8002] [--secret demo-secret-change-me]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid

import httpx
from jose import jwt

DEVICES = [("D-210", "R-KIT", "Kitchen mic", "SNM2-00210"),
           ("D-211", "R-BED", "Bedroom mic", "SNM2-00211"),
           ("D-212", "R-BATH", "Bathroom mic", "SNM2-00212")]


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--api", default=os.environ.get("F2_API", "http://localhost:8002"))
    p.add_argument("--secret", default=os.environ.get("JWT_SECRET", "demo-secret-change-me"))
    p.add_argument("--house", default="H-1042")
    p.add_argument("--out", default="data")
    p.add_argument("--load", type=int, default=0)
    a = p.parse_args()
    os.makedirs(a.out, exist_ok=True)
    tok = jwt.encode({"sub": "setup-script", "role": "staff", "houses": []}, a.secret, algorithm="HS256")
    h = {"Authorization": f"Bearer {tok}"}
    api = a.api.rstrip("/") + "/api/v1"
    c = httpx.Client(timeout=15)

    for did, room, name, serial in DEVICES:
        r = c.post(f"{api}/houses/{a.house}/devices", headers=h, json={
            "type": "microphone", "model": "SN-Mic-2", "serial": serial, "roomId": room, "name": name,
            "deviceId": did, "wifi": {"ssid": "Lopez-Home", "secret": "demo"}})
        print(f"{did}: {r.status_code} {'registered' if r.status_code == 201 else r.json()['error']['message']}")

    gw_file = os.path.join(a.out, "gateway.json")
    r = c.post(f"{api}/houses/{a.house}/devices", headers=h, json={
        "type": "gateway", "model": "SN-GW-1", "serial": f"GW-{a.house}-001", "name": "Edge gateway"})
    if r.status_code == 201:
        creds = r.json()
    elif r.status_code == 409:
        gw = c.get(f"{api}/houses/{a.house}/gateway", headers=h).json()["deviceId"]
        if os.path.exists(gw_file) and json.load(open(gw_file)).get("deviceId") == gw:
            print(f"gateway {gw}: keeping the credentials in {gw_file}")
            creds = None
        else:  # the key is shown only once; without the file, issue a new one (V13)
            rot = c.post(f"{api}/devices/{gw}/credentials/rotate", headers=h)
            rot.raise_for_status()
            creds = {"deviceId": gw, "mqtt": {"username": gw, "key": rot.json()["key"]}}
    else:
        print("gateway registration failed:", r.status_code, r.text)
        return 1
    if creds:
        with open(gw_file, "w") as f:
            json.dump({**creds, "houseId": a.house}, f, indent=2)
        print(f"gateway {creds['deviceId']}: credentials written to {gw_file}")

    if a.load:
        out = []
        rooms = ["R-KIT", "R-BED", "R-BATH", "R-LIV1"]
        for i in range(a.load):
            r = c.post(f"{api}/houses/{a.house}/devices", headers=h, json={
                "type": "microphone", "model": "SN-Mic-2", "serial": f"LOAD-{uuid.uuid4().hex[:10]}",
                "roomId": rooms[i % len(rooms)], "name": f"load mic {i}"})
            r.raise_for_status()
            out.append({**r.json(), "houseId": a.house})
        path = os.path.join(a.out, "load_creds.json")
        with open(path, "w") as f:
            json.dump(out, f)
        print(f"{len(out)} load-test devices written to {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
