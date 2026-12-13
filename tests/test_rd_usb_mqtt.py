"""Tests for the MQTT discovery and state messages built from rd-usb measurements."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from rd_usb_mqtt import (
    DISCOVERY_ROOT_KEYS,
    FIELDS,
    Meter,
    Settings,
    build_discovery,
    build_state,
    digest,
    discovery_is_current,
    read_meter,
    settings_from_env,
)

if TYPE_CHECKING:
    from pathlib import Path

SETTINGS = Settings(
    host="core-mosquitto",
    port=1883,
    username=None,
    password=None,
    use_tls=False,
    topic_prefix="rd_usb",
    discovery_prefix="homeassistant",
    expire_after=60,
)
UM34C = Meter("UM34C", "00:15:A3:00:2D:BF")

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


def test_discovery_root_has_only_keys_the_device_schema_accepts() -> None:
    # Regression: a root-level expire_after made Home Assistant reject the whole device discovery
    # ("extra keys not allowed @ data['expire_after']").
    body = json.loads(build_discovery(UM34C, SETTINGS).payload)
    assert set(body) <= DISCOVERY_ROOT_KEYS
    assert "expire_after" not in body
    assert all(component["expire_after"] == 60 for component in body["components"].values())


def test_origin_uses_full_key_names() -> None:
    # Regression: origin.url (an abbreviation) failed Home Assistant's origin schema, which only
    # takes the full names name, sw_version and support_url.
    origin = json.loads(build_discovery(UM34C, SETTINGS).payload)["origin"]
    assert set(origin) <= {"name", "sw_version", "support_url"}
    assert origin["name"]


def test_discovery_is_a_retained_device_message() -> None:
    discovery = build_discovery(UM34C, SETTINGS)
    assert discovery.topic == "homeassistant/device/rd_usb_um34c_00_15_a3_00_2d_bf/config"
    assert discovery.retain is True
    body = json.loads(discovery.payload)
    assert body["state_topic"] == "rd_usb/um34c_00_15_a3_00_2d_bf/state"
    assert body["device"]["identifiers"] == ["rd_usb_um34c_00_15_a3_00_2d_bf"]
    voltage = body["components"]["voltage"]
    assert voltage["unit_of_measurement"] == "V"
    assert voltage["device_class"] == "voltage"
    assert voltage["value_template"] == "{{ value_json.voltage }}"
    mode = body["components"]["mode_name"]
    assert "unit_of_measurement" not in mode
    assert "state_class" not in mode


def test_component_set_is_stable_whatever_the_model_reports() -> None:
    body = json.loads(build_discovery(Meter("TC66C", "AA:BB:CC:DD:EE:FF"), SETTINGS).payload)
    assert set(body["components"]) == {field.key for field in FIELDS}


def test_state_carries_every_field_with_null_for_missing() -> None:
    state = build_state(dict(UM_MEASUREMENT, accumulated_time=None), UM34C, SETTINGS)
    assert state.retain is False
    assert state.topic == "rd_usb/um34c_00_15_a3_00_2d_bf/state"
    body = json.loads(state.payload)
    assert set(body) == {field.key for field in FIELDS}
    assert body["voltage"] == 5.12
    assert body["accumulated_time"] is None


def test_discovery_is_only_resent_when_it_changes(tmp_path: Path) -> None:
    state_file = tmp_path / "discovery.sha256"
    first = build_discovery(UM34C, SETTINGS)
    assert not discovery_is_current(first, state_file)
    state_file.write_text(digest(first), encoding="utf-8")
    assert discovery_is_current(build_discovery(UM34C, SETTINGS), state_file)
    other_meter = build_discovery(Meter("UM25C", "11:22:33:44:55:66"), SETTINGS)
    assert not discovery_is_current(other_meter, state_file)


def test_settings_from_env() -> None:
    env = {"RD_USB_MQTT_HOST": "h", "RD_USB_MQTT_PORT": "1883", "RD_USB_ON_RECEIVE_INTERVAL": "10"}
    assert settings_from_env(env).expire_after == 60
    assert settings_from_env(dict(env, RD_USB_ON_RECEIVE_INTERVAL="30")).expire_after == 90
    assert settings_from_env(env).username is None
    assert settings_from_env(env).use_tls is False
    assert settings_from_env(dict(env, RD_USB_MQTT_SSL="true")).use_tls is True
