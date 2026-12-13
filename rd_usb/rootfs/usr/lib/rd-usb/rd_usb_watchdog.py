#!/usr/bin/env python3
"""Reconnect rd-usb to its meter after the RFCOMM link dropped.

When a UM meter's RFCOMM link drops (rd-usb logs "device reports readiness to read but returned no
data", ``rfcomm show`` reports "closed"), rd-usb retries for a while, then gives up and stays
disconnected although the meter is back. rd-usb only connects at start (``auto_connect``) or on a
Socket.IO ``open`` event, which is what its Connect button sends. This watchdog sends that event,
with the settings rd-usb stored in config.json, exactly as rd-usb's own auto-connect does.

It acts only when all of these hold, checked on every round:

- rd-usb's own "Connect automatically" (``setup.auto_connect`` in config.json) is ``yes``, so a
  deployment that leaves the meter to another consumer is never fought;
- the stored port is a ``<dev-dir>/rfcommN`` this instance bound or bridged (``--meter N=MAC``);
- rd-usb's status (its sqlite ``status`` table) is ``disconnected``;
- the watchdog is armed: it has seen rd-usb connect while it was running, and the connection then
  ended without a deliberate close.

rd-usb tells the two endings apart in its log (the sqlite ``logs`` table): a deliberate close
(its Disconnect button, or the Socket.IO ``close`` the integration sends for a handover) goes
through ``Daemon.stop``, which logs ``Disconnecting`` before ``Disconnected``. A dropped link ends
the read loop with an exception and logs only ``Disconnected``. So after rd-usb's latest
``Connected`` entry, a ``Disconnecting`` entry means "closed on purpose": the watchdog disarms and
stays idle until rd-usb connects again, by anyone. Connections from before the watchdog started do
not arm it.

A binding that is not ``clean`` (``closed``, stuck in ``disconnecting``) or missing is bound again
first, through ``rd-usb-rfcomm-bind --rebind``, which never touches a node bound to another
address. Ports from rd-usb-rfcomm-bridge (no ``--bind-command``, ``--dev-dir`` its link dir) have
no binding; the bridge re-offers a hung-up port itself. Attempts back off from ``--min-backoff`` to ``--max-backoff`` seconds and start over once
rd-usb reports ``connected``. Only the standard library is used: the Unraid launcher runs it in the
upstream image.

    rd-usb-watchdog.py --url http://127.0.0.1:5010/ --data-dir /opt/rd-usb/data \
        --bind-command ./rd-usb-rfcomm-bind.sh --meter 0=00:16:A6:00:1C:E3
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import subprocess
import sys
import time
import urllib.request
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger("rd_usb_watchdog")

HTTP_TIMEOUT = 10
# Engine.IO v4 packet separator for several packets in one polling payload.
RECORD_SEPARATOR = "\x1e"


@dataclass
class Backoff:
    """Delay before the next reconnect attempt: doubles per attempt, reset on success."""

    minimum: float
    maximum: float
    current: float = 0.0

    def next(self) -> float:
        """Return the next delay."""
        self.current = self.minimum if self.current <= 0 else min(self.current * 2, self.maximum)
        return self.current

    def reset(self) -> None:
        """Start over at the minimum."""
        self.current = 0.0


@dataclass(frozen=True)
class Snapshot:
    """What one round sees."""

    config: dict[str, Any]
    status: str | None
    binding: str


def held_index(config: dict[str, Any], meters: dict[int, str], dev_dir: str = "/dev") -> int | None:
    """Return N when rd-usb's stored port is /dev/rfcommN of a meter this instance bound."""
    port = config.get("port")
    for index in meters:
        if port == f"{dev_dir}/rfcomm{index}":
            return index
    return None


def auto_connect_on(config: dict[str, Any]) -> bool:
    setup = config.get("setup")
    return isinstance(setup, dict) and setup.get("auto_connect") == "yes"


def binding_ok(show: str, mac: str) -> bool:
    """Tell whether ``rfcomm show N`` reports MAC in the idle ``clean`` state or an open link."""
    text = f" {show.upper()} "
    return f" {mac.upper()} " in text and any(state in text for state in (" CLEAN ", " CONNECTED "))


def read_config(data_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_status(data_dir: Path) -> str | None:
    """rd-usb's connection status: connecting, connected, disconnecting or disconnected."""
    path = data_dir / "data.db"
    if not path.exists():
        return None
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            row = db.execute("SELECT status FROM status LIMIT 1").fetchone()
    except sqlite3.Error:
        return None
    return str(row[0]) if row else None


@dataclass(frozen=True)
class History:
    """rd-usb's latest connection attempt (session), read from its log.

    ``connected_id``: log id of a genuine ``Connected`` in it. ``closed_on_purpose``: Daemon.stop
    ran during or after it. ``in_progress``: it has not logged ``Disconnected`` yet (rd-usb is still
    connecting or retrying; its status table says ``disconnected`` meanwhile).
    """

    connected_id: int | None = None
    closed_on_purpose: bool = False
    in_progress: bool = False


# rd-usb's Daemon.log writes "YYYY-MM-DD HH:mm:ss - <message>\n"; these mark a session. Rows are
# ordered by id (insertion order), never by their timestamps: several share one second.
EVENTS = ("Connecting", "Connected", "Disconnecting", "Disconnected")
LOG_WINDOW = 1000
_LOG_QUERY = f"SELECT id, message FROM (SELECT id, message FROM logs ORDER BY id DESC LIMIT {LOG_WINDOW}) ORDER BY id"  # noqa: S608 # constant


def parse_log(rows: list[tuple[int, str]]) -> History:
    """Summarise rd-usb's log rows (ascending id).

    ``connected_id`` is the latest genuine ``Connected``: one with no ``Disconnecting`` between it
    and its session's ``Connecting`` (a close during connect retries makes rd-usb log a bogus
    ``Connected`` after ``Disconnecting``, because Daemon.retry returns None once stopped). Any
    ``Disconnecting`` after the latest ``Connecting`` or after the latest genuine ``Connected``
    means the connection was closed on purpose.
    """
    connected_id: int | None = None
    last_connecting: int | None = None
    last_disconnecting: int | None = None
    session_closed = session_done = False
    for row_id, message in rows:
        event = message.rstrip("\n").rpartition(" - ")[2]
        if event == "Connecting":
            last_connecting = row_id
            session_closed = session_done = False
        elif event == "Disconnecting":
            last_disconnecting = row_id
            session_closed = True
        elif event == "Disconnected":
            session_done = True
        elif event == "Connected" and not session_closed:
            connected_id = row_id
    closed = last_disconnecting is not None and any(
        mark is not None and last_disconnecting > mark for mark in (last_connecting, connected_id)
    )
    return History(connected_id, closed, last_connecting is not None and not session_done)


def read_history(data_dir: Path) -> History:
    """Read rd-usb's recent connection history from its sqlite log."""
    path = data_dir / "data.db"
    if not path.exists():
        return History()
    try:
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)) as db:
            rows = [(int(row[0]), str(row[1])) for row in db.execute(_LOG_QUERY)]
    except sqlite3.Error:
        return History()
    return parse_log(rows)


def rfcomm_show(index: int) -> str:
    try:
        result = subprocess.run(  # noqa: S603 # fixed command, integer argument
            ["rfcomm", "show", str(index)],  # noqa: S607 # rfcomm from PATH, as rd-usb-rfcomm-bind does
            capture_output=True,
            text=True,
            timeout=HTTP_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.strip()


def _request(url: str, body: str | None = None) -> str:
    data = body.encode("utf-8") if body is not None else None
    request = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")  # noqa: S310 # URL from --url
    if data is not None:
        request.add_header("Content-Type", "text/plain;charset=UTF-8")
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:  # noqa: S310 # URL from --url
        return str(response.read().decode("utf-8"))


def socketio_url(base_url: str) -> str:
    """rd-usb serves Socket.IO below its --prefix, at <prefix>/socket.io/."""
    return base_url.rstrip("/") + "/socket.io/?EIO=4&transport=polling"


def send_open(base_url: str, settings: dict[str, Any]) -> None:
    """Emit Socket.IO ``open`` on the default namespace over Engine.IO long-polling."""
    url = socketio_url(base_url)
    handshake = _request(url)
    if not handshake.startswith("0"):
        msg = f"unexpected Engine.IO handshake: {handshake[:80]!r}"
        raise OSError(msg)
    session = f"{url}&sid={json.loads(handshake[1:])['sid']}"
    _request(session, "40")
    # The namespace acknowledgement ("40{...}") must arrive before events are accepted.
    if not any(packet.startswith("40") for packet in _request(session).split(RECORD_SEPARATOR)):
        msg = "rd-usb did not accept the Socket.IO connection"
        raise OSError(msg)
    _request(session, "42" + json.dumps(["open", settings]))
    _request(session, "41")


@dataclass
class Watchdog:
    """One instance's reconnect loop."""

    base_url: str
    data_dir: Path
    meters: dict[int, str]
    # None for meters served by rd-usb-rfcomm-bridge: no kernel binding to check or rebind (the
    # bridge hangs up and re-offers its port by itself).
    bind_command: str | None
    backoff: Backoff
    dev_dir: str = "/dev"
    armed: bool = False
    primed: bool = False
    seen_connected: int | None = None
    settle: float = 5.0
    sleep: Callable[[float], None] = time.sleep

    def snapshot(self) -> tuple[Snapshot, int | None]:
        """Read config.json, rd-usb's status and the held binding."""
        config = read_config(self.data_dir)
        index = held_index(config, self.meters, self.dev_dir)
        binding = rfcomm_show(index) if index is not None and self.bind_command is not None else ""
        return Snapshot(config, read_status(self.data_dir), binding), index

    def track(self, status: str | None) -> History:
        """Arm on a connection made while the watchdog runs; disarm on a deliberate close."""
        history = read_history(self.data_dir)
        if not self.primed:
            # Connections logged before the watchdog started (an earlier run) never arm it.
            self.primed = True
            self.seen_connected = history.connected_id
        elif history.connected_id is not None and history.connected_id != self.seen_connected:
            self.seen_connected = history.connected_id
            self.armed = True
        if status == "connected" and history.connected_id is not None:
            self.backoff.reset()
        if history.closed_on_purpose and self.armed:
            logger.info("rd-usb was disconnected on purpose; not reconnecting until it connects again.")
            self.armed = False
            self.backoff.reset()
        return history

    def eligible(self) -> tuple[Snapshot, int] | None:
        """Read everything and return what to act on, or None when the watchdog must stay idle."""
        snap, index = self.snapshot()
        history = self.track(snap.status)
        if index is None or not auto_connect_on(snap.config):
            self.backoff.reset()
            return None
        if snap.status != "disconnected" or not self.armed or history.closed_on_purpose or history.in_progress:
            return None
        return snap, index

    def round(self) -> float | None:
        """Run one check; return the backoff delay after an attempt, None when nothing was done.

        A disconnect is only acted on when it still looks unintended after ``settle`` seconds, read
        again from scratch: rd-usb's close logs "Disconnecting" and "Disconnected" within the same
        second as the status change, so a single read can catch it half-written. Nothing (no rebind,
        no open) happens unless both reads agree.
        """
        if self.eligible() is None:
            return None
        self.sleep(self.settle)
        found = self.eligible()
        if found is None:
            return None
        snap, index = found
        mac = self.meters[index]
        if self.bind_command is not None and not binding_ok(snap.binding, mac):
            logger.info("rfcomm%d (%s) is %r; binding it again.", index, mac, snap.binding or "unbound")
            self.rebind(index, mac)
        delay = self.backoff.next()
        try:
            send_open(self.base_url, snap.config)
        except (OSError, ValueError, KeyError) as error:
            logger.warning("Could not ask rd-usb to reconnect (%s); next attempt in %.0f s.", error, delay)
        else:
            logger.info("rd-usb was disconnected from %s; asked it to reconnect (next check in %.0f s).", mac, delay)
        return delay

    def rebind(self, index: int, mac: str) -> None:
        """Bind rfcommN to MAC again through rd-usb-rfcomm-bind --rebind."""
        if self.bind_command is None:
            return
        try:
            subprocess.run([self.bind_command, "--rebind", str(index), mac], check=False, timeout=60)  # noqa: S603 # fixed launcher command
        except (OSError, subprocess.SubprocessError) as error:
            logger.warning("Could not run %s: %s", self.bind_command, error)


def parse_meter(value: str) -> tuple[int, str]:
    index, _, mac = value.partition("=")
    if not index.isdigit() or len(mac) != 17:  # noqa: PLR2004 # length of AA:BB:CC:DD:EE:FF
        msg = f"expected N=MAC, got {value!r}"
        raise argparse.ArgumentTypeError(msg)
    return int(index), mac.upper()


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    parser = argparse.ArgumentParser(description="Reconnect rd-usb after its RFCOMM link dropped.")
    parser.add_argument("--url", required=True, help="rd-usb base URL including its --prefix")
    parser.add_argument("--data-dir", type=Path, required=True, help="rd-usb --data-dir")
    parser.add_argument("--bind-command", help="rd-usb-rfcomm-bind; omit for rd-usb-rfcomm-bridge ports")
    parser.add_argument("--dev-dir", default="/dev", help="directory of the rfcommN ports (bridge: its --link-dir)")
    parser.add_argument("--meter", type=parse_meter, action="append", default=[], help="N=MAC of a bound meter")
    parser.add_argument("--interval", type=float, default=10, help="seconds between checks")
    parser.add_argument("--min-backoff", type=float, default=10)
    parser.add_argument("--max-backoff", type=float, default=300)
    parser.add_argument("--settle", type=float, default=5, help="seconds a disconnect must persist before acting")
    args = parser.parse_args(argv)
    if not args.meter:
        logger.info("No bound meters; the reconnect watchdog has nothing to watch.")
        return 0
    watchdog = Watchdog(
        args.url,
        args.data_dir,
        dict(args.meter),
        args.bind_command,
        Backoff(args.min_backoff, args.max_backoff),
        dev_dir=args.dev_dir.rstrip("/"),
    )
    watchdog.settle = args.settle
    logger.info("Reconnect watchdog for %s.", ", ".join(f"rfcomm{i}={m}" for i, m in sorted(watchdog.meters.items())))
    while True:
        delay = watchdog.round()
        time.sleep(max(delay or 0, args.interval))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
