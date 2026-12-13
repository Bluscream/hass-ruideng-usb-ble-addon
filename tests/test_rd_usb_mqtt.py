"""Tests for the MQTT discovery and state messages built from rd-usb measurements."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from rd_usb_mqtt import Meter, Settings, build_messages, read_meter, settings_from_env

if TYPE_CHECKING:
    from pathlib import Path

SETTINGS = Settings(
    host="core-mosquitto",
    port=1883,
    username=None,
    password=None,
    topic_prefix="rd_usb",
    discovery_prefix="homeassistant",
    expire_after=60,
)

# Shape of one UM34C measurement as rd-usb's interfaces/um.py reports it.
UM_MEASUREMENT: dict[str, object] = {
    "timestamp": 1765600000,
    "voltage": 5.12,
    "current": 0.512,
    "power": 2.621,
    "temperature": 27,
    "data_plus": 0.6,
    "data_minus": 0.6,
    "mode_id": 7,
    "mode_name": "DCP1.5A",
    "accumulated_current": 1234,
    "accumulated_power": 6000,
    "accumulated_time": 3600,
    "resistance": 10.0,
    "session_id": 3,
}


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({"version": "UM34C", "rfcomm_address": "00:15:A3:00:2D:BF"}, Meter("UM34C", "00:15:A3:00:2D:BF")),
        ({"version": "TC66C", "ble_address": "AA:BB:CC:DD:EE:FF"}, Meter("TC66C", "AA:BB:CC:DD:EE:FF")),
        ({"version": "TC66C-USB", "port": "/dev/ttyACM0"}, Meter("TC66C-USB", "/dev/ttyACM0")),
        ({"version": "UM25C-Serial", "port": "/dev/ttyUSB0"}, Meter("UM25C-Serial", "/dev/ttyUSB0")),
        ({}, Meter("unknown", "default")),
    ],
)
def test_read_meter_picks_the_address_for_the_connection(
    tmp_path: Path, config: dict[str, str], expected: Meter
) -> None:
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps(config), encoding="utf-8")
    assert read_meter(config_file) == expected


def test_object_id_is_topic_safe() -> None:
    assert Meter("TC66C-USB", "/dev/ttyACM0").object_id == "tc66c_usb_dev_ttyacm0"


def test_discovery_is_retained_device_message_with_present_fields_only() -> None:
    measurement = dict(UM_MEASUREMENT, accumulated_time=None)
    discovery, state = build_messages(measurement, Meter("UM34C", "00:15:A3:00:2D:BF"), SETTINGS)

    assert discovery.topic == "homeassistant/device/rd_usb_um34c_00_15_a3_00_2d_bf/config"
    assert discovery.retain is True
    body = json.loads(discovery.payload)
    assert body["state_topic"] == "rd_usb/um34c_00_15_a3_00_2d_bf/state"
    assert body["device"]["identifiers"] == ["rd_usb_um34c_00_15_a3_00_2d_bf"]
    assert "accumulated_time" not in body["components"]
    voltage = body["components"]["voltage"]
    assert voltage["unit_of_measurement"] == "V"
    assert voltage["device_class"] == "voltage"
    assert voltage["value_template"] == "{{ value_json.voltage }}"
    mode = body["components"]["mode_name"]
    assert "unit_of_measurement" not in mode
    assert "state_class" not in mode

    assert state.retain is False
    assert json.loads(state.payload)["voltage"] == 5.12


def test_settings_expire_after_three_intervals_but_at_least_a_minute() -> None:
    env = {"RD_USB_MQTT_HOST": "h", "RD_USB_MQTT_PORT": "1883", "RD_USB_ON_RECEIVE_INTERVAL": "10"}
    assert settings_from_env(env).expire_after == 60
    assert settings_from_env(dict(env, RD_USB_ON_RECEIVE_INTERVAL="30")).expire_after == 90
    assert settings_from_env(env).username is None
