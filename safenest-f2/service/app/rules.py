"""Business logic of the device manager as pure functions.

ConfigRules (Table 31) and the four decision tables (Tables 33-36). They take
plain values and return a result, so each row of each table has a unit test.
"""
from __future__ import annotations

import re

DEVICE_TYPES = ("microphone", "camera", "sensor", "gateway")
COMMANDS = ("reboot", "startStream", "stopStream", "applyConfig", "update", "wifiTest", "decommission")
USER_COMMANDS = ("reboot", "startStream", "stopStream", "applyConfig", "update")
SAMPLE_RATES = (8000, 16000, 44100)
RESOLUTIONS = ("480p", "720p", "1080p")
ON_OFF = ("on", "off")
DAYS = ("all", "weekdays", "weekends", "mon", "tue", "wed", "thu", "fri", "sat", "sun")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

# Rooms where a camera is never allowed (system design, safety requirements).
NO_CAMERA_ROOM_TYPES = ("bathroom", "restroom")


# ---------------------------------------------------------------- configuration
def default_config(device_type: str, room_type: str | None = None, heartbeat_sec: int = 30) -> dict:
    """First configuration (version 1) published on /provision."""
    all_day = [{"days": "all", "from": "00:00", "to": "23:59"}]
    if device_type == "microphone":
        return {"sampleRate": 16000, "sensitivity": 3, "schedule": all_day, "audio": "on", "camera": "off"}
    if device_type == "camera":
        # A camera in a bedroom is off unless the owner turns it on.
        cam = "off" if room_type in ("bedroom",) + NO_CAMERA_ROOM_TYPES else "on"
        return {"resolution": "720p", "sensitivity": 3, "schedule": all_day, "audio": "off", "camera": cam}
    if device_type == "sensor":
        return {"sensitivity": 3, "schedule": all_day}
    return {"heartbeatSec": heartbeat_sec, "gateDb": 55}  # gateway: heartbeat and EventGate threshold


class ConfigRules:
    @staticmethod
    def validate(params: dict, device_type: str) -> dict[str, str]:
        """Returns {field: error}. Empty dict means valid."""
        errs: dict[str, str] = {}
        if "sensitivity" in params:
            s = params["sensitivity"]
            if not isinstance(s, int) or isinstance(s, bool) or not 1 <= s <= 5:
                errs["sensitivity"] = "must be an integer from 1 to 5"
        if "sampleRate" in params and params["sampleRate"] not in SAMPLE_RATES:
            errs["sampleRate"] = f"must be one of {list(SAMPLE_RATES)}"
        if "resolution" in params and params["resolution"] not in RESOLUTIONS:
            errs["resolution"] = f"must be one of {list(RESOLUTIONS)}"
        for k in ("audio", "camera"):
            if k in params and params[k] not in ON_OFF:
                errs[k] = "must be on or off"
        if "schedule" in params:
            sched = params["schedule"]
            if not isinstance(sched, list) or not sched:
                errs["schedule"] = "must be a non-empty list of {days, from, to}"
            else:
                for i, w in enumerate(sched):
                    if not isinstance(w, dict) or w.get("days") not in DAYS \
                            or not _HHMM.match(str(w.get("from", ""))) or not _HHMM.match(str(w.get("to", ""))):
                        errs[f"schedule[{i}]"] = "needs days and valid HH:MM from/to"
        if "gateDb" in params and not (isinstance(params["gateDb"], (int, float)) and 20 <= params["gateDb"] <= 120):
            errs["gateDb"] = "must be between 20 and 120 dB"
        if "heartbeatSec" in params and not (isinstance(params["heartbeatSec"], int) and 5 <= params["heartbeatSec"] <= 300):
            errs["heartbeatSec"] = "must be 5 to 300 seconds"
        if device_type == "microphone" and params.get("camera") == "on":
            errs["camera"] = "camera is never on for a microphone"
        if device_type == "microphone" and "resolution" in params:
            errs["resolution"] = "a microphone has no resolution"
        known = {"sensitivity", "sampleRate", "resolution", "audio", "camera", "schedule", "gateDb", "heartbeatSec"}
        for k in params:
            if k not in known:
                errs[k] = "unknown parameter"
        return errs

    @staticmethod
    def diff(old: dict, new: dict) -> dict:
        """Fields that changed: {field: [old, new]} (shown in the version history)."""
        keys = set(old) | set(new)
        return {k: [old.get(k), new.get(k)] for k in sorted(keys) if old.get(k) != new.get(k)}


def camera_locked(room_type: str | None, room_camera_allowed: bool) -> bool:
    """Room camera lock: never in a bathroom, and off in a room the owner has not opened."""
    if room_type in NO_CAMERA_ROOM_TYPES:
        return True
    return not room_camera_allowed


# ---------------------------------------------------------------- Table 33
def decide_registration(user_allowed: bool, fields_valid: bool, serial_used: bool, room_in_house: bool) -> int:
    """Decision table for device registration. Returns the HTTP status."""
    if not user_allowed:
        return 403  # R1
    if not fields_valid:
        return 400  # R2
    if serial_used:
        return 409  # R3
    if not room_in_house:
        return 400  # R4
    return 201  # R5


# ---------------------------------------------------------------- Table 34
def decide_config(values_in_range: bool, version_current: bool, room_rule_allows: bool, device_online: bool) -> str:
    """Decision table for configuration changes. Returns 400, 409, 403, 'pending' or 'send'."""
    if not values_in_range:
        return "400"  # R1
    if not version_current:
        return "409"  # R2
    if not room_rule_allows:
        return "403"  # R3
    if not device_online:
        return "pending"  # R4: save, pending
    return "send"  # R5: save, send


# ---------------------------------------------------------------- Table 35
def decide_state(closed: bool, silent_sec: float | None, signal_dbm: float | None, battery: float | None,
                 offline_after_sec: int = 90, weak_dbm: int = -80, low_battery: int = 15) -> str:
    """Decision table for device state."""
    if closed:
        return "closed"  # R1
    if silent_sec is None or silent_sec > offline_after_sec:
        return "offline"  # R2
    if (signal_dbm is not None and signal_dbm < weak_dbm) or (battery is not None and battery < low_battery):
        return "degraded"  # R3
    return "online"  # R4


# ---------------------------------------------------------------- Table 36
def decide_command(user_allowed: bool, device_online: bool, start_stream_and_camera_locked: bool,
                   another_running: bool) -> int:
    """Decision table for commands. Returns the HTTP status (202 = send)."""
    if not user_allowed:
        return 403  # R1
    if not device_online:
        return 409  # R2 (DEVICE_OFFLINE)
    if start_stream_and_camera_locked:
        return 403  # R3
    if another_running:
        return 409  # R4
    return 202  # R5
