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

Both run the upstream `kolinger/rd-usb` image unchanged, with five files from this repository
mounted read-only: [`unraid/start.sh`](unraid/start.sh),
[`tools/rd-usb-mdns.py`](tools/rd-usb-mdns.py),
[`tools/rd-usb-rfcomm-bind.sh`](tools/rd-usb-rfcomm-bind.sh), [`tools/rd-usb-config.py`](tools/rd-usb-config.py)
and [`tools/rd-usb-watchdog.py`](tools/rd-usb-watchdog.py). Nothing has to be built or pushed to a registry.
The launcher:

- starts its own D-Bus system bus and `bluetoothd` (Unraid ships no BlueZ), which needs host
  networking and a privileged container; `RD_BLUETOOTH=false` skips that for USB-only use or for
  hosts whose own BlueZ is mounted in through `/run/dbus`
- binds the UM meters listed in `RD_RFCOMM_BIND` (space-separated addresses) to
  `/dev/rfcomm0`, `/dev/rfcomm1`, … on channel 1: UM meters publish no SDP record, so in
  rd-usb pick **"<model> Serial"** with that port instead of the Bluetooth mode. Every start
  releases and binds again, and stopping releases the bindings, so a binding stuck in
  "disconnecting [tty-attached]" never survives a restart. Only nodes bound to the configured
  address are released; one bound to another device is left alone. The launcher never opens the port
- with `RD_RECONNECT=true` (default) and rd-usb's "Connect automatically" on, reconnects rd-usb
  after the link to a bound meter drops unintentionally (rebinding a closed `/dev/rfcommN`
  first), backing off from 10 s to 5 min. A deliberate Disconnect or the integration's `close`
  handover is never undone: the watchdog stays idle until rd-usb is connected again. It never acts
  with `RD_AUTOCONNECT=false`
- sets rd-usb's "Connect automatically" from `RD_AUTOCONNECT` (`true`/`false`, empty keeps the
  setup page's choice) and `serial_timeout` from `RD_SERIAL_TIMEOUT` in its `config.json`
  before it starts
- names the service that died in its log; `dbus-daemon` and rd-usb ending stop the container,
  while a `bluetoothd` crash only logs a warning so USB meters keep working. With `/run/dbus`
  mounted from the host it never starts a private bus over it
- starts rd-usb on `RD_PORT` (default 5010) and `RD_LISTEN` (default `0.0.0.0`), with `RD_ON_RECEIVE` / `RD_ON_RECEIVE_INTERVAL`
  passed to `--on-receive` / `--on-receive-interval`
- with `RD_MDNS=true` (default) advertises `_rd-usb._tcp.local.` with TXT `version`, `path=/`,
  `ingress=0` and `meters` (the `RD_RFCOMM_BIND` addresses that were actually bound, comma-separated, uppercase), so the `ruideng_usb_meter` integration discovers it. zeroconf is installed
  once into the data folder on first start (needs internet then).

rd-usb has no login: anyone who reaches the port can use it.

**One meter, one consumer.** A UM meter accepts exactly one Bluetooth (RFCOMM) connection. The
NAS rd-usb, the Home Assistant add-on and the integration's direct mode must take turns; see
[Sharing a meter](rd_usb/DOCS.md#sharing-a-meter-one-meter-one-consumer). On a weak link (around
-80 dBm) one UM34C reading takes about 4 s, so set rd-usb's rate to 2 s or more and
`RD_SERIAL_TIMEOUT=20` (the default here).

> **Replace, never run alongside.** This container (Unraid or Compose) replaces any existing
> rd-usb container on the host. Stop and remove the old one first: two `bluetoothd` instances
> fight over one adapter, a UM meter accepts only one RFCOMM link at a time, and both default to
> port 5010. It uses the same `/mnt/user/appdata/rd-usb/data` folder, so existing settings and
> measurements carry over.

The image is pinned by digest (rd-usb 1.24.2), the same as the add-on's
[`rd_usb/Dockerfile`](rd_usb/Dockerfile). To bump it, run
`docker buildx imagetools inspect kolinger/rd-usb:latest`, then put the new index digest into the
Dockerfile, `compose/compose.yaml` and the template's Repository field, and the matching version
into `RD_USB_VERSION`.

### Unraid

The repository is not published yet, so for now copy the files from a checkout (the paths
below are where the template expects them). Rename an older `start.sh` in that folder first.

```bash
# on the Unraid server, with the checkout in $repo
cd /mnt/user/appdata/rd-usb
cp "$repo/unraid/start.sh" "$repo/tools/rd-usb-mdns.py" "$repo/tools/rd-usb-rfcomm-bind.sh" \
   "$repo/tools/rd-usb-config.py" "$repo/tools/rd-usb-watchdog.py" .
chmod +x start.sh rd-usb-rfcomm-bind.sh
cp "$repo/unraid/my-rd-usb.xml" /boot/config/plugins/dockerMan/templates-user/
```

Once the repository is public, the same files come straight from GitHub:

```bash
base=https://raw.githubusercontent.com/Bluscream/hass-ruideng-usb-ble-addon/main
curl -fsSLO "$base/unraid/start.sh" && curl -fsSLO "$base/tools/rd-usb-mdns.py" \
  && curl -fsSLO "$base/tools/rd-usb-rfcomm-bind.sh" && curl -fsSLO "$base/tools/rd-usb-config.py" \
  && curl -fsSLO "$base/tools/rd-usb-watchdog.py" && chmod +x start.sh rd-usb-rfcomm-bind.sh
curl -fsSL -o /boot/config/plugins/dockerMan/templates-user/my-rd-usb.xml \
  "$base/unraid/my-rd-usb.xml"
```

Then **Docker → Add Container → Template: rd-usb**. The folder is mounted read-only at
`/opt/rd-usb-launcher`, and data lives in `/mnt/user/appdata/rd-usb/data`. The WebUI link
always points at port 5010; edit it with the template if you change `RD_PORT`.

### Docker Compose

```bash
cd compose
cp .env.example .env    # adjust port, data folder, toggles
docker compose up -d
```

[`compose/compose.yaml`](compose/compose.yaml) mounts the launcher and advertiser straight from
the checkout, restarts unless stopped and has a healthcheck on the web port (plain Compose only
marks the container unhealthy; it does not restart it for that). On a host that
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
