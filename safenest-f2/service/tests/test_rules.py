"""Every row of decision tables 33-36 and the ConfigRules of Table 31."""
import pytest

from app import rules
from app.rules import ConfigRules


@pytest.mark.parametrize("allowed,valid,serial_used,room_ok,expected", [
    (False, True, False, True, 403),   # R1
    (True, False, False, True, 400),   # R2
    (True, True, True, True, 409),     # R3
    (True, True, False, False, 400),   # R4
    (True, True, False, True, 201),    # R5
])
def test_table33_registration(allowed, valid, serial_used, room_ok, expected):
    assert rules.decide_registration(allowed, valid, serial_used, room_ok) == expected


@pytest.mark.parametrize("in_range,current,room_ok,online,expected", [
    (False, True, True, True, "400"),       # R1
    (True, False, True, True, "409"),       # R2
    (True, True, False, True, "403"),       # R3 no camera in bathroom
    (True, True, True, False, "pending"),   # R4 save, pending
    (True, True, True, True, "send"),       # R5 save, send
])
def test_table34_config(in_range, current, room_ok, online, expected):
    assert rules.decide_config(in_range, current, room_ok, online) == expected


@pytest.mark.parametrize("closed,silent,signal,battery,expected", [
    (True, 5, -50, 90, "closed"),        # R1
    (False, 91, -50, 90, "offline"),     # R2: silent over 90 s
    (False, 10, -85, 90, "degraded"),    # R3: weak signal
    (False, 10, -50, 10, "degraded"),    # R3: low battery
    (False, 10, -50, 90, "online"),      # R4
    (False, None, -50, 90, "offline"),   # never seen
])
def test_table35_state(closed, silent, signal, battery, expected):
    assert rules.decide_state(closed, silent, signal, battery) == expected


@pytest.mark.parametrize("allowed,online,cam_locked,running,expected", [
    (False, True, False, False, 403),   # R1
    (True, False, False, False, 409),   # R2
    (True, True, True, False, 403),     # R3
    (True, True, False, True, 409),     # R4
    (True, True, False, False, 202),    # R5
])
def test_table36_commands(allowed, online, cam_locked, running, expected):
    assert rules.decide_command(allowed, online, cam_locked, running) == expected


def test_config_rules_ranges():
    ok = {"sampleRate": 16000, "sensitivity": 3, "audio": "on", "camera": "off",
          "schedule": [{"days": "all", "from": "00:00", "to": "23:59"}]}
    assert ConfigRules.validate(ok, "microphone") == {}
    errs = ConfigRules.validate({"sensitivity": 6, "sampleRate": 22050, "schedule": [{"days": "x", "from": "25:00", "to": "1"}]},
                                "microphone")
    assert set(errs) == {"sensitivity", "sampleRate", "schedule[0]"}


def test_camera_never_on_for_microphone():
    assert "camera" in ConfigRules.validate({"camera": "on"}, "microphone")
    assert ConfigRules.validate({"camera": "on", "resolution": "1080p"}, "camera") == {}


def test_unknown_parameter_rejected():
    assert "fps" in ConfigRules.validate({"fps": 30}, "camera")


def test_diff():
    assert ConfigRules.diff({"sensitivity": 3, "audio": "on"}, {"sensitivity": 4, "audio": "on"}) == {"sensitivity": [3, 4]}


def test_default_configs():
    assert rules.default_config("microphone")["sampleRate"] == 16000
    assert rules.default_config("camera", "bedroom")["camera"] == "off"   # bedroom camera off by default
    assert rules.default_config("camera", "kitchen")["camera"] == "on"


def test_camera_lock():
    assert rules.camera_locked("bathroom", True) is True    # never in a bathroom
    assert rules.camera_locked("bedroom", False) is True    # owner has not opened it
    assert rules.camera_locked("kitchen", True) is False
