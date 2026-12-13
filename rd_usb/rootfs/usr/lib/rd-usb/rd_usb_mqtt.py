"""Publish the latest rd-usb measurement to MQTT with Home Assistant device discovery.

rd-usb calls its on-receive hook with a JSON file holding a list of buffered measurements.
Only the newest one is published: Home Assistant sensors hold a current value, and rd-usb keeps
the full history in its own database.

The retained discovery message is only sent when it changed since the last one this add-on run
sent (tracked in a file under /tmp, which starts empty with every add-on start).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import ssl
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import paho.mqtt.publish as mqtt_publish

if TYPE_CHECKING:
    from paho.mqtt.publish import AuthParameter

logger = logging.getLogger("rd_usb_mqtt")

# Full key names: Home Assistant expands the abbreviation "url" to "support_url" while loading a
# discovery payload, so only the full name passes its origin schema when validated directly.
ORIGIN = {"name": "rd-usb add-on", "support_url": "https://github.com/Bluscream/hass-ruideng-usb-ble-addon"}
# Root keys Home Assistant's device discovery schema accepts that this module uses; everything
# else (expire_after included) belongs in the components.
DISCOVERY_ROOT_KEYS = frozenset({"device", "origin", "components", "state_topic"})
DEFAULT_DISCOVERY_STATE = Path("/tmp/rd-usb-mqtt-discovery.sha256")  # noqa: S108 # meant to reset per run


@dataclass(frozen=True, slots=True)
class Field:
    """A measurement key rd-usb reports and how Home Assistant should present it."""

    key: str
    name: str
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = "measurement"
    precision: int | None = None
    # Owner rule: entities whose value changes on its own all the time start disabled; the user
    # enables the ones they want recorded. Only rarely changing ones are enabled by default.
    enabled: bool = False


FIELDS: tuple[Field, ...] = (
    Field("voltage", "Voltage", "V", "voltage", precision=3),
    Field("current", "Current", "A", "current", precision=4),
    Field("power", "Power", "W", "power", precision=3),
    Field("temperature", "Temperature", "°C", "temperature", precision=0),
    Field("resistance", "Resistance", "Ω", None, precision=1),
    # Distinct names: "Data+ voltage" and "Data- voltage" both slugify to data_voltage.
    Field("data_plus", "Data plus voltage", "V", "voltage", precision=2),
    Field("data_minus", "Data minus voltage", "V", "voltage", precision=2),
    Field("accumulated_current", "Accumulated charge", "mAh", None, "total_increasing", 0),
    Field("accumulated_power", "Accumulated energy", "mWh", "energy", "total_increasing", 0),
    Field("accumulated_time", "Accumulated time", "s", "duration", "total_increasing", 0),
    Field("mode_name", "Charging mode", None, None, None, enabled=True),
)

_MAC = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")
_CONNECTION_SUFFIX = re.compile(r"[\s_-]*(Serial|USB)$")


def _slug(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", raw.lower()).strip("_")


@dataclass(frozen=True, slots=True)
class Meter:
    """The meter rd-usb is configured for, read from its config.json.

    ``address`` is what rd-usb stores (a MAC, or a serial port); ``mac`` is the meter's Bluetooth
    address when known, also for a serial port the add-on bridges to it.
    """

    model: str
    address: str
    mac: str | None = None

    @property
    def base_model(self) -> str:
        """The model without rd-usb's connection suffix ("UM34C Serial" -> "UM34C")."""
        return _CONNECTION_SUFFIX.sub("", self.model) or self.model

    @property
    def object_id(self) -> str:
        """Identifier safe for MQTT topics and Home Assistant unique ids.

        Model plus MAC (``um34c_0016a6001ce3``) when the MAC is known, so it survives a port change.
        """
        if self.mac:
            return _slug(f"{self.base_model}_{self.mac.replace(':', '')}")
        return self.legacy_object_id

    @property
    def legacy_object_id(self) -> str:
        """The 0.1.x identifier: model and stored address (a port for serial models)."""
        return _slug(f"{self.model}_{self.address}")

    @property
    def display_name(self) -> str:
        """Device name: ``UM34C 00:16:A6:00:1C:E3``, or model and port without a MAC."""
        if self.mac:
            return f"{self.base_model} {self.mac}"
        return f"{self.model} ({self.address})"


@dataclass(frozen=True, slots=True)
class Settings:
    """Broker and topic settings handed over by the add-on run script."""

    host: str
    port: int
    username: str | None
    password: str | None
    use_tls: bool
    topic_prefix: str
    discovery_prefix: str
    expire_after: int


@dataclass(frozen=True, slots=True)
class Message:
    """One MQTT message to publish."""

    topic: str
    payload: str
    retain: bool


def parse_port_macs(value: str) -> dict[str, str]:
    """Parse ``PORT=MAC,PORT=MAC`` (the add-on's bridged rfcomm_bind ports)."""
    pairs = (item.rpartition("=") for item in value.split(",") if "=" in item)
    return {port.strip(): mac.strip().upper() for port, _, mac in pairs if _MAC.match(mac.strip().upper())}


def read_meter(config_file: Path, port_macs: dict[str, str] | None = None) -> Meter:
    """Identify the meter from rd-usb's settings; the address key depends on the connection."""
    config = json.loads(config_file.read_text(encoding="utf-8"))
    model = str(config.get("version") or "unknown")
    if model.startswith("TC") and not model.endswith("USB"):
        address = config.get("ble_address")
    elif model.endswith(("USB", "Serial")):
        address = config.get("port")
    else:
        address = config.get("rfcomm_address")
    text = str(address or "default")
    mac = (port_macs or {}).get(text) or (text.upper() if _MAC.match(text.upper()) else None)
    return Meter(model=model, address=text, mac=mac)


def state_topic(meter: Meter, settings: Settings) -> str:
    return f"{settings.topic_prefix}/{meter.object_id}/state"


def build_discovery(meter: Meter, settings: Settings) -> Message:
    """Build the retained device discovery message.

    Every field gets a component, whether or not this model reports it, so the entity set stays
    the same from one message to the next; a field the model lacks reads as unknown, because a
    JSON null renders as "None", which MQTT sensors treat as no value.
    """
    object_id = meter.object_id
    components: dict[str, dict[str, object]] = {}
    for field in FIELDS:
        component: dict[str, object] = {
            "platform": "sensor",
            "name": field.name,
            "unique_id": f"rd_usb_{object_id}_{field.key}",
            # Fixed entity ids: derived from the names, two fields could collide or depend on
            # the order Home Assistant creates them in.
            "default_entity_id": f"sensor.rd_usb_{object_id}_{field.key}",
            "enabled_by_default": field.enabled,
            "value_template": f"{{{{ value_json.{field.key} }}}}",
            "expire_after": settings.expire_after,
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
            "name": meter.display_name,
            "manufacturer": "RuiDeng / RDTech",
            "model": meter.base_model,
        },
        "origin": ORIGIN,
        "state_topic": state_topic(meter, settings),
        "components": components,
    }
    return Message(discovery_topic(object_id, settings), json.dumps(discovery, sort_keys=True), retain=True)


def discovery_topic(object_id: str, settings: Settings) -> str:
    return f"{settings.discovery_prefix}/device/rd_usb_{object_id}/config"


def stale_discovery(meter: Meter, settings: Settings, topics: Topics) -> list[Message]:
    """Clear retained discovery that no longer matches the meter, removing those devices.

    That is the previous meter's (rd-usb was set to another meter or model) and, once, the 0.1.x
    identifier named after the port.
    """
    current = discovery_topic(meter.object_id, settings)
    stale = set()
    if topics.discovery and topics.discovery != current:
        stale.add(topics.discovery)
    legacy = discovery_topic(meter.legacy_object_id, settings)
    if legacy != current and legacy not in topics.cleared:
        stale.add(legacy)
    return [Message(topic, "", retain=True) for topic in sorted(stale)]


@dataclass
class Topics:
    """Discovery topics this add-on sent before, kept in the data dir across runs."""

    discovery: str | None = None
    cleared: tuple[str, ...] = ()

    @classmethod
    def load(cls, path: Path) -> Topics:
        """Read the file; missing or broken means nothing was sent before."""
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return cls()
        if not isinstance(data, dict):
            return cls()
        cleared = data.get("cleared")
        return cls(
            discovery=data.get("discovery") if isinstance(data.get("discovery"), str) else None,
            cleared=tuple(str(t) for t in cleared) if isinstance(cleared, list) else (),
        )

    def save(self, path: Path) -> None:
        """Write the file."""
        path.write_text(json.dumps({"discovery": self.discovery, "cleared": list(self.cleared)}), encoding="utf-8")


def build_state(measurement: dict[str, object], meter: Meter, settings: Settings) -> Message:
    """Build the state message; every field is present, null where the model reports none."""
    state = {field.key: measurement.get(field.key) for field in FIELDS}
    return Message(state_topic(meter, settings), json.dumps(state), retain=False)


def digest(message: Message) -> str:
    return hashlib.sha256(f"{message.topic}\n{message.payload}".encode()).hexdigest()


def discovery_is_current(message: Message, state_file: Path) -> bool:
    """Tell whether this exact discovery message was already sent during this add-on run."""
    return state_file.is_file() and state_file.read_text(encoding="utf-8") == digest(message)


def settings_from_env(env: dict[str, str]) -> Settings:
    """Read the settings; broker details come from the RD_USB_MQTT_SETTINGS file when it is set.

    The add-on keeps the broker credentials out of every process environment (rd-usb, helpers,
    the user's on-receive command) and writes them to that root-only file instead.
    """
    settings_file = env.get("RD_USB_MQTT_SETTINGS")
    if settings_file:
        stored = json.loads(Path(settings_file).read_text(encoding="utf-8"))
        env = {**env, **{f"RD_USB_MQTT_{key.upper()}": str(value) for key, value in stored.items()}}
    interval = int(env.get("RD_USB_ON_RECEIVE_INTERVAL", "10"))
    return Settings(
        host=env["RD_USB_MQTT_HOST"],
        port=int(env["RD_USB_MQTT_PORT"]),
        username=env.get("RD_USB_MQTT_USERNAME") or None,
        password=env.get("RD_USB_MQTT_PASSWORD") or None,
        use_tls=env.get("RD_USB_MQTT_SSL", "false").lower() == "true",
        topic_prefix=env.get("RD_USB_MQTT_TOPIC_PREFIX", "rd_usb"),
        discovery_prefix=env.get("RD_USB_MQTT_DISCOVERY_PREFIX", "homeassistant"),
        # Three missed reports mark the sensors unavailable, but never sooner than a minute.
        expire_after=max(interval * 3, 60),
    )


def publish(messages: list[Message], settings: Settings) -> None:
    auth: AuthParameter | None = None
    if settings.username:
        auth = {"username": settings.username}
        if settings.password:
            auth["password"] = settings.password
    mqtt_publish.multiple(
        [{"topic": m.topic, "payload": m.payload, "retain": m.retain} for m in messages],
        hostname=settings.host,
        port=settings.port,
        auth=auth,
        # Verify the broker against the system CA bundle.
        tls={"ca_certs": ssl.get_default_verify_paths().openssl_cafile} if settings.use_tls else None,
        client_id="",
    )


def run(payload: Path, env: dict[str, str]) -> None:
    """Publish the newest measurement in payload (and discovery when it changed)."""
    measurements = json.loads(payload.read_text(encoding="utf-8"))
    if not isinstance(measurements, list) or not measurements:
        logger.warning("The payload holds no measurements; nothing was published.")
        return
    settings = settings_from_env(env)
    data_dir = Path(env.get("RD_USB_DATA_DIR", "/data/rd-usb"))
    meter = read_meter(data_dir / "config.json", parse_port_macs(env.get("RD_USB_PORT_MACS", "")))
    state_file = Path(env.get("RD_USB_MQTT_DISCOVERY_STATE", str(DEFAULT_DISCOVERY_STATE)))
    topics_file = data_dir / "mqtt-topics.json"
    discovery = build_discovery(meter, settings)
    state = build_state(measurements[-1], meter, settings)
    if discovery_is_current(discovery, state_file):
        publish([state], settings)
    else:
        topics = Topics.load(topics_file)
        stale = stale_discovery(meter, settings, topics)
        publish([*stale, discovery, state], settings)
        state_file.write_text(digest(discovery), encoding="utf-8")
        cleared = tuple(sorted({*topics.cleared, *(m.topic for m in stale)}))
        Topics(discovery.topic, cleared).save(topics_file)
    logger.info("Published a measurement for %s to %s.", meter.model, state.topic)


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    if len(argv) != 2:  # noqa: PLR2004 # program name plus exactly one payload path
        logger.error("Usage: rd_usb_mqtt.py PAYLOAD_FILE")
        return 2
    try:
        run(Path(argv[1]), dict(os.environ))
    except (OSError, ValueError, KeyError) as error:
        # paho raises OSError subclasses for connection, DNS and TLS failures.
        logger.error("Could not publish to MQTT: %s", error)  # noqa: TRY400 # one line, no traceback
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
