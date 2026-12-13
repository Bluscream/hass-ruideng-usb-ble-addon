"""Tests for the _rd-usb._tcp mDNS advertiser and its standalone copy."""

from __future__ import annotations

import ipaddress
from itertools import islice
from pathlib import Path

import pytest

from rd_usb_mdns import (
    SERVICE_TYPE,
    Advertisement,
    foreign_addresses,
    lan_addresses,
    main,
    normalize_path,
    parse_args,
    parse_meters,
    primary_address,
    resolve_addresses,
    retry_delays,
)

ROOT = Path(__file__).resolve().parent.parent


def test_standalone_tool_is_identical_to_the_add_on_copy() -> None:
    # The Docker build context is rd_usb/, so tools/ keeps a copy; this keeps the two in step.
    addon = ROOT / "rd_usb/rootfs/usr/lib/rd-usb/rd_usb_mdns.py"
    tool = ROOT / "tools/rd-usb-mdns.py"
    assert tool.read_bytes() == addon.read_bytes()


def test_txt_records_follow_the_contract() -> None:
    ad = Advertisement("RD-USB on NAS", 5010, "/", ingress=False, version="1.24.2", addresses=("192.168.2.11",))
    assert ad.properties() == {"version": "1.24.2", "path": "/", "ingress": "0", "meters": ""}
    info = ad.service_info()
    assert info.type == SERVICE_TYPE == "_rd-usb._tcp.local."
    assert info.name == "RD-USB on NAS._rd-usb._tcp.local."
    assert info.server == "rd-usb-on-nas.local."
    assert info.port == 5010
    assert info.parsed_addresses() == ["192.168.2.11"]
    assert info.properties == {b"version": b"1.24.2", b"path": b"/", b"ingress": b"0", b"meters": b""}


def test_ingress_flag() -> None:
    ad = Advertisement("x", 1, "/api/hassio_ingress/abc", ingress=True, version="v", addresses=("10.0.0.2",))
    assert ad.properties()["ingress"] == "1"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/", "/"),
        ("", "/"),
        ("rd-usb", "/rd-usb"),
        ("/rd-usb/", "/rd-usb"),
        ("/api/hassio_ingress/x", "/api/hassio_ingress/x"),
    ],
)
def test_normalize_path_matches_rd_usb_prefix_rules(raw: str, expected: str) -> None:
    assert normalize_path(raw) == expected


def test_lan_addresses_skip_unreachable_interfaces() -> None:
    adapters = [
        ("lo", "127.0.0.1"),
        ("eth0", "192.168.2.11"),
        ("eth0", "fe80::1"),
        ("docker0", "172.17.0.1"),
        ("hassio", "172.30.32.1"),
        ("tailscale0", "100.100.1.11"),
        ("vethabc", "172.18.0.1"),
        ("wlan0", "169.254.3.4"),
        ("br0", "192.168.2.12"),
        ("eth0", "192.168.2.11"),
    ]
    assert lan_addresses(adapters) == ("192.168.2.11", "192.168.2.12")


def test_retry_delays_double_up_to_the_cap() -> None:
    # Regression: the advertiser used to exit (and take the add-on down) when it found no address
    # at boot; it now keeps retrying with these waits.
    assert list(islice(retry_delays(2.0, 60.0), 7)) == [2.0, 4.0, 8.0, 16.0, 32.0, 60.0, 60.0]


def test_meters_txt_is_comma_separated_uppercase() -> None:
    meters = parse_meters("00:16:a6:00:1c:e3 AA:BB:CC:DD:EE:FF,bogus,00:16:A6:00:1C:E3")
    assert meters == ("00:16:A6:00:1C:E3", "AA:BB:CC:DD:EE:FF")
    ad = Advertisement("x", 1, "/", ingress=False, version="v", addresses=("10.0.0.2",), meters=meters)
    assert ad.properties()["meters"] == "00:16:A6:00:1C:E3,AA:BB:CC:DD:EE:FF"


def test_foreign_addresses_are_reported() -> None:
    adapters = [("eth0", "192.168.2.11"), ("lo", "127.0.0.1")]
    assert foreign_addresses(["192.168.2.11", "10.9.9.9"], adapters) == ["10.9.9.9"]
    assert foreign_addresses([], adapters) == []


def test_non_local_explicit_address_fails_instead_of_retrying() -> None:
    # Regression (audit nit): this used to retry forever with a growing delay.
    assert main(["--port", "5010", "--version", "1", "--address", "192.0.2.77"]) == 2  # TEST-NET-1


def test_explicit_addresses_win() -> None:
    assert resolve_addresses(["10.0.0.5", "10.0.0.6"]) == ("10.0.0.5", "10.0.0.6")


def test_primary_address_is_ipv4_or_none() -> None:
    address = primary_address()
    assert address is None or ipaddress.ip_address(address).version == 4


def test_cli_defaults() -> None:
    args = parse_args(["--port", "5010", "--version", "1.24.2"])
    assert args.path == "/"
    assert args.ingress is False
    assert args.address == []
