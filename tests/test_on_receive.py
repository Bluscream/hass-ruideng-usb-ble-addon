"""Tests for the rd-usb-on-receive hook script."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parent.parent / "rd_usb/rootfs/usr/bin/rd-usb-on-receive"


def run_hook(tmp_path: Path, command: str) -> tuple[Path, str]:
    payload = tmp_path / "on-receive-payload-1.json"
    payload.write_text("[]", encoding="utf-8")
    out = tmp_path / "out.txt"
    env = {
        "PATH": os.environ["PATH"],
        "OUT": str(out),
        "RD_USB_MQTT_ENABLED": "false",
        "RD_USB_MQTT_USERNAME": "addons",
        "RD_USB_MQTT_PASSWORD": "secret",
        "RD_USB_CUSTOM_COMMAND": command,
    }
    subprocess.run(["bash", str(HOOK), str(payload)], env=env, check=True)  # noqa: S603, S607 # fixed test command
    return payload, out.read_text(encoding="utf-8")


def test_command_line_gets_payload_as_first_argument(tmp_path: Path) -> None:
    payload, out = run_hook(tmp_path, 'printf "%s|%s" "$1" "$RD_USB_PAYLOAD" > "$OUT"')
    assert out == f"{payload}|{payload}"


def test_trailing_comment_does_not_swallow_the_payload(tmp_path: Path) -> None:
    # Regression: the hook used to append "$1" after the user's text, inside the comment.
    payload, out = run_hook(tmp_path, 'printf "%s" "$1" > "$OUT"  # log the readings')
    assert out == str(payload)


def test_bare_executable_gets_payload_as_its_argument(tmp_path: Path) -> None:
    script = tmp_path / "hook.sh"
    script.write_text('#!/usr/bin/env bash\nprintf "%s" "$1" > "$OUT"\n', encoding="utf-8")
    script.chmod(0o755)
    payload, out = run_hook(tmp_path, str(script))
    assert out == str(payload)


def test_non_executable_script_runs_with_bash(tmp_path: Path) -> None:
    # Regression (audit R2): a script without the exec bit used to be run as a command line.
    script = tmp_path / "hook.sh"
    script.write_text('printf "%s" "$1" > "$OUT"\n', encoding="utf-8")
    script.chmod(0o644)
    payload, out = run_hook(tmp_path, str(script))
    assert out == str(payload)


def test_user_command_never_sees_broker_credentials(tmp_path: Path) -> None:
    _, out = run_hook(
        tmp_path, 'printf "%s|%s" "${RD_USB_MQTT_USERNAME-unset}" "${RD_USB_MQTT_PASSWORD-unset}" > "$OUT"'
    )
    assert out == "unset|unset"


@pytest.mark.parametrize("command", ['printf x > "$OUT"', 'printf x > "$OUT"; exit 3'])
def test_payload_file_is_always_deleted(tmp_path: Path, command: str) -> None:
    payload = tmp_path / "on-receive-payload-1.json"
    payload.write_text("[]", encoding="utf-8")
    env = {"PATH": os.environ["PATH"], "OUT": str(tmp_path / "o"), "RD_USB_CUSTOM_COMMAND": command}
    subprocess.run(["bash", str(HOOK), str(payload)], env=env, check=False)  # noqa: S603, S607 # fixed test command
    assert not payload.exists()
