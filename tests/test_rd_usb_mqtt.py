"""Tests for the MQTT discovery and state messages built from rd-usb measurements."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

import rd_usb_mqtt
from rd_usb_mqtt import (
    DISCOVERY_ROOT_KEYS,
    FIELDS,
    Message,
    Meter,
    Settings,
    Topics,
    build_discovery,
    build_state,
    digest,
    discovery_is_current,
    main,
    parse_port_macs,
    read_meter,
    run,
    settings_from_env,
    stale_discovery,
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
UM34C = Meter("UM34C", "00:15:A3:00:2D:BF", "00:15:A3:00:2D:BF")
LIVE_MAC = "00:16:A6:00:1C:E3"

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
        ({"version": "UM34C", "rfcomm_address": "00:15:A3:00:2D:BF"}, UM34C),
        (
            {"version": "TC66C", "ble_address": "aa:bb:cc:dd:ee:ff"},
            Meter("TC66C", "aa:bb:cc:dd:ee:ff", "AA:BB:CC:DD:EE:FF"),
        ),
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


def test_live_ha_regression_bridged_port_is_named_after_model_and_mac(tmp_path: Path) -> None:
    # Live on HAOS (0.1.2 pre-release): the bridged UM34C came out as
    # sensor.um34c_serial_run_rd_usb_rfcomm0_*, named after the port.
    config_file = tmp_path / "config.json"
    config_file.write_text(json.dumps({"version": "UM34C Serial", "port": "/run/rd-usb/rfcomm0"}), encoding="utf-8")
    meter = read_meter(config_file, parse_port_macs(f"/run/rd-usb/rfcomm0={LIVE_MAC.lower()}"))
    assert meter.mac == LIVE_MAC
    assert meter.object_id == "um34c_0016a6001ce3"
    body = json.loads(build_discovery(meter, SETTINGS).payload)
    assert body["device"]["name"] == f"UM34C {LIVE_MAC}"
    assert body["device"]["model"] == "UM34C"
    assert body["components"]["voltage"]["default_entity_id"] == "sensor.rd_usb_um34c_0016a6001ce3_voltage"
    assert body["components"]["voltage"]["unique_id"] == "rd_usb_um34c_0016a6001ce3_voltage"
    # The 0.1.x device (named after the port) is removed by clearing its retained discovery.
    legacy = "homeassistant/device/rd_usb_um34c_serial_run_rd_usb_rfcomm0/config"
    assert stale_discovery(meter, SETTINGS, Topics()) == [Message(legacy, "", retain=True)]
    # Once cleared, never again.
    assert stale_discovery(meter, SETTINGS, Topics(cleared=(legacy,))) == []


def test_previous_meter_discovery_is_cleared_on_a_meter_change() -> None:
    old = "homeassistant/device/rd_usb_um25c_112233445566/config"
    legacy = "homeassistant/device/rd_usb_um34c_00_15_a3_00_2d_bf/config"
    stale = stale_discovery(UM34C, SETTINGS, Topics(discovery=old, cleared=(legacy,)))
    assert stale == [Message(old, "", retain=True)]


def test_run_publishes_and_remembers_topics(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[list[Message]] = []
    monkeypatch.setattr(rd_usb_mqtt, "publish", lambda messages, _settings: sent.append(messages))
    (tmp_path / "config.json").write_text(json.dumps({"version": "UM34C", "rfcomm_address": UM34C.mac}), "utf-8")
    settings_file = tmp_path / "mqtt.json"
    settings_file.write_text(json.dumps({"host": "core-mosquitto", "port": "1883", "password": "pw"}), "utf-8")
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps([UM_MEASUREMENT]), "utf-8")
    env = {
        "RD_USB_DATA_DIR": str(tmp_path),
        "RD_USB_MQTT_SETTINGS": str(settings_file),
        "RD_USB_MQTT_DISCOVERY_STATE": str(tmp_path / "digest"),
    }
    run(payload, env)
    run(payload, env)
    assert [len(batch) for batch in sent] == [3, 1]  # legacy clear + discovery + state, then state
    topics = Topics.load(tmp_path / "mqtt-topics.json")
    assert topics.discovery == "homeassistant/device/rd_usb_um34c_0015a3002dbf/config"
    assert topics.cleared == ("homeassistant/device/rd_usb_um34c_00_15_a3_00_2d_bf/config",)


def test_main_reports_a_broker_failure_without_a_traceback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_messages: list[Message], _settings: Settings) -> None:
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr(rd_usb_mqtt, "publish", refuse)
    (tmp_path / "config.json").write_text("{}", "utf-8")
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps([UM_MEASUREMENT]), "utf-8")
    monkeypatch.setenv("RD_USB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("RD_USB_MQTT_HOST", "h")
    monkeypatch.setenv("RD_USB_MQTT_PORT", "1883")
    monkeypatch.setenv("RD_USB_MQTT_DISCOVERY_STATE", str(tmp_path / "digest"))
    assert main(["rd_usb_mqtt.py", str(payload)]) == 1


def test_parse_port_macs_ignores_junk() -> None:
    assert parse_port_macs("") == {}
    assert parse_port_macs(f"/a=1,/b={LIVE_MAC},broken") == {"/b": LIVE_MAC}


def test_data_lines_have_distinct_names_and_keep_their_values() -> None:
    # Live: "Data+ voltage"/"Data- voltage" both slugified to data_voltage; HA created data_minus
    # first (sorted keys), so data_voltage showed D- and data_voltage_2 D+.
    components = json.loads(build_discovery(UM34C, SETTINGS).payload)["components"]
    names = [component["name"] for component in components.values()]
    assert len({name.lower().replace("+", "").replace("-", "") for name in names}) == len(names)
    assert components["data_plus"]["name"] == "Data plus voltage"
    assert components["data_plus"]["value_template"] == "{{ value_json.data_plus }}"
    assert components["data_minus"]["name"] == "Data minus voltage"
    assert components["data_minus"]["value_template"] == "{{ value_json.data_minus }}"
    state = json.loads(build_state(dict(UM_MEASUREMENT, data_plus=3.09, data_minus=0.0), UM34C, SETTINGS).payload)
    assert (state["data_plus"], state["data_minus"]) == (3.09, 0.0)


def test_only_rarely_changing_entities_are_enabled_by_default() -> None:
    components = json.loads(build_discovery(UM34C, SETTINGS).payload)["components"]
    enabled = {key for key, component in components.items() if component["enabled_by_default"]}
    assert enabled == {"mode_name"}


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
    assert discovery.topic == "homeassistant/device/rd_usb_um34c_0015a3002dbf/config"
    assert discovery.retain is True
    body = json.loads(discovery.payload)
    assert body["state_topic"] == "rd_usb/um34c_0015a3002dbf/state"
    assert body["device"]["identifiers"] == ["rd_usb_um34c_0015a3002dbf"]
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
    assert state.topic == "rd_usb/um34c_0015a3002dbf/state"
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
