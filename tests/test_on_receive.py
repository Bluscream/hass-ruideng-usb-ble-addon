"""Tests for the rd-usb-on-receive hook script."""

from __future__ import annotations

import fcntl
import os
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "rd_usb/rootfs/usr/bin/rd-usb-on-receive"


def run_hook(tmp_path: Path, command: str, **extra: str) -> tuple[int, Path, str]:
    payload = tmp_path / "on-receive-payload-1.json"
    payload.write_text("[]", encoding="utf-8")
    out = tmp_path / "out.txt"
    env = {
        "PATH": os.environ["PATH"],
        "OUT": str(out),
        "RD_USB_MQTT_ENABLED": "false",
        "RD_USB_HOOK_LOCK": str(tmp_path / "hook.lock"),
        "RD_USB_CUSTOM_COMMAND": command,
        **extra,
    }
    result = subprocess.run(["bash", str(HOOK), str(payload)], env=env, check=False)  # noqa: S603, S607 # fixed test command
    return result.returncode, payload, out.read_text(encoding="utf-8") if out.exists() else ""


def test_command_line_gets_payload_as_first_argument(tmp_path: Path) -> None:
    status, payload, out = run_hook(tmp_path, 'printf "%s|%s" "$1" "$RD_USB_PAYLOAD" > "$OUT"')
    assert status == 0
    assert out == f"{payload}|{payload}"


def test_trailing_comment_does_not_swallow_the_payload(tmp_path: Path) -> None:
    # Regression: the hook used to append "$1" after the user's text, inside the comment.
    status, payload, out = run_hook(tmp_path, 'printf "%s" "$1" > "$OUT"  # log the readings')
    assert status == 0
    assert out == str(payload)


def test_bare_executable_gets_payload_as_its_argument(tmp_path: Path) -> None:
    script = tmp_path / "hook.sh"
    script.write_text('#!/usr/bin/env bash\nprintf "%s" "$1" > "$OUT"\n', encoding="utf-8")
    script.chmod(0o755)
    status, payload, out = run_hook(tmp_path, str(script))
    assert status == 0
    assert out == str(payload)


def test_non_executable_script_runs_with_bash(tmp_path: Path) -> None:
    # Regression (audit R2): a script without the exec bit used to be run as a command line.
    script = tmp_path / "hook.sh"
    script.write_text('printf "%s" "$1" > "$OUT"\n', encoding="utf-8")
    script.chmod(0o644)
    status, payload, out = run_hook(tmp_path, str(script))
    assert status == 0
    assert out == str(payload)


@pytest.mark.parametrize(("command", "expected"), [('printf x > "$OUT"', 0), ('printf x > "$OUT"; exit 3', 3)])
def test_payload_file_is_always_deleted_and_the_status_passed_on(tmp_path: Path, command: str, expected: int) -> None:
    status, payload, out = run_hook(tmp_path, command)
    assert status == expected
    assert out == "x"
    assert not payload.exists()


def test_hung_command_is_stopped_by_the_time_limit(tmp_path: Path) -> None:
    # Audit S7: rd-usb starts the hook without waiting, so a hung command used to pile up.
    status, payload, _ = run_hook(tmp_path, "sleep 30", RD_USB_COMMAND_TIMEOUT="1")
    assert status == 124  # timeout(1)'s exit status
    assert not payload.exists()


def test_overlapping_call_is_skipped(tmp_path: Path) -> None:
    with (tmp_path / "hook.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        status, payload, out = run_hook(tmp_path, 'printf x > "$OUT"')
    assert status == 0
    assert out == ""
    assert not payload.exists()
