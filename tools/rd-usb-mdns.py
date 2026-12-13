#!/usr/bin/env python3
"""Advertise an rd-usb web server over mDNS / DNS-SD as _rd-usb._tcp.local.

Contract shared with the ruideng_usb_meter integration:

- service type ``_rd-usb._tcp.local.`` on the port rd-usb (or its proxy) serves HTTP on
- TXT ``version``: rd-usb version, ``path``: URL prefix rd-usb runs under (``/`` when none),
  ``ingress``: ``1`` when the server is a Home Assistant add-on whose path is its Ingress entry,
  ``0`` for a standalone server

Standalone use (needs ``pip install zeroconf``), for example next to the rd-usb Docker image::

    rd-usb-mdns.py --port 5010 --version 1.24.2

Runs until SIGTERM or SIGINT, then withdraws the advertisement.
"""

from __future__ import annotations

import argparse
import ipaddress
import logging
import re
import signal
import socket
import sys
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

import ifaddr
from zeroconf import Error as ZeroconfError
from zeroconf import ServiceInfo, Zeroconf

if TYPE_CHECKING:
    from collections.abc import Iterator

SERVICE_TYPE = "_rd-usb._tcp.local."
# Container bridges, VPN tunnels and the Home Assistant internal network are unreachable for
# other machines on the LAN, so their addresses would only make clients try dead routes.
SKIPPED_INTERFACE_PREFIXES = ("docker", "br-", "veth", "hassio", "virbr", "tailscale", "tun", "wg", "zt")

logger = logging.getLogger("rd_usb_mdns")


@dataclass(frozen=True, slots=True)
class Advertisement:
    """What gets published for one rd-usb server."""

    name: str
    port: int
    path: str
    ingress: bool
    version: str
    addresses: tuple[str, ...]

    def properties(self) -> dict[str, str]:
        """TXT records, exactly as the integration reads them."""
        return {"version": self.version, "path": self.path, "ingress": "1" if self.ingress else "0"}

    def service_info(self) -> ServiceInfo:
        """Build the DNS-SD records for this advertisement."""
        label = re.sub(r"[^a-z0-9-]+", "-", self.name.lower()).strip("-") or "rd-usb"
        return ServiceInfo(
            SERVICE_TYPE,
            f"{self.name}.{SERVICE_TYPE}",
            port=self.port,
            properties=self.properties(),
            server=f"{label}.local.",
            parsed_addresses=list(self.addresses),
        )


def normalize_path(path: str) -> str:
    """Use rd-usb's own --prefix normalization: leading slash, no trailing slash, "/" for none."""
    path = path if path.startswith("/") else f"/{path}"
    return path.rstrip("/") or "/"


def lan_addresses(adapters: list[tuple[str, str]]) -> tuple[str, ...]:
    """Pick the IPv4 addresses other LAN machines can reach from (interface, address) pairs."""
    picked = []
    for interface, address in adapters:
        ip = ipaddress.ip_address(address)
        if ip.version != 4 or ip.is_loopback or ip.is_link_local:  # noqa: PLR2004 # IP version number
            continue
        if interface.lower().startswith(SKIPPED_INTERFACE_PREFIXES):
            continue
        picked.append(address)
    return tuple(dict.fromkeys(picked))


def primary_address() -> str | None:
    """Return the source address of the default route, or None without one.

    Interface names cannot tell a LAN bridge from a container bridge (Unraid's br0 versus a
    custom-named Docker network), but the default route's source is the address the LAN uses.
    Connecting a UDP socket picks that route without sending anything.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))  # TEST-NET-1 (RFC 5737): routable, never answered
        except OSError:
            return None
        address: str = probe.getsockname()[0]
    return address


def host_adapters() -> list[tuple[str, str]]:
    """List (interface, IPv4 address) pairs of this host."""
    return [
        (adapter.nice_name, ip.ip) for adapter in ifaddr.get_adapters() for ip in adapter.ips if isinstance(ip.ip, str)
    ]


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Advertise an rd-usb server as _rd-usb._tcp over mDNS.")
    parser.add_argument("--port", type=int, required=True, help="port rd-usb is reachable on")
    parser.add_argument("--path", default="/", help="URL prefix rd-usb runs under (its --prefix), default /")
    parser.add_argument("--version", required=True, help="rd-usb version for the TXT record")
    parser.add_argument("--ingress", action="store_true", help="the path is a Home Assistant Ingress entry")
    parser.add_argument("--name", default=f"rd-usb on {socket.gethostname()}", help="service instance name")
    parser.add_argument(
        "--address",
        action="append",
        default=[],
        help="address to advertise; repeat for several (default: the default route's source address)",
    )
    return parser.parse_args(argv)


def retry_delays(first: float = 2.0, cap: float = 60.0) -> Iterator[float]:
    """Yield doubling waits between attempts, capped, forever."""
    delay = first
    while True:
        yield delay
        delay = min(delay * 2, cap)


def resolve_addresses(explicit: list[str]) -> tuple[str, ...]:
    if explicit:
        return tuple(explicit)
    primary = primary_address()
    return (primary,) if primary else lan_addresses(host_adapters())


def register(advertisement: Advertisement) -> tuple[Zeroconf, ServiceInfo]:
    """Register the service, answering only on the advertised addresses' interfaces."""
    # Binding only these keeps the responder off container and Supervisor bridges.
    zeroconf = Zeroconf(interfaces=list(advertisement.addresses))
    info = advertisement.service_info()
    try:
        # A second server with the same name on the network gets a numbered name instead.
        zeroconf.register_service(info, allow_name_change=True)
    except BaseException:
        zeroconf.close()
        raise
    return zeroconf, info


def main(argv: list[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(name)s - %(message)s")
    args = parse_args(argv)
    stop = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: stop.set())

    # At boot the network may not be up yet, and nothing in a container signals when it is, so
    # this retries with a growing delay instead of giving up.
    delays = retry_delays()
    while not stop.is_set():
        addresses = resolve_addresses(args.address)
        if addresses:
            advertisement = Advertisement(
                name=args.name,
                port=args.port,
                path=normalize_path(args.path),
                ingress=args.ingress,
                version=args.version,
                addresses=addresses,
            )
            try:
                zeroconf, info = register(advertisement)
                break
            except (OSError, ZeroconfError) as err:
                logger.warning("Could not advertise yet (%s).", err)
        else:
            logger.warning("No LAN address to advertise yet.")
        stop.wait(next(delays))
    else:
        return 0

    try:
        logger.info(
            "Advertising %r on %s port %d with %s.",
            info.name,
            ", ".join(advertisement.addresses),
            advertisement.port,
            advertisement.properties(),
        )
        stop.wait()
    finally:
        zeroconf.unregister_service(info)
        zeroconf.close()
    logger.info("Advertisement withdrawn.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
