#!/usr/bin/env python3
"""Reconnect rd-usb to its meter after the RFCOMM link dropped.

When a UM meter's link drops, rd-usb retries for a while, then gives up and stays disconnected
although the meter is back. rd-usb only connects at start (``auto_connect``) or on a Socket.IO
``open`` event, which is what its Connect button sends. This watchdog sends that event with the
meter settings rd-usb stored in config.json, as rd-usb's own auto-connect does.

It acts only when all of these hold, checked on every round:

- rd-usb's own "Connect automatically" (``setup.auto_connect`` in config.json) is ``yes``, so a
  deployment that leaves the meter to another consumer is never fought;
- the stored port is a ``<dev-dir>/rfcommN`` of a meter this instance serves (``--meter N=MAC``);
- rd-usb's status (its sqlite ``status`` table) is ``disconnected``;
- the watchdog is armed: a connection attempt started while it was running (anyone's: the Connect
  button, the integration's ``open``, rd-usb's own auto-connect at start, or the watchdog), and
  that attempt ended without a deliberate close.

rd-usb tells the two endings apart in its log (the sqlite ``logs`` table): a deliberate close
(Disconnect, or the Socket.IO ``close`` the integration sends for a handover) goes through
``Daemon.stop``, which logs ``Disconnecting``. A dropped link or a failed attempt ends with only
``Disconnected``. A ``Disconnecting`` disarms the watchdog until the next ``Connecting``.

The log is read incrementally (rows after the last one seen), and the session state is kept
between rounds. rd-usb logs every measurement there and trims the table to its newest 250 rows
whenever its index page is requested, so a fixed window of recent rows loses the session start
within minutes. Rows from before the watchdog started never arm it: start it before rd-usb.

Backoff runs from ``--min-backoff`` to ``--max-backoff`` seconds and starts over only once a real
measurement arrives (on a bridged pty rd-usb logs ``Connected`` as soon as the port opens, before
the meter answers). Only the standard library is used, so the Unraid launcher runs it in the
upstream image.

    rd_usb_watchdog.py --url http://127.0.0.1:5010/ --data-dir /opt/rd-usb/data \
        --dev-dir /run/rd-usb --meter 0=00:16:A6:00:1C:E3
"""

from __future__ import annotations

import argparse
import json
import logging
import sqlite3
import sys
import time
import urllib.request
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from rd_usb_rfcomm_bridge import parse_meter

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger("rd_usb_watchdog")

HTTP_TIMEOUT = 10
# Engine.IO v4 packet separator for several packets in one polling payload.
RECORD_SEPARATOR = "\x1e"
# The keys rd-usb's on_open reads; nothing else from config.json (it holds secret_key) is sent.
OPEN_KEYS = ("version", "port", "rfcomm_address", "ble_address", "name", "rate")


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


def held_index(config: dict[str, Any], meters: dict[int, str], dev_dir: str) -> int | None:
    """Return N when rd-usb's stored port is <dev_dir>/rfcommN of a meter this instance serves."""
    port = config.get("port")
    for index in meters:
        if port == f"{dev_dir}/rfcomm{index}":
            return index
    return None


def auto_connect_on(config: dict[str, Any]) -> bool:
    setup = config.get("setup")
    return isinstance(setup, dict) and setup.get("auto_connect") == "yes"


def open_settings(config: dict[str, Any]) -> dict[str, Any]:
    """Return the part of config.json rd-usb's ``open`` needs."""
    return {key: config[key] for key in OPEN_KEYS if key in config}


def read_config(data_dir: Path) -> dict[str, Any]:
    try:
        data = json.loads((data_dir / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _connect_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)


def read_status(data_dir: Path) -> str | None:
    """rd-usb's connection status: connecting, connected, disconnecting or disconnected."""
    path = data_dir / "data.db"
    if not path.exists():
        return None
    try:
        with closing(_connect_ro(path)) as db:
            row = db.execute("SELECT status FROM status LIMIT 1").fetchone()
    except sqlite3.Error:
        return None
    return str(row[0]) if row else None


def read_log(data_dir: Path, after: int) -> list[tuple[int, str]] | None:
    """rd-usb's log rows with id > after, ascending; None when the database cannot be read."""
    path = data_dir / "data.db"
    if not path.exists():
        return []
    try:
        with closing(_connect_ro(path)) as db:
            query = "SELECT id, message FROM logs WHERE id > ? ORDER BY id"
            return [(int(row[0]), str(row[1])) for row in db.execute(query, (after,))]
    except sqlite3.Error:
        return None


def event_of(message: str) -> str:
    """Return <message> from a row Daemon.log wrote as "YYYY-MM-DD HH:mm:ss - <message>" plus newline."""
    return message.rstrip("\n").partition(" - ")[2]


@dataclass
class Session:
    """rd-usb's current connection attempt, built up from its log rows across rounds."""

    armed: bool = False
    open: bool = False
    closed: bool = False
    measured: bool = False

    def feed(self, event: str) -> None:
        """Apply one log event."""
        if event == "Connecting":
            # Anyone asked for a connection: the watchdog may keep it up from now on.
            self.armed, self.open, self.closed, self.measured = True, True, False, False
        elif event == "Disconnecting":
            if self.armed:
                logger.info("rd-usb was disconnected on purpose; not reconnecting until it connects again.")
            self.armed, self.closed = False, True
        elif event == "Disconnected":
            self.open = False
        elif event.startswith("{") and self.open:
            # A measurement row (json.dumps of a reading); "null" rows are failed reads.
            self.measured = True


@dataclass
class Watchdog:
    """One instance's reconnect loop."""

    base_url: str
    data_dir: Path
    meters: dict[int, str]
    backoff: Backoff
    dev_dir: str = "/run/rd-usb"
    settle: float = 5.0
    sleep: Callable[[float], None] = time.sleep
    last_id: int | None = None
    session: Session | None = None

    def track(self) -> None:
        """Read the new log rows into the session; the first call only notes where the log ends."""
        rows = read_log(self.data_dir, self.last_id or 0)
        if rows is None:
            return
        if self.last_id is None or self.session is None:
            # Rows from before the watchdog started belong to an earlier run: never act on them.
            self.session = Session()
            self.last_id = rows[-1][0] if rows else 0
            return
        for row_id, message in rows:
            self.session.feed(event_of(message))
            self.last_id = row_id
        if self.session.measured:
            self.backoff.reset()

    def eligible(self) -> tuple[dict[str, Any], int] | None:
        """Read everything and return what to act on, or None when the watchdog must stay idle."""
        self.track()
        config = read_config(self.data_dir)
        index = held_index(config, self.meters, self.dev_dir)
        if index is None or not auto_connect_on(config):
            self.backoff.reset()
            return None
        session = self.session
        if session is None or not session.armed or session.open or session.closed:
            return None
        if read_status(self.data_dir) != "disconnected":
            return None
        return config, index

    def round(self) -> float | None:
        """Run one check; return the backoff delay after an attempt, None when nothing was done.

        A disconnect is only acted on when it still looks unintended after ``settle`` seconds:
        rd-usb's close logs "Disconnecting" and "Disconnected" within the same second as the
        status change, so a single read can catch it half-written.
        """
        if self.eligible() is None:
            return None
        self.sleep(self.settle)
        found = self.eligible()
        if found is None:
            return None
        config, index = found
        delay = self.backoff.next()
        try:
            send_open(self.base_url, open_settings(config))
        except (OSError, ValueError, KeyError) as error:
            logger.warning("Could not ask rd-usb to reconnect (%s); next attempt in %.0f s.", error, delay)
        else:
            logger.info(
                "rd-usb was disconnected from %s; asked it to reconnect (next check in %.0f s).",
                self.meters[index],
                delay,
            )
        return delay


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


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    parser = argparse.ArgumentParser(description="Reconnect rd-usb after its RFCOMM link dropped.")
    parser.add_argument("--url", required=True, help="rd-usb base URL including its --prefix")
    parser.add_argument("--data-dir", type=Path, required=True, help="rd-usb --data-dir")
    parser.add_argument("--dev-dir", default="/run/rd-usb", help="the bridge's --link-dir")
    parser.add_argument("--meter", type=parse_meter, action="append", default=[], help="N=MAC of a served meter")
    parser.add_argument("--interval", type=float, default=10, help="seconds between checks")
    parser.add_argument("--min-backoff", type=float, default=10)
    parser.add_argument("--max-backoff", type=float, default=300)
    parser.add_argument("--settle", type=float, default=5, help="seconds a disconnect must persist before acting")
    args = parser.parse_args(argv)
    if not args.meter:
        logger.info("No meters; the reconnect watchdog has nothing to watch.")
        return 0
    watchdog = Watchdog(
        args.url,
        args.data_dir,
        dict(args.meter),
        Backoff(args.min_backoff, args.max_backoff),
        dev_dir=args.dev_dir.rstrip("/"),
        settle=args.settle,
    )
    logger.info("Reconnect watchdog for %s.", ", ".join(f"rfcomm{i}={m}" for i, m in sorted(watchdog.meters.items())))
    while True:
        try:
            delay = watchdog.round()
        except Exception:
            # One bad round (a truncated HTTP response, a locked database) must not end the loop.
            logger.exception("Reconnect watchdog round failed; trying again.")
            delay = None
        time.sleep(max(delay or 0, args.interval))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
