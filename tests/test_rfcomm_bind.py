"""Tests for rd-usb-rfcomm-bind, with stub rfcomm and mknod tools on PATH."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "rd_usb/rootfs/usr/bin/rd-usb-rfcomm-bind"

# Mimics bluez's rfcomm: state lives in $STATE/<index>; like the real tool it exits 0 even when
# the bind ioctl fails (FAIL_BIND=1), which is what the script must not trust.
RFCOMM_STUB = """#!/usr/bin/env bash
echo "rfcomm $*" >> "$STATE/calls"
case "$1" in
  show) [[ -f "$STATE/$2" ]] && echo "rfcomm$2: $(cat "$STATE/$2") channel 1 clean" ;;
  bind) [[ "${FAIL_BIND:-0}" == 1 ]] && echo "Can't create device: Operation not permitted" >&2 || echo "$3" > "$STATE/$2" ;;
  release) rm -f "$STATE/$2" ;;
esac
exit 0
"""
MKNOD_STUB = """#!/usr/bin/env bash
echo "mknod $*" >> "$STATE/calls"
touch "$1"
"""


def run(tmp_path: Path, *macs: str, fail_bind: bool = False) -> tuple[int, list[str], Path]:
    bin_dir, state, dev = tmp_path / "bin", tmp_path / "state", tmp_path / "dev"
    for directory in (bin_dir, state, dev):
        directory.mkdir(exist_ok=True)
    for name, body in (("rfcomm", RFCOMM_STUB), ("mknod", MKNOD_STUB)):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    env = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STATE": str(state),
        "RD_USB_DEV_DIR": str(dev),
        "FAIL_BIND": "1" if fail_bind else "0",
    }
    result = subprocess.run(["bash", str(SCRIPT), *macs], env=env, check=False)  # noqa: S603, S607 # fixed test command
    calls_file = state / "calls"
    calls = calls_file.read_text(encoding="utf-8").splitlines() if calls_file.exists() else []
    return result.returncode, calls, dev


def test_standalone_copy_is_identical() -> None:
    assert (ROOT / "tools/rd-usb-rfcomm-bind.sh").read_bytes() == SCRIPT.read_bytes()


def test_binds_each_mac_in_order_on_channel_1(tmp_path: Path) -> None:
    code, calls, dev = run(tmp_path, "00:16:a6:00:1c:e3", "AA:BB:CC:DD:EE:FF")
    assert code == 0
    assert "rfcomm bind 0 00:16:A6:00:1C:E3 1" in calls
    assert "rfcomm bind 1 AA:BB:CC:DD:EE:FF 1" in calls
    assert "mknod " + str(dev / "rfcomm0") + " c 216 0" in calls
    assert (dev / "rfcomm1").exists()


def test_existing_binding_is_released_and_bound_again(tmp_path: Path) -> None:
    # Regression: a kept binding could be stuck in "disconnecting [tty-attached]" across restarts.
    _, first_calls, _ = run(tmp_path, "00:16:A6:00:1C:E3")
    _, calls, _ = run(tmp_path, "00:16:A6:00:1C:E3")
    second_run = calls[len(first_calls) :]
    assert second_run == [
        "rfcomm show 0",
        "rfcomm release 0",
        "rfcomm show 0",
        "rfcomm bind 0 00:16:A6:00:1C:E3 1",
        "rfcomm show 0",
    ]


def seed(tmp_path: Path, index: int, mac: str) -> None:
    (tmp_path / "state").mkdir(parents=True, exist_ok=True)
    (tmp_path / "state" / str(index)).write_text(mac + "\n", encoding="utf-8")


def test_binding_owned_by_another_device_is_never_released(tmp_path: Path) -> None:
    seed(tmp_path, 0, "11:22:33:44:55:66")
    code, calls, _ = run(tmp_path, "00:16:A6:00:1C:E3", "AA:BB:CC:DD:EE:FF")
    assert code == 1
    assert "rfcomm release 0" not in calls
    assert not any(call.startswith("rfcomm bind 0") for call in calls)
    assert (tmp_path / "state/0").read_text(encoding="utf-8").strip() == "11:22:33:44:55:66"
    assert "rfcomm bind 1 AA:BB:CC:DD:EE:FF 1" in calls


def test_release_mode_leaves_foreign_bindings(tmp_path: Path) -> None:
    seed(tmp_path, 0, "11:22:33:44:55:66")
    seed(tmp_path, 1, "AA:BB:CC:DD:EE:FF")
    code, calls, _ = run(tmp_path, "--release", "00:16:A6:00:1C:E3", "aa:bb:cc:dd:ee:ff")
    assert code == 1
    assert "rfcomm release 0" not in calls
    assert "rfcomm release 1" in calls
    assert (tmp_path / "state/0").exists()


def test_bound_mode_lists_only_positions_bound_to_their_mac(tmp_path: Path) -> None:
    seed(tmp_path, 0, "11:22:33:44:55:66")
    seed(tmp_path, 2, "AA:BB:CC:DD:EE:FF")
    bin_dir = tmp_path / "bin"
    run(tmp_path)  # creates the stubs
    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}", "STATE": str(tmp_path / "state")}
    result = subprocess.run(  # noqa: S603 # fixed test command
        ["bash", str(SCRIPT), "--bound", "00:16:A6:00:1C:E3", "bad", "aa:bb:cc:dd:ee:ff"],  # noqa: S607
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout.splitlines() == ["2 AA:BB:CC:DD:EE:FF"]


def test_rebind_binds_a_single_position(tmp_path: Path) -> None:
    seed(tmp_path, 1, "AA:BB:CC:DD:EE:FF")
    code, calls, _ = run(tmp_path, "--rebind", "1", "aa:bb:cc:dd:ee:ff")
    assert code == 0
    assert "rfcomm release 1" in calls
    assert "rfcomm bind 1 AA:BB:CC:DD:EE:FF 1" in calls
    assert not any(" 0" in call for call in calls)


def test_rebind_refuses_a_foreign_binding_and_bad_usage(tmp_path: Path) -> None:
    seed(tmp_path, 0, "11:22:33:44:55:66")
    code, calls, _ = run(tmp_path, "--rebind", "0", "AA:BB:CC:DD:EE:FF")
    assert code == 1
    assert "rfcomm release 0" not in calls
    assert run(tmp_path, "--rebind", "x", "AA:BB:CC:DD:EE:FF")[0] == 2


def test_release_mode_releases_each_position(tmp_path: Path) -> None:
    run(tmp_path, "00:16:A6:00:1C:E3", "AA:BB:CC:DD:EE:FF")
    code, calls, _ = run(tmp_path, "--release", "00:16:A6:00:1C:E3", "AA:BB:CC:DD:EE:FF")
    assert code == 0
    assert "rfcomm release 0" in calls
    assert "rfcomm release 1" in calls
    assert not (tmp_path / "state/0").exists()
    assert not (tmp_path / "state/1").exists()


def test_script_never_opens_the_node() -> None:
    # Opening /dev/rfcommN connects to the meter and would hold its only RFCOMM link.
    text = SCRIPT.read_text(encoding="utf-8")
    for opener in ("cat ", "exec ", '< "${device}', "stty", '> "${device}'):
        assert opener not in text


def test_failed_bind_is_detected_although_rfcomm_exits_zero(tmp_path: Path) -> None:
    # Regression guard: rfcomm reports EPERM (no CAP_NET_ADMIN) on stderr but exits 0.
    code, _, dev = run(tmp_path, "00:16:A6:00:1C:E3", fail_bind=True)
    assert code == 1
    assert not (dev / "rfcomm0").exists()


def test_invalid_mac_is_skipped_but_keeps_its_index(tmp_path: Path) -> None:
    code, calls, _ = run(tmp_path, "not-a-mac", "AA:BB:CC:DD:EE:FF")
    assert code == 1
    assert "rfcomm bind 1 AA:BB:CC:DD:EE:FF 1" in calls
    assert not any(call.startswith("rfcomm bind 0") for call in calls)
