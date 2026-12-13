"""Tests for rd_usb_watchdog, which reconnects rd-usb after its RFCOMM link dropped."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, ClassVar

import pytest

import rd_usb_watchdog
from rd_usb_watchdog import Backoff, Session, Watchdog, held_index, open_settings, send_open

if TYPE_CHECKING:
    from pathlib import Path

MAC = "00:16:A6:00:1C:E3"
PORT = "/run/rd-usb/rfcomm0"
# As rd-usb stores it: the setup form's value is "UM34C-Serial".
CONFIG: dict[str, Any] = {
    "version": "UM34C-Serial",
    "port": PORT,
    "name": "Meter",
    "rate": 2.0,
    "secret_key": "not for the wire",
    "setup": {"auto_connect": "yes"},
}
READING = json.dumps({"voltage": 5.4, "current": 0.092})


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

    def connect(self, *, readings: int = 1) -> None:
        """Log a successful open: Connecting, Connected, then readings (Daemon.run logs each)."""
        self.emit(None, "Connecting")
        self.emit("connected", "Connected", *([READING] * readings))

    def drop(self) -> None:
        """Log a lost link: failed reads, then only Disconnected."""
        self.emit(None, "operation failed, retrying 1 of 10")
        self.emit("disconnected", "Disconnected")

    def close(self) -> None:
        """on_close (Disconnect button or the integration's handover): Daemon.stop logs Disconnecting."""
        self.emit("disconnecting", "Disconnecting")
        self.emit("disconnected", "Disconnected")

    def clear_log(self) -> None:
        """Storage.clear_log, run on every GET of rd-usb's index page (healthcheck, probes)."""
        with closing(sqlite3.connect(self.path / "data.db")) as db:
            db.execute("DELETE FROM logs WHERE id NOT IN (SELECT id FROM logs ORDER BY id DESC LIMIT 250)")
            db.commit()


class Recorder:
    """Replaces the Socket.IO call with a recording."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: D107 # see the class
        self.opens: list[dict[str, Any]] = []
        monkeypatch.setattr(rd_usb_watchdog, "send_open", lambda _url, settings: self.opens.append(settings))


def started(tmp_path: Path, config: dict[str, Any] = CONFIG) -> tuple[FakeRdUsb, Watchdog]:
    """rd-usb with an older run in its log, then the watchdog's first round (which only primes)."""
    rd = FakeRdUsb(tmp_path, config)
    rd.connect()
    rd.drop()  # an earlier run's drop must not arm a fresh watchdog
    dog = Watchdog("http://127.0.0.1:1/", tmp_path, {0: MAC}, Backoff(10, 300), settle=0)
    dog.sleep = lambda _seconds: None
    assert dog.round() is None
    return rd, dog


def test_held_index_only_for_served_ports() -> None:
    assert held_index(CONFIG, {0: MAC}, "/run/rd-usb") == 0
    assert held_index({**CONFIG, "port": "/run/rd-usb/rfcomm1"}, {0: MAC}, "/run/rd-usb") is None
    assert held_index({**CONFIG, "port": "/dev/rfcomm0"}, {0: MAC}, "/run/rd-usb") is None


def test_open_sends_only_the_meter_settings() -> None:
    assert open_settings(CONFIG) == {k: CONFIG[k] for k in ("version", "port", "name", "rate")}


def test_audit_b1_handover_is_honoured_after_the_log_is_trimmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Audit B1: rd-usb logs every reading and the healthcheck's index GET trims the log to 250
    # rows, so after a few minutes the session's Connecting/Connected rows are gone. A deliberate
    # close must still be honoured then.
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path)
    rd.connect()
    assert dog.round() is None
    for _ in range(4):  # ~5 minutes of 1 s readings, trimmed every 30 s
        rd.emit(None, *([READING] * 300))
        rd.clear_log()
        assert dog.round() is None
    rd.close()
    rd.clear_log()
    for _ in range(3):
        assert dog.round() is None
    assert rec.opens == []


def test_drop_after_the_log_is_trimmed_still_reconnects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path)
    rd.connect()
    assert dog.round() is None
    rd.emit(None, *([READING] * 600))
    rd.clear_log()
    assert dog.round() is None
    rd.drop()
    assert dog.round() == 10
    assert rec.opens == [open_settings(CONFIG)]


def test_close_in_the_same_second_as_the_status_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Live on the NAS (b6e8006): the integration's close logged both rows in one second.
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path)
    rd.connect()
    assert dog.round() is None
    rd.emit("disconnecting", "Disconnecting")
    rd.emit("disconnected", "Disconnected")
    for _ in range(3):
        assert dog.round() is None
    assert rec.opens == []


def test_close_landing_during_the_settle_period_is_honoured(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path)
    rd.connect()
    assert dog.round() is None
    rd.drop()
    settled: list[float] = []

    def close_lands(seconds: float) -> None:
        settled.append(seconds)
        rd.emit(None, "Disconnecting")

    dog.sleep = close_lands
    assert dog.round() is None
    assert settled == [0]
    assert rec.opens == []


def test_drop_reconnects_and_backs_off_until_readings_arrive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path)
    rd.connect()
    assert dog.round() is None
    rd.drop()
    assert dog.round() == 10
    rd.emit(None, "Connecting")  # rd-usb is trying: leave it alone
    assert dog.round() is None
    rd.emit("disconnected", "Disconnected")
    assert dog.round() == 20
    rd.connect()  # readings again: the backoff starts over
    assert dog.round() is None
    rd.drop()
    assert dog.round() == 10
    assert len(rec.opens) == 3


def test_audit_s1_connected_without_readings_does_not_reset_the_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Audit S1: on a bridged pty rd-usb logs "Connected" when the port opens, before the meter
    # answers. Only a real reading counts as connected.
    Recorder(monkeypatch)
    rd, dog = started(tmp_path)
    rd.connect()
    rd.drop()
    assert dog.round() == 10
    for expected in (20, 40, 80):
        rd.emit(None, "Connecting")
        rd.emit("connected", "Connected", "null")
        rd.drop()
        assert dog.round() == expected


def test_audit_s2_failed_start_up_auto_connect_is_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Audit S2: rd-usb's auto-connect at start failed (meter off), so no "Connected" was ever
    # logged; the watchdog must still take over.
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path)
    rd.emit(None, "Connecting", "operation failed, retrying 1 of 10")
    assert dog.round() is None
    rd.emit("disconnected", "Disconnected")
    assert dog.round() == 10
    assert len(rec.opens) == 1


@pytest.mark.parametrize("seen_connected", [True, False])
def test_deliberate_close_never_reconnects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, seen_connected: bool
) -> None:
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path)
    rd.connect()
    if seen_connected:
        assert dog.round() is None
    rd.close()
    for _ in range(3):
        assert dog.round() is None
    assert rec.opens == []


def test_new_connection_after_a_close_rearms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path)
    rd.connect()
    rd.close()
    assert dog.round() is None
    rd.connect()  # someone pressed Connect
    rd.drop()
    assert dog.round() == 10
    assert len(rec.opens) == 1


def test_auto_connect_off_never_acts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path, {**CONFIG, "setup": {"auto_connect": "no"}})
    rd.connect()
    rd.drop()
    assert dog.round() is None
    assert rec.opens == []


def test_meter_of_another_instance_is_left_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rec = Recorder(monkeypatch)
    rd, dog = started(tmp_path, {**CONFIG, "port": "/dev/ttyUSB0"})
    rd.connect()
    rd.drop()
    assert dog.round() is None
    assert rec.opens == []


def test_without_a_database_the_watchdog_primes_at_zero(tmp_path: Path) -> None:
    dog = Watchdog("http://127.0.0.1:1/", tmp_path, {0: MAC}, Backoff(10, 300), settle=0)
    dog.track()
    assert dog.last_id == 0
    assert dog.session == Session()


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
