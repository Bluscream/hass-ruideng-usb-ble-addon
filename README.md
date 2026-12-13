<p align="center">
  <img src="assets/brand/banner.png" alt="RD-USB for Home Assistant &amp; Unraid" width="100%">
</p>

<p align="center">
  <a href="https://github.com/Bluscream/hass-ruideng-usb-ble-addon/releases"><img alt="Release" src="https://img.shields.io/github/v/release/Bluscream/hass-ruideng-usb-ble-addon?include_prereleases&sort=semver"></a>
  <a href="UNLICENSE"><img alt="License: Unlicense" src="https://img.shields.io/badge/license-Unlicense-blue.svg"></a>
  <a href="rd_usb"><img alt="Home Assistant add-on" src="https://img.shields.io/badge/Home%20Assistant-add--on-41BDF5.svg?logo=homeassistant&logoColor=white"></a>
  <img alt="aarch64" src="https://img.shields.io/badge/aarch64-yes-green.svg">
  <img alt="amd64" src="https://img.shields.io/badge/amd64-yes-green.svg">
  <a href="https://github.com/Bluscream/hass-ruideng-usb-ble-addon/commits/main"><img alt="Last commit" src="https://img.shields.io/github/last-commit/Bluscream/hass-ruideng-usb-ble-addon"></a>
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FBluscream%2Fhass-ruideng-usb-ble-addon"><img alt="Add add-on repository to Home Assistant" src="https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg"></a>
</p>

[kolinger/rd-usb](https://github.com/kolinger/rd-usb), the web interface and logger for
RuiDeng / RDTech **UM24C, UM25C, UM34C** (Bluetooth classic) and **TC66C** (Bluetooth LE or USB)
meters, packaged three ways: a **Home Assistant add-on**, an **Unraid template** and a **Docker
Compose** stack. All three run the same launcher logic on top of the upstream image: meters
without an SDP record work out of the box, rd-usb reconnects after a dropped link, and Home
Assistant discovers the server.

> [!TIP]
> **Companion integration:**
> [RuiDeng USB Meter for Home Assistant](https://github.com/Bluscream/hass-ruideng-usb-ble-integration)
> reads the meters directly or through any of these rd-usb servers, and hands a meter over
> between them.
>
> [![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Bluscream&repository=hass-ruideng-usb-ble-integration&category=integration)

## Which one to choose

| You run | Use | Bluetooth comes from |
| :--- | :--- | :--- |
| Home Assistant OS or Supervised | the [add-on](#home-assistant-add-on) | the host's BlueZ; no extra privileges |
| Unraid | the [Unraid template](#unraid) | its own `bluetoothd` in the container (Unraid has no BlueZ) |
| Any Linux host with Docker | [Docker Compose](#docker-compose) | its own `bluetoothd`, or the host's via `/run/dbus` |
| A plain `kolinger/rd-usb` container you keep | [the mDNS advertiser](#plain-rd-usb-on-a-nas) next to it | whatever that container does |

Pick **one** of them per meter; see [one meter, one connection](#one-meter-one-connection).

## Home Assistant add-on

1. Click the button above, or add `https://github.com/Bluscream/hass-ruideng-usb-ble-addon`
   under **Settings → Add-ons → Add-on store → ⋮ → Repositories**.
2. Install **RD-USB**, start it, open it from the sidebar.
3. UM meters: put the meter's address into `rfcomm_bind`, restart, and pick **"<model> Serial"**
   with the port `/run/rd-usb/rfcomm0` on rd-usb's Setup page. TC66C: scan (BLE) or pick its
   USB port.

Full documentation: [`rd_usb/DOCS.md`](rd_usb/DOCS.md).

## Unraid

The template runs the upstream image unchanged with five launcher files mounted read-only from
`/mnt/user/appdata/rd-usb`:

```bash
cd /mnt/user/appdata/rd-usb
base=https://raw.githubusercontent.com/Bluscream/hass-ruideng-usb-ble-addon/main
curl -fsSLO "$base/unraid/start.sh" && curl -fsSLO "$base/tools/rd-usb-mdns.py" \
  && curl -fsSLO "$base/tools/rd-usb-rfcomm-bind.sh" && curl -fsSLO "$base/tools/rd-usb-config.py" \
  && curl -fsSLO "$base/tools/rd-usb-watchdog.py" && chmod +x start.sh rd-usb-rfcomm-bind.sh
curl -fsSL -o /boot/config/plugins/dockerMan/templates-user/my-rd-usb.xml "$base/unraid/my-rd-usb.xml"
```

Then **Docker → Add Container → Template: rd-usb**. Data lives in
`/mnt/user/appdata/rd-usb/data`. The WebUI link points at port 5010; edit it if you change
`RD_PORT`.

> [!IMPORTANT]
> This container **replaces** any existing rd-usb container on the host. Stop and remove the old
> one first: two `bluetoothd` instances fight over one adapter, a UM meter accepts only one
> RFCOMM link, and both default to port 5010. The data folder is the same, so settings and
> measurements carry over.

## Docker Compose

```bash
cd compose
cp .env.example .env    # port, data folder, meters, toggles
docker compose up -d
```

[`compose/compose.yaml`](compose/compose.yaml) mounts the launcher from the checkout, restarts
unless stopped and has a healthcheck. On a host that already runs BlueZ, set
`RD_BLUETOOTH=false` and uncomment the `/run/dbus` mount.

### What the Unraid/Compose launcher does

- starts D-Bus and `bluetoothd` (unless `RD_BLUETOOTH=false` or `/run/dbus` is mounted from the
  host); a `bluetoothd` crash only logs a warning so USB meters keep working
- binds the meters in `RD_RFCOMM_BIND` (space-separated) to `/dev/rfcomm0`, `/dev/rfcomm1`, … on
  channel 1, releasing and binding again on every start and releasing on stop; nodes bound to
  another address are left alone
- sets rd-usb's *Connect automatically* from `RD_AUTOCONNECT` and its serial timeout from
  `RD_SERIAL_TIMEOUT`, keeping auto-connect off until a meter is stored (rd-usb would crash)
- reconnects after an unintended link drop (`RD_RECONNECT`), never after a deliberate Disconnect
- advertises `_rd-usb._tcp` over mDNS (`RD_MDNS`) with the bound meters, so the integration finds it

## Plain rd-usb on a NAS

Keep your own `kolinger/rd-usb` container and run only the advertiser next to it, so the
integration discovers it:

```bash
pip install zeroconf
python tools/rd-usb-mdns.py --port 5010 --version 1.24.2+d4ee89e --meters 00:16:A6:00:1C:E3
```

## One meter, one connection

A UM meter accepts exactly **one** Bluetooth (RFCOMM) connection; the TC66C one BLE link. The
add-on, a NAS container, the integration's direct mode and the phone app must take turns:

- Turn **auto-connect** on for at most one rd-usb server per meter (`autoconnect` in the add-on,
  `RD_AUTOCONNECT` elsewhere).
- Hand a meter over by pressing **Disconnect** on the holder, then **Connect** on the other. The
  integration does this itself (`close`, then `open`); the reconnect watchdog never undoes such a
  deliberate disconnect.
- Each server publishes which meters it holds (`meters` in discovery and mDNS), so the
  integration knows whom to ask.

Details: [Sharing a meter](rd_usb/DOCS.md#sharing-a-meter-one-meter-one-consumer).

## UM meters: pty bridge vs. rfcomm binding

UM meters publish no SDP record, so rd-usb's Bluetooth mode cannot find them ("Bluetooth service
not found"). Its **"<model> Serial"** mode works instead, given a serial port that reaches RFCOMM
channel 1:

| | Home Assistant add-on | Unraid / Compose |
| :--- | :--- | :--- |
| Port | `/run/rd-usb/rfcommN`, a pty | `/dev/rfcommN`, a kernel RFCOMM TTY |
| Mechanism | an RFCOMM socket bridged to the pty, connected while rd-usb holds the port open | `rfcomm bind` (needs `NET_ADMIN` and the device node) |
| Why | the Supervisor only lets an add-on open device nodes that existed at its start; a bound `/dev/rfcomm0` appears later and fails with *Operation not permitted* | privileged containers can open the node, and the binding is proven there |

Both free the meter when rd-usb disconnects, and both make a dropped link look the same to
rd-usb, so its retries and the reconnect watchdog behave identically. No pairing or PIN is needed.

On a weak link (around -80 dBm) one UM34C reading takes about 4 s: set rd-usb's rate to 2 s or
more and the serial timeout to 20.

## MQTT entities (add-on)

With an MQTT broker, each meter becomes a device **`<model> <MAC>`** (for example *UM34C
00:16:A6:00:1C:E3*) with entity ids `sensor.rd_usb_<model>_<mac>_<value>`.

| Entity | Enabled by default |
| :--- | :--- |
| Charging mode | yes |
| Voltage, Current, Power, Resistance, Temperature, Data plus/minus voltage, Accumulated charge, energy and time | no |

Entities whose value changes all the time start disabled, so they do not fill the recorder
unasked; enable the ones you want under the device.

## Troubleshooting

| Symptom | Cause and fix |
| :--- | :--- |
| *Bluetooth service not found, try to initiate Setup again* | UM meters have no SDP record. Use `rfcomm_bind` / `RD_RFCOMM_BIND` and **"<model> Serial"**. |
| *could not open port /dev/rfcomm0: Operation not permitted* (add-on) | Add-on 0.1.1 or older. Update, and use `/run/rd-usb/rfcomm0` as the port. |
| Readings time out on a weak link | Rate 2 s or more, serial timeout 20. |
| Connect keeps timing out | Another consumer holds the meter: rd-usb elsewhere, the integration's direct mode, the phone app. Disconnect it. |
| Auto-connect stays off with a warning | No meter stored yet. Connect once by hand; auto-connect applies from the next start. |
| The integration does not discover the add-on | Discovery needs rd-usb to answer; check the add-on log for "Sent Home Assistant discovery". |

## Development

```bash
yamllint --strict .
shellcheck rd_usb/rootfs/usr/bin/* unraid/start.sh tools/rd-usb-rfcomm-bind.sh
ruff format --check . && ruff check . && mypy --strict rd_usb/rootfs/usr/lib/rd-usb tests tools && pytest
docker build -t rd-usb-addon rd_usb
# artwork (shared drawing with the integration)
docker run --rm -v "$PWD:/src" -w /src python:3.14 bash scripts/brand.sh
```

The image is pinned by digest (rd-usb 1.24.2) in [`rd_usb/Dockerfile`](rd_usb/Dockerfile),
[`compose/compose.yaml`](compose/compose.yaml) and the Unraid template. To bump it, run
`docker buildx imagetools inspect kolinger/rd-usb:latest`, put the new index digest into all
three and the matching version into `RD_USB_VERSION`. The GitHub workflows only run by hand
(`workflow_dispatch`).

## Credits and license

All of the meter handling, the web interface and the logging are
[rd-usb](https://github.com/kolinger/rd-usb) by **kolinger** (GPL-3.0). This repository contains
no rd-usb code: the add-on and the templates pull the upstream image at build or run time and
add only their own launcher scripts around it.

This repository's own files are released into the public domain under the [Unlicense](UNLICENSE).
