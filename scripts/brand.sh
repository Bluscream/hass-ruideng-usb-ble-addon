#!/usr/bin/env bash
# Render the brand artwork with a pinned renderer (cairosvg); the fonts come from the Debian
# release of the python:3.14 image. As in the companion integration's scripts/brand.sh.
# Usage (from the repo root): docker run --rm -v "$PWD:/src" -w /src python:3.14 bash scripts/brand.sh
set -euo pipefail
apt-get update -qq
apt-get install -y -qq --no-install-recommends fonts-dejavu-core fonts-inter libcairo2 >/dev/null
pip install --quiet --disable-pip-version-check cairosvg==2.8.2
fc-cache -f >/dev/null
python scripts/brand.py
