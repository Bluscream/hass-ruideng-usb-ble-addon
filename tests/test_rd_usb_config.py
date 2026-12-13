"""Tests for rd_usb_config, which sets rd-usb's auto-connect and serial timeout before start."""

from __future__ import annotations

import argparse
import json
from typing import TYPE_CHECKING, Any

import pytest

from rd_usb_config import apply, main, missing_for_connect, parse_bool, parse_timeout, save

if TYPE_CHECKING:
    from pathlib import Path

NAS_CONFIG: dict[str, Any] = {
    "version": "UM34C-Serial",
    "port": "/run/rd-usb/rfcomm0",
    "name": "My measurement",
    "rate": 2.0,
    "setup": {"theme": "midnight", "auto_connect": "yes", "timeout": "60"},
}


def test_auto_connect_off_keeps_every_other_setting() -> None:
    updated = apply(NAS_CONFIG, auto_connect=False, serial_timeout=None)
    assert updated["setup"] == {"theme": "midnight", "auto_connect": "no", "timeout": "60"}
    assert {k: v for k, v in updated.items() if k != "setup"} == {k: v for k, v in NAS_CONFIG.items() if k != "setup"}
    assert NAS_CONFIG["setup"]["auto_connect"] == "yes"  # input not mutated


def test_none_leaves_settings_alone() -> None:
    assert apply(NAS_CONFIG, auto_connect=None, serial_timeout=None) == NAS_CONFIG


def test_serial_timeout_and_missing_setup() -> None:
    config = {k: v for k, v in NAS_CONFIG.items() if k != "setup"}
    assert apply(config, auto_connect=True, serial_timeout=20) == {
        **config,
        "setup": {"auto_connect": "yes"},
        "serial_timeout": 20,
    }


def test_missing_for_connect() -> None:
    assert missing_for_connect(NAS_CONFIG) == []
    assert missing_for_connect({}) == ["version", "name", "rate"]
    assert missing_for_connect({**NAS_CONFIG, "port": ""}) == ["port"]
    # Bluetooth modes: rd-usb handles a missing address itself (logs, stays idle).
    assert missing_for_connect({"version": "UM34C", "name": "x", "rate": 1.0}) == []


def test_live_ha_regression_auto_connect_without_a_saved_meter(tmp_path: Path) -> None:
    # Live on HAOS (0.1.1): autoconnect=true with an empty data dir made rd-usb crash at start in
    # on_open with KeyError: 'version'. Auto-connect must stay off until a meter is saved.
    assert main(["--data-dir", str(tmp_path), "--auto-connect", "true"]) == 0
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8")) == {"setup": {"auto_connect": "no"}}


def test_saved_auto_connect_is_turned_off_when_the_meter_is_incomplete(tmp_path: Path) -> None:
    # "keep" (Unraid with RD_AUTOCONNECT empty) must not leave a crashing "yes" in place either.
    broken = {"setup": {"auto_connect": "yes", "theme": "dark"}, "port": "/dev/rfcomm0"}
    (tmp_path / "config.json").write_text(json.dumps(broken), encoding="utf-8")
    assert main(["--data-dir", str(tmp_path), "--auto-connect", "keep"]) == 0
    written = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert written["setup"] == {"auto_connect": "no", "theme": "dark"}


def test_auto_connect_on_once_a_meter_is_saved(tmp_path: Path) -> None:
    off = {**NAS_CONFIG, "setup": {"auto_connect": "no"}}
    (tmp_path / "config.json").write_text(json.dumps(off), encoding="utf-8")
    assert main(["--data-dir", str(tmp_path), "--auto-connect", "true"]) == 0
    assert json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))["setup"]["auto_connect"] == "yes"


@pytest.mark.parametrize(("value", "expected"), [("", None), ("keep", None), ("true", True), ("NO", False)])
def test_parse_bool(value: str, *, expected: bool | None) -> None:
    assert parse_bool(value) is expected


def test_parse_rejects_nonsense() -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        parse_bool("maybe")
    assert parse_timeout("keep") is None
    assert parse_timeout("20") == 20


@pytest.mark.parametrize("value", ["0", "twenty", "-3"])
def test_bad_serial_timeout_does_not_block_auto_connect(tmp_path: Path, value: str) -> None:
    (tmp_path / "config.json").write_text(json.dumps({**NAS_CONFIG, "setup": {}}), encoding="utf-8")
    assert main(["--data-dir", str(tmp_path), "--auto-connect", "true", "--serial-timeout", value]) == 0
    written = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert written["setup"]["auto_connect"] == "yes"
    assert "serial_timeout" not in written


def test_save_keeps_the_file_mode(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o644)
    save(path, {"a": 1})
    assert path.stat().st_mode & 0o777 == 0o644


def test_main_writes_config_json(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(json.dumps(NAS_CONFIG), encoding="utf-8")
    assert main(["--data-dir", str(tmp_path), "--auto-connect", "false", "--serial-timeout", "20"]) == 0
    written = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert written["setup"]["auto_connect"] == "no"
    assert written["serial_timeout"] == 20
    assert written["port"] == "/run/rd-usb/rfcomm0"


def test_main_keeps_a_broken_file_untouched(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text("{broken", encoding="utf-8")
    assert main(["--data-dir", str(tmp_path), "--auto-connect", "false"]) == 1
    assert (tmp_path / "config.json").read_text(encoding="utf-8") == "{broken"


def test_save_removes_its_temp_file_when_dump_fails(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text("{}", encoding="utf-8")
    with pytest.raises(TypeError):
        save(tmp_path / "config.json", {"bad": object()})
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.json"]
    assert (tmp_path / "config.json").read_text(encoding="utf-8") == "{}"


def test_main_creates_missing_config(tmp_path: Path) -> None:
    assert main(["--data-dir", str(tmp_path / "new"), "--auto-connect", "false"]) == 0
    assert json.loads((tmp_path / "new/config.json").read_text(encoding="utf-8")) == {"setup": {"auto_connect": "no"}}
