"""Tests for rd_usb_rfcomm_bridge: real ptys, a socketpair in place of the RFCOMM socket."""

from __future__ import annotations

import argparse
import contextlib
import os
import select
import socket
import sys
import tty
from typing import TYPE_CHECKING, cast

import pytest

import rd_usb_rfcomm_bridge
from rd_usb_rfcomm_bridge import Bridge, parse_meter, slave_open

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="ptys and AF_BLUETOOTH semantics are Linux-only")

MAC = "00:16:A6:00:1C:E3"
FRAME = bytes(range(130))


class FakeSocket:
    """Our end of a socketpair that accepts connect((mac, channel)) like an RFCOMM socket."""

    def __init__(self, end: socket.socket, meter: FakeMeter) -> None:  # noqa: D107 # see the class
        self.end = end
        self.meter = meter
        self.closed = False

    def settimeout(self, value: float | None) -> None:
        """socket.settimeout."""
        self.end.settimeout(value)

    def connect(self, address: tuple[str, int]) -> None:
        """Record the address; fail like an RFCOMM connect when the meter is off."""
        self.meter.addresses.append(address)
        if self.meter.reachable is False:
            raise OSError(112, "Host is down")

    def fileno(self) -> int:
        """socket.fileno."""
        return self.end.fileno()

    def sendall(self, data: bytes) -> None:
        """socket.sendall."""
        self.end.sendall(data)

    def recv(self, size: int) -> bytes:
        """socket.recv."""
        return self.end.recv(size)

    def close(self) -> None:
        """socket.close, remembered."""
        self.closed = True
        self.end.close()


class FakeMeter:
    """Hands out FakeSockets and keeps the meter's end of each."""

    def __init__(self) -> None:  # noqa: D107 # see the class
        self.reachable = True
        self.addresses: list[tuple[str, int]] = []
        self.sockets: list[FakeSocket] = []
        self.peers: list[socket.socket] = []

    def __call__(self) -> socket.socket:
        """Stand in for rfcomm_socket()."""
        ours, theirs = socket.socketpair()
        fake = FakeSocket(ours, self)
        self.sockets.append(fake)
        self.peers.append(theirs)
        return cast("socket.socket", fake)


@pytest.fixture
def bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Bridge, FakeMeter]]:
    monkeypatch.setattr(rd_usb_rfcomm_bridge, "RETRY_DELAY", 0)
    monkeypatch.setattr(rd_usb_rfcomm_bridge, "IDLE_POLL", 0)
    meter = FakeMeter()
    item = Bridge(tmp_path / "rfcomm0", MAC, connect=meter)
    item.offer()
    yield item, meter
    item.close()
    for peer in meter.peers:
        peer.close()


def open_port(bridge: Bridge) -> int:
    """Open the port like pyserial does (rd-usb's "UM34C Serial" mode)."""
    fd = os.open(bridge.link, os.O_RDWR | os.O_NOCTTY)
    tty.setraw(fd)
    return fd


def read_ready(fd: int, size: int, timeout: float = 2.0) -> bytes:
    data = b""
    while len(data) < size:
        ready, _, _ = select.select([fd], [], [], timeout)
        if not ready:
            break
        chunk = os.read(fd, size - len(data))
        if not chunk:
            break
        data += chunk
    return data


def test_port_is_a_pty_link_and_nothing_connects_until_it_is_opened(bridge: tuple[Bridge, FakeMeter]) -> None:
    item, meter = bridge
    assert item.link.is_symlink()
    assert str(item.link.readlink()).startswith("/dev/pts/")
    assert item.master is not None
    assert not slave_open(item.master)
    for _ in range(3):
        item.step()
    assert meter.addresses == []


def test_reading_flows_both_ways_on_channel_1(bridge: tuple[Bridge, FakeMeter]) -> None:
    item, meter = bridge
    fd = open_port(item)
    try:
        item.step()
        assert meter.addresses == [(MAC, 1)]
        os.write(fd, b"\xf0")
        item.step()
        meter.peers[0].settimeout(2)
        assert meter.peers[0].recv(16) == b"\xf0"
        meter.peers[0].sendall(FRAME)
        item.step()
        assert read_ready(fd, len(FRAME)) == FRAME
    finally:
        os.close(fd)


def test_closing_the_port_releases_the_meter(bridge: tuple[Bridge, FakeMeter]) -> None:
    # rd-usb's Disconnect, or the integration's close for a handover: the meter must be free.
    item, meter = bridge
    fd = open_port(item)
    item.step()
    os.close(fd)
    item.step()
    assert meter.sockets[0].closed
    assert item.sock is None
    for _ in range(3):
        item.step()
    assert len(meter.addresses) == 1
    # Opening again connects again, on the same link.
    fd = open_port(item)
    try:
        item.step()
        assert len(meter.addresses) == 2  # second connection
    finally:
        os.close(fd)


def test_dropped_link_hangs_up_the_port_and_offers_a_fresh_one(bridge: tuple[Bridge, FakeMeter]) -> None:
    item, meter = bridge
    fd = open_port(item)
    try:
        item.step()
        meter.peers[0].close()
        item.step()
        assert meter.sockets[0].closed
        # rd-usb's open port is dead, like a dropped rfcomm TTY: its read fails or hits EOF.
        with contextlib.suppress(OSError):
            assert os.read(fd, 1) == b""
    finally:
        os.close(fd)
    assert item.link.is_symlink()
    assert item.master is not None
    assert not slave_open(item.master)
    assert item.sock is None
    assert str(item.link.readlink()).startswith("/dev/pts/")


def test_unreachable_meter_hangs_up_and_retries_on_the_next_open(bridge: tuple[Bridge, FakeMeter]) -> None:
    item, meter = bridge
    meter.reachable = False
    fd = open_port(item)
    try:
        item.step()
        assert item.sock is None
        assert meter.sockets[0].closed
    finally:
        os.close(fd)
    meter.reachable = True
    fd = open_port(item)
    try:
        item.step()
        assert item.sock is not None
    finally:
        os.close(fd)


def test_close_removes_the_link(bridge: tuple[Bridge, FakeMeter]) -> None:
    item, _meter = bridge
    item.close()
    assert not item.link.exists()
    assert not item.link.is_symlink()


def test_parse_meter() -> None:
    assert parse_meter("1=00:16:a6:00:1c:e3") == (1, MAC)
    for bad in ("x=" + MAC, "0=00:16:A6:00:1C", "0=00:16:A6:00:1C:ZZ", "0"):
        with pytest.raises(argparse.ArgumentTypeError):
            parse_meter(bad)
