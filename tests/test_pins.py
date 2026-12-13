"""The upstream image is pinned in three places; they must name the same digest."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIGEST = re.compile(r"kolinger/rd-usb@(sha256:[0-9a-f]{64})")


def test_image_digest_is_the_same_everywhere() -> None:
    files = ("rd_usb/Dockerfile", "compose/compose.yaml", "unraid/my-rd-usb.xml")
    digests = {name: DIGEST.findall((ROOT / name).read_text(encoding="utf-8")) for name in files}
    assert all(len(found) == 1 for found in digests.values()), digests
    assert len({found[0] for found in digests.values()}) == 1, digests
