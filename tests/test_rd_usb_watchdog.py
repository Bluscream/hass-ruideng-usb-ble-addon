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


class FakeRdUsb:
    """rd-usb's data dir: config.json plus the status and logs tables, written as rd-usb does."""

    def __init__(self, path: Path, config: dict[str, Any] = CONFIG) -> None:  # noqa: D107 # see the class
        self.path = path
        (path / "config.json").write_text(json.dumps(config), encoding="utf-8")
        with closing(sqlite3.connect(path / "data.db")) as db:
            db.execute("CREATE TABLE status (status TEXT)")
            db.execute("INSERT INTO status VALUES ('disconnected')")
            db.execute("CREATE TABLE logs (id INTEGER PRIMARY KEY, message TEXT)")
            db.commit()

    def emit(self, status: str | None = None, *messages: str) -> None:
        """Log messages like Daemon.log and set the status like Daemon.emit."""
        with closing(sqlite3.connect(self.path / "data.db")) as db:
            for message in messages:
                db.execute("INSERT INTO logs (message) VALUES (?)", (f"2026-12-13 12:00:00 - {message}\n",))
            if status is not None:
                db.execute("UPDATE status SET status = ?", (status,))
            db.commit()

    def connect(self) -> None:
        """Simulate a successful open: Connecting, Connected (rd-usb never stores the "connecting" status)."""
        self.emit(None, "Connecting")
        self.emit("connected", "Connected")

    def drop(self) -> None:
        """Simulate a lost link: the read loop fails: traceback, then only Disconnected."""
        self.emit(None, "operation failed, retrying 1 of 10")
        self.emit("disconnected", "Disconnected")

    def close(self) -> None:
        """on_close (Disconnect button or the integration's handover): Daemon.stop logs Disconnecting."""
        self.emit("disconnecting", "Disconnecting")
        self.emit("disconnected", "Disconnected")


class Recorder:
    """Replaces rfcomm, rebinding and the Socket.IO call with recordings."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, binding: str) -> None:  # noqa: D107 # see the class
        self.opens: list[dict[str, Any]] = []
        self.rebinds: list[tuple[int, str]] = []
        monkeypatch.setattr(rd_usb_watchdog, "rfcomm_show", lambda _index: binding)
        monkeypatch.setattr(rd_usb_watchdog, "send_open", lambda _url, settings: self.opens.append(settings))
        monkeypatch.setattr(Watchdog, "rebind", lambda _self, index, mac: self.rebinds.append((index, mac)))


def started(tmp_path: Path, config: dict[str, Any] = CONFIG) -> tuple[FakeRdUsb, Watchdog]:
    """rd-usb with an older run in its log, then the watchdog's first round."""
    rd = FakeRdUsb(tmp_path, config)
    rd.connect()
    rd.drop()  # an earlier run's drop must not arm a fresh watchdog
    dog = Watchdog("http://127.0.0.1:1/", tmp_path, {0: MAC}, "rd-usb-rfcomm-bind", Backoff(10, 300), settle=0)
    dog.sleep = lambda _seconds: None
    assert dog.round() is None
    return rd, dog


def test_nas_handover_regression_closed_rfcomm_same_second(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Live on the NAS (b6e8006): the integration's close logged "Disconnecting" and "Disconnected"
    # in one second, rfcomm0 showed "closed", and the watchdog rebound it and reconnected.
    rec = Recorder(monkeypatch, f"rfcomm0: {MAC} channel 1 closed")
    rd, dog = started(tmp_path)
    rd.connect()
    assert dog.round() is None
    rd.emit("disconnecting", "Disconnecting")
    rd.emit("disconnected", "Disconnected")
    for _ in range(3):
        assert dog.round() is None
    assert rec.rebinds == []
    assert rec.opens == []


def test_close_landing_during_the_settle_period_is_honoured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The first read sees what looks like a drop; the integration's close lands while settling.
    rec = Recorder(monkeypatch, f"rfcomm0: {MAC} channel 1 closed")
    rd, dog = started(tmp_path)
    rd.connect()
    assert dog.round() is None
    rd.drop()
    settled: list[float] = []

    def close_lands(seconds: float) -> None:
        settled.append(seconds)
        rd.emit(None, "Disconnecting", "Disconnected")

    dog.sleep = close_lands
    assert dog.round() is None
    assert settled == [0]
    assert rec.rebinds == []
    assert rec.opens == []


def test_disconnecting_after_the_last_connected_is_deliberate() -> None:
    rows = [(1, "t - Connecting\n"), (2, "t - Connected\n"), (3, "t - null\n"), (4, "t - Disconnecting\n")]
    assert rd_usb_watchdog.parse_log(rows).closed_on_purpose
    rows += [(5, "t - Connecting\n"), (6, "t - Connected\n"), (7, "t - Disconnected\n")]
    history = rd_usb_watchdog.parse_log(rows)
    assert history == rd_usb_watchdog.History(6, closed_on_purpose=False, in_progress=False)


def test_error_drop_reconnects_and_backs_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, f"rfcomm0: {MAC} channel 1 closed")
    rd, dog = started(tmp_path)
    rd.connect()
    assert dog.round() is None
    rd.drop()
    assert dog.round() == 10
    assert rec.rebinds == [(0, MAC)]
    assert rec.opens == [CONFIG]
    rd.emit(None, "Connecting")  # rd-usb is retrying the open: leave it alone
    assert dog.round() is None
    rd.emit("disconnected", "Disconnected")  # the reconnect failed too: keep trying
    assert dog.round() == 20


def test_drop_between_two_rounds_still_arms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, f"rfcomm0: {MAC} channel 1 clean")
    rd, dog = started(tmp_path)
    rd.connect()
    rd.drop()
    assert dog.round() == 10
    assert rec.rebinds == []
    assert len(rec.opens) == 1


def test_bridged_port_reconnects_without_rfcomm_or_rebinding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The add-on's rd-usb-rfcomm-bridge ports: no kernel binding to read or rebind.
    rec = Recorder(monkeypatch, "")
    monkeypatch.setattr(rd_usb_watchdog, "rfcomm_show", lambda _index: pytest.fail("rfcomm show on a bridged port"))
    bridged = {**CONFIG, "port": "/run/rd-usb/rfcomm0"}
    rd = FakeRdUsb(tmp_path, bridged)
    dog = Watchdog("http://127.0.0.1:1/", tmp_path, {0: MAC}, None, Backoff(10, 300), dev_dir="/run/rd-usb", settle=0)
    dog.sleep = lambda _seconds: None
    assert dog.round() is None
    rd.connect()
    assert dog.round() is None
    rd.drop()
    assert dog.round() == 10
    assert rec.rebinds == []
    assert rec.opens == [bridged]
    # A deliberate close of the bridged port is honoured the same way.
    rd.connect()
    assert dog.round() is None
    rd.close()
    assert dog.round() is None
    assert len(rec.opens) == 1


@pytest.mark.parametrize("seen_connected", [True, False])
def test_deliberate_close_never_reconnects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, seen_connected: bool
) -> None:
    # Covers the Disconnect button and the integration's "close" handover: both run on_close.
    rec = Recorder(monkeypatch, f"rfcomm0: {MAC} channel 1 closed")
    rd, dog = started(tmp_path)
    rd.connect()
    if seen_connected:
        assert dog.round() is None
    rd.close()
    for _ in range(3):
        assert dog.round() is None
    assert rec.opens == []
    assert rec.rebinds == []
    assert not dog.armed


def test_close_during_a_reconnect_attempt_disarms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, "")
    rd, dog = started(tmp_path)
    rd.connect()
    rd.drop()
    assert dog.round() == 10
    # Exactly what rd-usb 1.24.2 logs for Disconnect while it retries a connect (verified live):
    # Daemon.retry returns None once stopped, so a bogus "Connected" follows "Disconnecting".
    rd.emit(None, "Connecting", "operation failed, retrying indefinitely", "Disconnecting")
    rd.emit("connected", "Connected")
    assert dog.round() is None
    rd.emit("disconnected", "Disconnected")
    for _ in range(3):
        assert dog.round() is None
    assert len(rec.opens) == 1
    assert not dog.armed


def test_new_connection_after_a_close_rearms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, "")
    rd, dog = started(tmp_path)
    rd.connect()
    rd.close()
    assert dog.round() is None
    rd.connect()  # someone pressed Connect again
    assert dog.round() is None
    assert dog.backoff.current == 0
    rd.drop()
    assert dog.round() == 10
    assert len(rec.opens) == 1


def test_auto_connect_off_never_acts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, "")
    rd, dog = started(tmp_path, {**CONFIG, "setup": {"auto_connect": "no"}})
    rd.connect()
    rd.drop()
    assert dog.round() is None
    assert rec.opens == []
    assert rec.rebinds == []


def test_meter_of_another_instance_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch, "")
    rd, dog = started(tmp_path, {**CONFIG, "port": "/dev/rfcomm3"})
    rd.connect()
    rd.drop()
    assert dog.round() is None
    assert rec.opens == []


@pytest.mark.parametrize("status", ["connected", "connecting", "disconnecting"])
def test_busy_or_connected_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    rec = Recorder(monkeypatch, f"rfcomm0: {MAC} channel 1 closed")
    rd, dog = started(tmp_path)
    rd.connect()
    rd.emit(status)
    assert dog.round() is None
    assert rec.opens == []
    assert rec.rebinds == []


def test_history_without_a_database(tmp_path: Path) -> None:
    assert rd_usb_watchdog.read_history(tmp_path) == rd_usb_watchdog.History()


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
