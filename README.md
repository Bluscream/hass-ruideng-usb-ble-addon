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
shellcheck rd_usb/rootfs/usr/bin/*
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
