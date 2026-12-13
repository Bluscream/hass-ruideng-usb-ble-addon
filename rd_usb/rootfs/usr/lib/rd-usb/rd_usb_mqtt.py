"""Publish the latest rd-usb measurement to MQTT with Home Assistant device discovery.

rd-usb calls its on-receive hook with a JSON file holding a list of buffered measurements.
Only the newest one is published: Home Assistant sensors hold a current value, and rd-usb keeps
the full history in its own database.
"""

from __future__ import annotations

import json
import logging
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import paho.mqtt.publish as mqtt_publish

logger = logging.getLogger("rd_usb_mqtt")

ORIGIN = {"name": "rd-usb add-on", "url": "https://github.com/Bluscream/hass-ruideng-usb-ble-addon"}


@dataclass(frozen=True, slots=True)
class Field:
    """A measurement key rd-usb reports and how Home Assistant should present it."""

    key: str
    name: str
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = "measurement"
    precision: int | None = None


FIELDS: tuple[Field, ...] = (
    Field("voltage", "Voltage", "V", "voltage", precision=3),
    Field("current", "Current", "A", "current", precision=4),
    Field("power", "Power", "W", "power", precision=3),
    Field("temperature", "Temperature", "°C", "temperature", precision=0),
    Field("resistance", "Resistance", "Ω", None, precision=1),
    Field("data_plus", "Data+ voltage", "V", "voltage", precision=2),
    Field("data_minus", "Data- voltage", "V", "voltage", precision=2),
    Field("accumulated_current", "Accumulated charge", "mAh", None, "total_increasing", 0),
    Field("accumulated_power", "Accumulated energy", "mWh", "energy", "total_increasing", 0),
    Field("accumulated_time", "Accumulated time", "s", "duration", "total_increasing", 0),
    Field("mode_name", "Charging mode", None, None, None),
)


@dataclass(frozen=True, slots=True)
class Meter:
    """The meter rd-usb is configured for, read from its config.json."""

    model: str
    address: str

    @property
    def object_id(self) -> str:
        """Identifier safe for MQTT topics and Home Assistant unique ids."""
        raw = f"{self.model}_{self.address}".lower()
        return re.sub(r"[^a-z0-9]+", "_", raw).strip("_")


@dataclass(frozen=True, slots=True)
class Settings:
    """Broker and topic settings handed over by the add-on run script."""

    host: str
    port: int
    username: str | None
    password: str | None
    topic_prefix: str
    discovery_prefix: str
    expire_after: int


@dataclass(frozen=True, slots=True)
class Message:
    """One MQTT message to publish."""

    topic: str
    payload: str
    retain: bool


def read_meter(config_file: Path) -> Meter:
    """Identify the meter from rd-usb's settings; the address key depends on the connection."""
    config = json.loads(config_file.read_text(encoding="utf-8"))
    model = str(config.get("version") or "unknown")
    if model.startswith("TC") and not model.endswith("USB"):
        address = config.get("ble_address")
    elif model.endswith(("USB", "Serial")):
        address = config.get("port")
    else:
        address = config.get("rfcomm_address")
    return Meter(model=model, address=str(address or "default"))


def build_messages(measurement: dict[str, object], meter: Meter, settings: Settings) -> list[Message]:
    """Build the retained discovery message and the state message for one measurement."""
    object_id = meter.object_id
    state_topic = f"{settings.topic_prefix}/{object_id}/state"
    components: dict[str, dict[str, object]] = {}
    for field in FIELDS:
        if measurement.get(field.key) is None:
            continue
        component: dict[str, object] = {
            "platform": "sensor",
            "name": field.name,
            "unique_id": f"rd_usb_{object_id}_{field.key}",
            "value_template": f"{{{{ value_json.{field.key} }}}}",
        }
        optional = {
            "unit_of_measurement": field.unit,
            "device_class": field.device_class,
            "state_class": field.state_class,
            "suggested_display_precision": field.precision,
        }
        component.update({key: value for key, value in optional.items() if value is not None})
        components[field.key] = component

    discovery = {
        "device": {
            "identifiers": [f"rd_usb_{object_id}"],
            "name": f"{meter.model} ({meter.address})",
            "manufacturer": "RuiDeng / RDTech",
            "model": meter.model,
        },
        "origin": ORIGIN,
        "state_topic": state_topic,
        "expire_after": settings.expire_after,
        "components": components,
    }
    state = {field.key: measurement.get(field.key) for field in FIELDS}
    return [
        Message(f"{settings.discovery_prefix}/device/rd_usb_{object_id}/config", json.dumps(discovery), retain=True),
        Message(state_topic, json.dumps(state), retain=False),
    ]


def settings_from_env(env: dict[str, str]) -> Settings:
    interval = int(env.get("RD_USB_ON_RECEIVE_INTERVAL", "10"))
    return Settings(
        host=env["RD_USB_MQTT_HOST"],
        port=int(env["RD_USB_MQTT_PORT"]),
        username=env.get("RD_USB_MQTT_USERNAME") or None,
        password=env.get("RD_USB_MQTT_PASSWORD") or None,
        topic_prefix=env.get("RD_USB_MQTT_TOPIC_PREFIX", "rd_usb"),
        discovery_prefix=env.get("RD_USB_MQTT_DISCOVERY_PREFIX", "homeassistant"),
        # Three missed reports mark the sensors unavailable, but never sooner than a minute.
        expire_after=max(interval * 3, 60),
    )


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    if len(argv) != 2:  # noqa: PLR2004 # program name plus exactly one payload path
        logger.error("Usage: rd-usb-mqtt PAYLOAD_FILE")
        return 2

    measurements = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    if not isinstance(measurements, list) or not measurements:
        logger.warning("The payload holds no measurements; nothing was published.")
        return 0

    settings = settings_from_env(dict(os.environ))
    meter = read_meter(Path(os.environ.get("RD_USB_DATA_DIR", "/data/rd-usb")) / "config.json")
    messages = build_messages(measurements[-1], meter, settings)
    auth = {"username": settings.username, "password": settings.password} if settings.username else None
    mqtt_publish.multiple(
        [{"topic": m.topic, "payload": m.payload, "retain": m.retain} for m in messages],
        hostname=settings.host,
        port=settings.port,
        auth=auth,  # type: ignore[arg-type] # paho's AuthParameter TypedDict marks password NotRequired; a str | None value is accepted at runtime.
        client_id="",
    )
    logger.info("Published a measurement for %s to %s.", meter.model, messages[1].topic)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
