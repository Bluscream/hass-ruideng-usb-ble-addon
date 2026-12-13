"""Tests for rd_usb_watchdog, which reconnects rd-usb after its RFCOMM link dropped."""

from __future__ import annotations

import argparse
import json
import sqlite3
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

import rd_usb_watchdog
from rd_usb_watchdog import Backoff, Watchdog, binding_ok, held_index, parse_meter, send_open

ROOT = Path(__file__).resolve().parent.parent
MAC = "00:16:A6:00:1C:E3"
CONFIG: dict[str, Any] = {
    "version": "UM34C Serial",
    "port": "/dev/rfcomm0",
    "name": "Meter",
    "rate": 2.0,
    "setup": {"auto_connect": "yes"},
}


def test_standalone_copy_is_identical() -> None:
    lib = ROOT / "rd_usb/rootfs/usr/lib/rd-usb/rd_usb_watchdog.py"
    assert (ROOT / "tools/rd-usb-watchdog.py").read_bytes() == lib.read_bytes()


def test_backoff_doubles_up_to_the_maximum_and_resets() -> None:
    backoff = Backoff(10, 300)
    assert [backoff.next() for _ in range(7)] == [10, 20, 40, 80, 160, 300, 300]
    backoff.reset()
    assert backoff.next() == 10


def test_held_index_only_for_bound_rfcomm_ports() -> None:
    assert held_index(CONFIG, {0: MAC}) == 0
    assert held_index(CONFIG, {1: MAC}) is None
    assert held_index({**CONFIG, "port": "/dev/ttyUSB0"}, {0: MAC}) is None


def test_binding_states() -> None:
    assert binding_ok(f"rfcomm0: {MAC} channel 1 clean", MAC)
    assert binding_ok(f"rfcomm0: {MAC.lower()} channel 1 connected [tty-attached]", MAC)
    assert not binding_ok(f"rfcomm0: {MAC} channel 1 closed", MAC)
    assert not binding_ok(f"rfcomm0: {MAC} channel 1 disconnecting [tty-attached]", MAC)
    assert not binding_ok("rfcomm0: 11:22:33:44:55:66 channel 1 clean", MAC)
    assert not binding_ok("", MAC)


def test_parse_meter() -> None:
    assert parse_meter("2=aa:bb:cc:dd:ee:ff") == (2, "AA:BB:CC:DD:EE:FF")
    with pytest.raises(argparse.ArgumentTypeError, match="N=MAC"):
        parse_meter("x=AA:BB:CC:DD:EE:FF")


def make_data_dir(tmp_path: Path, config: dict[str, Any], status: str) -> Path:
    (tmp_path / "config.json").write_text(json.dumps(config), encoding="utf-8")
    with closing(sqlite3.connect(tmp_path / "data.db")) as db:
        db.execute("CREATE TABLE status (status TEXT)")
        db.execute("INSERT INTO status VALUES (?)", (status,))
        db.commit()
    return tmp_path


class Recorder:
    """Replaces rfcomm, rebinding and the Socket.IO call with recordings."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, binding: str) -> None:  # noqa: D107 # see the class
        self.opens: list[dict[str, Any]] = []
        self.rebinds: list[tuple[int, str]] = []
        monkeypatch.setattr(rd_usb_watchdog, "rfcomm_show", lambda _index: binding)
        monkeypatch.setattr(rd_usb_watchdog, "send_open", lambda _url, settings: self.opens.append(settings))
        monkeypatch.setattr(Watchdog, "rebind", lambda _self, index, mac: self.rebinds.append((index, mac)))


def watchdog(data_dir: Path) -> Watchdog:
    return Watchdog("http://127.0.0.1:1/", data_dir, {0: MAC}, "rd-usb-rfcomm-bind", Backoff(10, 300))


def test_disconnected_with_closed_binding_rebinds_then_opens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, f"rfcomm0: {MAC} channel 1 closed")
    dog = watchdog(make_data_dir(tmp_path, CONFIG, "disconnected"))
    assert dog.round() == 10
    assert rec.rebinds == [(0, MAC)]
    assert rec.opens == [CONFIG]
    assert dog.round() == 20  # backs off while it stays disconnected


def test_clean_binding_is_not_rebound(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, f"rfcomm0: {MAC} channel 1 clean")
    watchdog(make_data_dir(tmp_path, CONFIG, "disconnected")).round()
    assert rec.rebinds == []
    assert len(rec.opens) == 1


def test_auto_connect_off_never_acts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, "")
    config = {**CONFIG, "setup": {"auto_connect": "no"}}
    assert watchdog(make_data_dir(tmp_path, config, "disconnected")).round() is None
    assert rec.opens == []
    assert rec.rebinds == []


def test_meter_of_another_instance_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, "")
    config = {**CONFIG, "port": "/dev/rfcomm3"}
    assert watchdog(make_data_dir(tmp_path, config, "disconnected")).round() is None
    assert rec.opens == []


@pytest.mark.parametrize("status", ["connected", "connecting", "disconnecting"])
def test_busy_or_connected_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    rec = Recorder(monkeypatch, f"rfcomm0: {MAC} channel 1 closed")
    assert watchdog(make_data_dir(tmp_path, CONFIG, status)).round() is None
    assert rec.opens == []
    assert rec.rebinds == []


def test_connected_resets_the_backoff(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    Recorder(monkeypatch, "")
    dog = watchdog(make_data_dir(tmp_path, CONFIG, "disconnected"))
    dog.round()
    dog.round()
    (tmp_path / "c").mkdir()
    dog.data_dir = make_data_dir(tmp_path / "c", CONFIG, "connected")
    dog.round()
    assert dog.backoff.current == 0


class FakeSocketIO(BaseHTTPRequestHandler):
    """Minimal Engine.IO v4 polling server that records the packets it receives."""

    received: ClassVar[list[str]] = []
    pending: ClassVar[list[str]] = []

    def log_message(self, *_args: object) -> None:  # noqa: D102 # silences the default logging
        pass

    def reply(self, body: str) -> None:
        """Send a 200 response with body."""
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: D102 # http.server hook
        assert self.path.startswith("/prefix/socket.io/?EIO=4&transport=polling")
        if "sid=" not in self.path:
            self.reply('0{"sid":"abc","upgrades":[],"pingInterval":25000,"pingTimeout":20000}')
            return
        self.reply("\x1e".join(FakeSocketIO.pending) or "6")
        FakeSocketIO.pending.clear()

    def do_POST(self) -> None:  # noqa: D102 # http.server hook
        assert "sid=abc" in self.path
        body = self.rfile.read(int(self.headers["Content-Length"])).decode("utf-8")
        FakeSocketIO.received.append(body)
        if body == "40":
            FakeSocketIO.pending.append('40{"sid":"ns"}')
        self.reply("ok")


def test_send_open_speaks_engine_io_polling() -> None:
    FakeSocketIO.received.clear()
    server = ThreadingHTTPServer(("127.0.0.1", 0), FakeSocketIO)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        send_open(f"http://127.0.0.1:{server.server_address[1]}/prefix/", CONFIG)
    finally:
        server.shutdown()
        server.server_close()
    assert FakeSocketIO.received[0] == "40"
    assert FakeSocketIO.received[1] == "42" + json.dumps(["open", CONFIG])
    assert FakeSocketIO.received[2] == "41"
