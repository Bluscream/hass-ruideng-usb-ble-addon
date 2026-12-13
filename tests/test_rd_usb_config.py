"""Tests for rd_usb_config, which sets rd-usb's auto-connect and serial timeout before start."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from rd_usb_config import apply, main, parse_bool, parse_timeout, save

ROOT = Path(__file__).resolve().parent.parent
NAS_CONFIG: dict[str, Any] = {
    "version": "UM34C-Serial",
    "port": "/dev/rfcomm0",
    "rate": 2.0,
    "setup": {"theme": "midnight", "auto_connect": "yes", "timeout": "60"},
}


def test_standalone_copy_is_identical() -> None:
    lib = ROOT / "rd_usb/rootfs/usr/lib/rd-usb/rd_usb_config.py"
    assert (ROOT / "tools/rd-usb-config.py").read_bytes() == lib.read_bytes()


def test_auto_connect_off_keeps_every_other_setting() -> None:
    updated = apply(NAS_CONFIG, auto_connect=False, serial_timeout=None)
    assert updated["setup"] == {"theme": "midnight", "auto_connect": "no", "timeout": "60"}
    assert {k: v for k, v in updated.items() if k != "setup"} == {k: v for k, v in NAS_CONFIG.items() if k != "setup"}
    assert NAS_CONFIG["setup"]["auto_connect"] == "yes"  # input not mutated


def test_none_leaves_settings_alone() -> None:
    assert apply(NAS_CONFIG, auto_connect=None, serial_timeout=None) == NAS_CONFIG


def test_serial_timeout_and_missing_setup() -> None:
    assert apply({}, auto_connect=True, serial_timeout=20) == {"setup": {"auto_connect": "yes"}, "serial_timeout": 20}


@pytest.mark.parametrize(("value", "expected"), [("", None), ("keep", None), ("true", True), ("NO", False)])
def test_parse_bool(value: str, *, expected: bool | None) -> None:
    assert parse_bool(value) is expected


def test_parse_rejects_nonsense() -> None:
    with pytest.raises(argparse.ArgumentTypeError):
        parse_bool("maybe")
    with pytest.raises(argparse.ArgumentTypeError):
        parse_timeout("0")
    assert parse_timeout("keep") is None


def test_main_writes_config_json(tmp_path: Path) -> None:
    (tmp_path / "config.json").write_text(json.dumps(NAS_CONFIG), encoding="utf-8")
    assert main(["--data-dir", str(tmp_path), "--auto-connect", "false", "--serial-timeout", "20"]) == 0
    written = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert written["setup"]["auto_connect"] == "no"
    assert written["serial_timeout"] == 20
    assert written["port"] == "/dev/rfcomm0"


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
