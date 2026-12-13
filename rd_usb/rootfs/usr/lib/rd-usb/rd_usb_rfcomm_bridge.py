#!/usr/bin/env python3
"""Expose RuiDeng UM meters to rd-usb as pseudo-terminals backed by RFCOMM sockets.

UM meters publish no SDP record, so rd-usb's Bluetooth mode cannot find them, and its
``<model> Serial`` mode needs a serial device. A bound ``/dev/rfcommN`` works in a privileged
container, but not in a Home Assistant add-on: the Supervisor's device cgroup only admits nodes
that exist when the container starts (and none for major 216), so opening a node created later
fails with EPERM. This bridge needs no device node, capability or cgroup rule: for each meter it
opens a pty pair, links ``<link-dir>/rfcommN`` to the pty, and while rd-usb holds that port open it
connects ``socket(AF_BLUETOOTH, SOCK_STREAM, BTPROTO_RFCOMM)`` to channel 1 and copies bytes both
ways. pyserial (rd-usb's "UM34C Serial" mode) opens and configures a pty like any tty.

It keeps the semantics of a bound rfcomm TTY:

- The link to the meter only exists while rd-usb has the port open. The bridge never opens the
  pty's slave side itself; the master reports POLLHUP while nobody has it open, and the RFCOMM
  socket is closed then, so a deliberate Disconnect frees the meter for other consumers.
- A dropped link (or a failed connect) hangs up the port: the pty is closed and a fresh one is
  linked in its place, so rd-usb's next read fails like on a dropped rfcomm TTY and its next open
  gets a working port.

    rd-usb-rfcomm-bridge.py --link-dir /run/rd-usb --meter 0=00:16:A6:00:1C:E3
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import logging
import os
import select
import signal
import socket
import sys
import threading
import tty
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger("rd_usb_rfcomm_bridge")

CHANNEL = 1
CHUNK = 4096
CONNECT_TIMEOUT = 15.0
# How often an idle port is checked for rd-usb opening it.
IDLE_POLL = 0.25
# Pause after a failed connect before the port is offered again.
RETRY_DELAY = 2.0
# Total time the threads get to close their ports on a stop (Docker's default grace is 10 s).
STOP_TIMEOUT = 5.0


def rfcomm_socket() -> socket.socket:
    """Open an RFCOMM stream socket (no device node, no capability needed)."""
    return socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)  # type: ignore[attr-defined,unused-ignore]


def slave_open(master: int) -> bool:
    """Tell whether anyone holds the pty's slave side open (the master reports no hang-up)."""
    poller = select.poll()
    poller.register(master, select.POLLIN | select.POLLHUP)
    return not any(events & select.POLLHUP for _, events in poller.poll(0))


@dataclass
class Bridge:
    """One meter: a pty linked at ``link`` and, while it is open, an RFCOMM link to ``mac``."""

    link: Path
    mac: str
    channel: int = CHANNEL
    connect: Callable[[], socket.socket] = rfcomm_socket
    stop: threading.Event = field(default_factory=threading.Event)
    master: int | None = None
    sock: socket.socket | None = None

    def offer(self) -> None:
        """Open a fresh pty pair and point the link at its slave side."""
        master, slave = os.openpty()
        try:
            try:
                tty.setraw(slave)
                name = os.ttyname(slave)
            finally:
                # Closed right away: from now on the master reports POLLHUP until rd-usb opens it.
                os.close(slave)
            tmp = self.link.with_name(self.link.name + ".tmp")
            tmp.unlink(missing_ok=True)
            tmp.symlink_to(name)
            tmp.replace(self.link)
        except BaseException:
            os.close(master)
            raise
        self.master = master

    def hang_up(self) -> None:
        """Close the pty (rd-usb's next read on it fails) and offer a fresh one.

        The fresh pty is linked before the old one closes, so the link never dangles.
        """
        self.release()
        old, self.master = self.master, None
        try:
            self.offer()
        finally:
            if old is not None:
                os.close(old)

    def release(self) -> None:
        """Close the RFCOMM link, which frees the meter."""
        if self.sock is not None:
            with contextlib.suppress(OSError):
                self.sock.close()
            self.sock = None
            logger.info("%s -> %s released.", self.link, self.mac)

    def open_link(self) -> bool:
        """Connect to the meter; on failure hang the port up so rd-usb sees an error."""
        sock = self.connect()
        sock.settimeout(CONNECT_TIMEOUT)
        try:
            sock.connect((self.mac, self.channel))
        except OSError as error:
            sock.close()
            logger.warning("Could not connect to %s on channel %d: %s", self.mac, self.channel, error)
            self.hang_up()
            self.stop.wait(RETRY_DELAY)
            return False
        sock.settimeout(None)
        self.sock = sock
        logger.info("%s -> %s connected.", self.link, self.mac)
        return True

    def pump(self) -> None:
        """Copy one batch of bytes in each ready direction."""
        assert self.master is not None  # noqa: S101 # set by offer()
        assert self.sock is not None  # noqa: S101 # set by open_link()
        sock_fd = self.sock.fileno()
        ready, _, _ = select.select([self.master, sock_fd], [], [], 1.0)
        if self.master in ready:
            try:
                data = os.read(self.master, CHUNK)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                data = b""
            if not data:
                # EIO: rd-usb closed the port (its Disconnect, or a handover).
                self.release()
                return
            try:
                self.sock.sendall(data)
            except OSError as error:
                self.dropped(error)
                return
        if sock_fd in ready:
            try:
                data = self.sock.recv(CHUNK)
            except OSError as error:
                self.dropped(error)
                return
            if not data:
                self.dropped(None)
                return
            os.write(self.master, data)

    def dropped(self, error: OSError | None) -> None:
        """Handle a lost link: hang the port up like a dropped rfcomm TTY."""
        logger.warning("Link to %s dropped (%s); hanging up %s.", self.mac, error or "closed by the meter", self.link)
        self.hang_up()

    def step(self) -> None:
        """One iteration of the loop."""
        if self.master is None:
            self.offer()
        assert self.master is not None  # noqa: S101 # set by offer()
        if self.sock is None:
            if slave_open(self.master):
                self.open_link()
            else:
                self.stop.wait(IDLE_POLL)
        elif not slave_open(self.master):
            self.release()
        else:
            self.pump()

    def run(self) -> None:
        """Serve the port until ``stop`` is set, then close everything."""
        while not self.stop.is_set():
            try:
                self.step()
            except OSError as error:
                logger.warning("Bridge for %s: %s; starting over.", self.mac, error)
                try:
                    self.hang_up()
                except OSError as again:
                    # No pty now; step() offers one again on the next pass.
                    logger.warning("Bridge for %s could not offer a port: %s", self.mac, again)
                self.stop.wait(RETRY_DELAY)
        self.close()

    def close(self) -> None:
        """Free the meter, close the pty and remove the link."""
        self.release()
        if self.master is not None:
            os.close(self.master)
            self.master = None
        self.link.unlink(missing_ok=True)


def parse_meter(value: str) -> tuple[int, str]:
    """Parse ``N=MAC`` (shared with rd_usb_watchdog)."""
    index, _, mac = value.partition("=")
    parts = mac.split(":")
    if not index.isdigit() or len(parts) != 6 or not all(len(p) == 2 for p in parts):  # noqa: PLR2004 # AA:BB:CC:DD:EE:FF
        msg = f"expected N=MAC, got {value!r}"
        raise argparse.ArgumentTypeError(msg)
    try:
        bytes.fromhex(mac.replace(":", ""))
    except ValueError:
        msg = f"expected N=MAC, got {value!r}"
        raise argparse.ArgumentTypeError(msg) from None
    return int(index), mac.upper()


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    parser = argparse.ArgumentParser(description="Bridge UM meters' RFCOMM channel 1 to ptys for rd-usb.")
    parser.add_argument("--link-dir", type=Path, required=True, help="where rfcommN links are created")
    parser.add_argument("--meter", type=parse_meter, action="append", default=[], help="N=MAC")
    args = parser.parse_args(argv)
    stop = threading.Event()

    def on_signal(_signum: int, _frame: object) -> None:
        stop.set()

    # Before any port exists, so a stop during start-up still removes the links.
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    if not args.meter:
        logger.info("No meters to bridge.")
        return 0
    macs = [mac for _, mac in args.meter]
    if len(set(macs)) != len(macs):
        logger.error("Each meter may be listed once: a meter accepts one RFCOMM link.")
        return 2
    args.link_dir.mkdir(parents=True, exist_ok=True)
    bridges = [Bridge(args.link_dir / f"rfcomm{index}", mac, stop=stop) for index, mac in args.meter]
    for bridge in bridges:
        bridge.offer()
        logger.info("%s -> %s (channel %d), linked while rd-usb has it open.", bridge.link, bridge.mac, CHANNEL)
    threads = [threading.Thread(target=bridge.run, name=bridge.link.name, daemon=True) for bridge in bridges]
    for thread in threads:
        thread.start()
    # A thread that ended without a stop died: exit non-zero so the launcher notices.
    while not stop.wait(0.5):
        if not all(thread.is_alive() for thread in threads):
            logger.error("A bridge thread stopped unexpectedly.")
            stop.set()
            for thread in threads:
                thread.join(timeout=STOP_TIMEOUT / len(threads))
            return 1
    for thread in threads:
        thread.join(timeout=STOP_TIMEOUT / len(threads))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
