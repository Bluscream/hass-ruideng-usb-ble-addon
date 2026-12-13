"""Build the brand artwork: SVG sources in assets/brand/, PNGs for README, add-on store and Unraid.

Reproducible: run from the repo root with
  docker run --rm -v "$PWD:/src" -w /src python:3.14 bash scripts/brand.sh
The drawing is the one of the companion integration (hass-ruideng-usb-ble-integration,
scripts/brand.py), so both repositories share one look; only titles and outputs differ.
"""

from __future__ import annotations

import sys
from pathlib import Path

TEAL_DARK = "#0f3d3e"
TEAL_LIGHT = "#14595b"
YELLOW = "#f5c518"
MONO = "'DejaVu Sans Mono', monospace"
SANS = "Inter, 'DejaVu Sans', sans-serif"

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets" / "brand"
ADDON = ROOT / "rd_usb"


def _defs(prefix: str) -> str:
    return (
        f'<defs><linearGradient id="{prefix}bg" x1="0" y1="0" x2="1" y2="1">'
        f'<stop offset="0" stop-color="{TEAL_DARK}"/><stop offset="1" stop-color="{TEAL_LIGHT}"/>'
        "</linearGradient></defs>"
    )


def _tile(prefix: str) -> str:
    """Return the 512x512 icon drawing (no <svg> wrapper), as in the integration."""
    return (
        f'<rect width="512" height="512" rx="104" fill="url(#{prefix}bg)"/>'
        # USB-C plug stub on the left edge: metal tip and grip.
        '<rect x="34" y="226" width="40" height="60" rx="14" fill="#c9d6d6"/>'
        '<rect x="62" y="206" width="58" height="100" rx="18" fill="#e8f0f0"/>'
        # Meter body with its screen.
        '<rect x="104" y="136" width="368" height="240" rx="44" fill="#ffffff"/>'
        f'<rect x="128" y="160" width="320" height="192" rx="28" fill="{TEAL_DARK}"/>'
        # Lightning bolt.
        f'<path d="M196 188 L152 264 H186 L170 326 L224 236 H190 L210 188 Z" fill="{YELLOW}"/>'
        # Reading.
        f'<text x="336" y="284" text-anchor="middle" font-family="{MONO}" font-weight="700"'
        ' font-size="72" fill="#ffffff">5.00V</text>'
    )


def icon() -> str:
    """Return the square icon."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="512" height="512" viewBox="0 0 512 512">'
        f"{_defs('i')}{_tile('i')}</svg>\n"
    )


def logo(text_color: str) -> str:
    """Return the icon plus the wordmark, on transparent (README use)."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="900" height="256"'
        ' viewBox="0 0 900 256">'
        f'{_defs("l")}<g transform="scale(0.5)">{_tile("l")}</g>'
        f'<text x="296" y="160" font-family="{SANS}" font-weight="700" font-size="88"'
        f' fill="{text_color}">RD-USB</text></svg>\n'
    )


def store_logo() -> str:
    """Return the 250x100-ratio add-on store logo: icon and wordmark on the teal card.

    Self-contained background, so it reads on the store's light and dark themes alike.
    """
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="500" height="200" viewBox="0 0 500 200">'
        f'{_defs("s")}<rect width="500" height="200" rx="36" fill="url(#sbg)"/>'
        '<g transform="translate(20 20) scale(0.3125)">'
        '<rect width="512" height="512" rx="104" fill="#ffffff" fill-opacity="0.08"/>'
        f"{_tile('s')}</g>"
        f'<text x="196" y="124" font-family="{SANS}" font-weight="700" font-size="64"'
        ' fill="#ffffff">RD-USB</text></svg>\n'
    )


def banner() -> str:
    """Return the 1280x320 README banner."""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="320"'
        ' viewBox="0 0 1280 320">'
        f'{_defs("b")}<rect width="1280" height="320" fill="url(#bbg)"/>'
        '<g transform="translate(40 40) scale(0.46875)">'
        '<rect width="512" height="512" rx="104" fill="#ffffff" fill-opacity="0.08"/>'
        f"{_tile('b')}</g>"
        f'<text x="320" y="156" font-family="{SANS}" font-weight="700" font-size="46"'
        ' fill="#ffffff">RD-USB for Home Assistant &amp; Unraid</text>'
        f'<text x="320" y="216" font-family="{SANS}" font-size="28" fill="#cfe8e6">'
        "rd-usb add-on · Unraid template · docker compose</text></svg>\n"
    )


def main() -> None:
    """Write the SVGs, then render the PNGs."""
    import cairosvg  # noqa: PLC0415 # only needed when rendering, inside the container

    ASSETS.mkdir(parents=True, exist_ok=True)
    sources = {
        "icon.svg": icon(),
        "logo.svg": logo("#ffffff"),
        "logo-light.svg": logo(TEAL_DARK),
        "store-logo.svg": store_logo(),
        "banner.svg": banner(),
    }
    for name, svg in sources.items():
        (ASSETS / name).write_text(svg, encoding="utf-8")

    def render(source: str, target: Path, width: int) -> None:
        cairosvg.svg2png(bytestring=sources[source].encode(), write_to=str(target), output_width=width)

    render("banner.svg", ASSETS / "banner.png", 1280)
    # README banner; the Unraid template's <Icon>.
    render("icon.svg", ASSETS / "icon.png", 512)
    # Add-on store (contributors.home-assistant.io, apps presentation): icon.png square,
    # 128x128 recommended; logo.png around 250x100. logo.svg and logo-light.svg stay as SVG
    # sources for anyone who needs the wordmark on a light or dark page.
    render("icon.svg", ADDON / "icon.png", 128)
    render("store-logo.svg", ADDON / "logo.png", 250)
    sys.stdout.write("brand assets written\n")


if __name__ == "__main__":
    main()
