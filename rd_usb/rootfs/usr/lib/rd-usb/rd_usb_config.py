#!/usr/bin/env python3
"""Set rd-usb's start-up connection settings in its config.json before rd-usb starts.

rd-usb reconnects to the stored meter at start when ``setup.auto_connect`` is ``"yes"``
(webapp/backend.py, handle_auto_connect), and waits ``serial_timeout`` seconds (default 10) for a
serial frame. A UM meter accepts exactly one RFCOMM link, so a server that grabs it on its own at
start blocks every other consumer; this lets the deployment decide instead.

Only the named keys change; everything else in config.json stays as rd-usb wrote it::

    rd_usb_config.py --data-dir /opt/rd-usb/data --auto-connect no --serial-timeout 20
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger("rd_usb_config")


def missing_for_connect(config: dict[str, Any]) -> list[str]:
    """Return the keys rd-usb's auto-connect needs but config lacks (empty: it can connect).

    rd-usb's handle_auto_connect passes config.json to on_open, which indexes ``version``,
    ``name`` and ``rate`` directly: a missing one raises KeyError at start and rd-usb dies.
    ``<model> Serial`` and ``TC66C USB`` also need ``port``. A missing Bluetooth address is
    handled by rd-usb itself (it logs and stays idle), so it is not checked here.
    """
    missing = [key for key in ("version", "name", "rate") if key not in config]
    version = config.get("version")
    if isinstance(version, str) and version.endswith(("Serial", "USB")) and not config.get("port"):
        missing.append("port")
    return missing


def apply(config: dict[str, Any], *, auto_connect: bool | None, serial_timeout: int | None) -> dict[str, Any]:
    """Return config with the requested settings; None leaves a setting as it is.

    Auto-connect is forced off while no meter is stored completely (see missing_for_connect),
    whatever was requested or saved, because rd-usb would crash at start.
    """
    updated = dict(config)
    setup_now = updated.get("setup")
    saved_on = isinstance(setup_now, dict) and setup_now.get("auto_connect") == "yes"
    missing = missing_for_connect(updated)
    if missing and (auto_connect or (auto_connect is None and saved_on)):
        logger.warning(
            "Auto-connect stays off: no meter is saved yet (config.json lacks %s). "
            "Connect once from rd-usb's page; auto-connect applies from the next start.",
            ", ".join(missing),
        )
        auto_connect = False
    if auto_connect is not None:
        setup = updated.get("setup")
        setup = dict(setup) if isinstance(setup, dict) else {}
        setup["auto_connect"] = "yes" if auto_connect else "no"
        updated["setup"] = setup
    if serial_timeout is not None:
        updated["serial_timeout"] = serial_timeout
    return updated


def load(path: Path) -> dict[str, Any]:
    """Read config.json like rd-usb does: missing or unreadable means empty."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        logger.warning("%s is not valid JSON; leaving it untouched.", path)
        raise
    return data if isinstance(data, dict) else {}


def save(path: Path, config: dict[str, Any]) -> None:
    """Write atomically, in rd-usb's own layout (indent=True), so a crash never truncates it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = path.stat().st_mode & 0o777
    except FileNotFoundError:
        mode = 0o644
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        try:
            json.dump(config, tmp, indent=True)
            # NamedTemporaryFile creates 0600; keep the mode rd-usb's file had.
            Path(tmp.name).chmod(mode)
        except BaseException:
            tmp.close()
            Path(tmp.name).unlink(missing_ok=True)
            raise
    Path(tmp.name).replace(path)


def parse_bool(value: str) -> bool | None:
    """Map true/false/yes/no to a bool, and "" or "keep" to None (leave as is)."""
    lowered = value.strip().lower()
    if lowered in {"", "keep"}:
        return None
    if lowered in {"true", "yes", "1", "on"}:
        return True
    if lowered in {"false", "no", "0", "off"}:
        return False
    msg = f"expected true/false or keep, got {value!r}"
    raise argparse.ArgumentTypeError(msg)


def parse_timeout(value: str) -> int | None:
    """Map a positive number of seconds to int, and "" or "keep" to None.

    Anything else is ignored with a warning, so a typo in the timeout never also blocks the
    auto-connect setting applied in the same call.
    """
    if value.strip().lower() in {"", "keep"}:
        return None
    try:
        seconds = int(value)
    except ValueError:
        seconds = 0
    if seconds < 1:
        logger.warning("Ignoring serial timeout %r: expected a whole number of seconds, at least 1.", value)
        return None
    return seconds


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    parser = argparse.ArgumentParser(description="Set rd-usb's auto-connect and serial timeout.")
    parser.add_argument("--data-dir", type=Path, required=True, help="rd-usb --data-dir")
    parser.add_argument("--auto-connect", type=parse_bool, default=None, help="true, false or keep")
    parser.add_argument("--serial-timeout", type=parse_timeout, default=None, help="seconds, or keep")
    args = parser.parse_args(argv)
    path = args.data_dir / "config.json"
    try:
        config = load(path)
    except ValueError:
        return 1
    updated = apply(config, auto_connect=args.auto_connect, serial_timeout=args.serial_timeout)
    if updated != config:
        save(path, updated)
    logger.info(
        "rd-usb start-up settings: auto_connect=%s, serial_timeout=%s.",
        updated.get("setup", {}).get("auto_connect", "no"),
        updated.get("serial_timeout", 10),
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
