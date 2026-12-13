# RuiDeng USB meter add-on repository

Home Assistant add-on repository for
[kolinger/rd-usb](https://github.com/kolinger/rd-usb), a web interface and logger for
RuiDeng / RDTech UM24C, UM25C, UM34C (Bluetooth classic) and TC66C (BLE or USB) meters.

[![Add repository][repo-badge]][repo-link]

## Add-ons

### [RD-USB](rd_usb)

![aarch64][aarch64-badge] ![amd64][amd64-badge]

rd-usb in the Home Assistant sidebar through Ingress, using the host's Bluetooth stack, with
optional MQTT sensors. See [`rd_usb/DOCS.md`](rd_usb/DOCS.md).

## Without Home Assistant OS: Unraid and Docker Compose

Both run the upstream `kolinger/rd-usb` image unchanged, with two files from this repository
mounted read-only: [`unraid/start.sh`](unraid/start.sh),
[`tools/rd-usb-mdns.py`](tools/rd-usb-mdns.py) and
[`tools/rd-usb-rfcomm-bind.sh`](tools/rd-usb-rfcomm-bind.sh). Nothing has to be built or pushed to a registry.
The launcher:

- starts its own D-Bus system bus and `bluetoothd` (Unraid ships no BlueZ), which needs host
  networking and a privileged container; `RD_BLUETOOTH=false` skips that for USB-only use or for
  hosts whose own BlueZ is mounted in through `/run/dbus`
- binds the UM meters listed in `RD_RFCOMM_BIND` (space-separated addresses) to
  `/dev/rfcomm0`, `/dev/rfcomm1`, … on channel 1: UM meters publish no SDP record, so in
  rd-usb pick **"<model> Serial"** with that port instead of the Bluetooth mode
- starts rd-usb on `RD_PORT` (default 5010), with `RD_ON_RECEIVE` / `RD_ON_RECEIVE_INTERVAL`
  passed to `--on-receive` / `--on-receive-interval`
- with `RD_MDNS=true` (default) advertises `_rd-usb._tcp.local.` with TXT `version`, `path=/`
  and `ingress=0`, so the `ruideng_usb_meter` integration discovers it. zeroconf is installed
  once into the data folder on first start (needs internet then).

rd-usb has no login: anyone who reaches the port can use it.

### Unraid

```bash
mkdir -p /mnt/user/appdata/hass-ruideng-usb-ble/launcher
cd /mnt/user/appdata/hass-ruideng-usb-ble/launcher
base=https://raw.githubusercontent.com/Bluscream/hass-ruideng-usb-ble-addon/main
curl -fsSLO "$base/unraid/start.sh" && curl -fsSLO "$base/tools/rd-usb-mdns.py" \
  && curl -fsSLO "$base/tools/rd-usb-rfcomm-bind.sh" && chmod +x start.sh rd-usb-rfcomm-bind.sh
curl -fsSL -o /boot/config/plugins/dockerMan/templates-user/my-hass-ruideng-usb-ble.xml \
  "$base/unraid/my-hass-ruideng-usb-ble.xml"
```

Then **Docker → Add Container → Template: hass-ruideng-usb-ble**. Data lives in
`/mnt/user/appdata/hass-ruideng-usb-ble/data`. Do not run it alongside another container that
starts its own `bluetoothd` on the same adapter.

### Docker Compose

```bash
cd compose
cp .env.example .env    # adjust port, data folder, toggles
docker compose up -d
```

[`compose/compose.yaml`](compose/compose.yaml) mounts the launcher and advertiser straight from
the checkout, restarts unless stopped and has a healthcheck on the web port. On a host that
already runs BlueZ, set `RD_BLUETOOTH=false` and uncomment the `/run/dbus` mount.

## Tools

[`tools/rd-usb-mdns.py`](tools/rd-usb-mdns.py) advertises any rd-usb server as
`_rd-usb._tcp.local.` (TXT `version`, `path`, `ingress`), for example next to a plain rd-usb
Docker container, so the `ruideng_usb_meter` integration discovers it:

```bash
pip install zeroconf
python tools/rd-usb-mdns.py --port 5010 --version 1.24.2+d4ee89e
```

It is the same file the add-on runs (a test keeps the two identical).

## Development

```bash
yamllint .
shellcheck rd_usb/rootfs/usr/bin/* unraid/start.sh tools/rd-usb-rfcomm-bind.sh
ruff format --check . && ruff check . && mypy --strict rd_usb/rootfs/usr/lib/rd-usb tests tools && pytest
docker build -t rd-usb-addon rd_usb
```

The GitHub workflows only run by hand (`workflow_dispatch`).

## License

GPL-3.0, like rd-usb.

[repo-badge]: https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg
[repo-link]: https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2FBluscream%2Fhass-ruideng-usb-ble-addon
[aarch64-badge]: https://img.shields.io/badge/aarch64-yes-green.svg
[amd64-badge]: https://img.shields.io/badge/amd64-yes-green.svg
