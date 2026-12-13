# Changelog

## 0.1.1

- `reconnect_watchdog` (default on, acts only while `autoconnect` is on): after a dropped RFCOMM
  link rd-usb stayed disconnected although the meter answered again; the add-on now rebinds a
  closed `/dev/rfcommN` and asks rd-usb to connect, backing off from 10 s to 5 min. It only
  reacts to unintended drops: after Disconnect or the integration's `close` handover (told apart
  by rd-usb's "Disconnecting" log entry) it stays idle until rd-usb is connected again. A
  disconnect must still look unintended after a 5 s settle period, read again from rd-usb's log
  (by row id), before the watchdog rebinds or reconnects anything.
- `rfcomm_bind` only releases a `/dev/rfcommN` that is bound to its own configured address; a
  node bound to another device is left alone and reported.
- `meters` lists only the addresses that were actually bound.
- A stop during start-up now stops every child and still releases the bindings.

## 0.1.0

- First release: kolinger/rd-usb 1.24.2+d4ee89e (upstream image digest `sha256:e7b53b85…`)
  behind Home Assistant Ingress, using the host's BlueZ over D-Bus.
- Discovery for the `ruideng_usb_meter` integration through the Supervisor, and over mDNS as
  `_rd-usb._tcp` when the direct port is enabled; the advertised address is the host's
  default-route address. Supervisor discovery is repeated every 10 minutes; the mDNS record
  follows address changes.
- Bluetooth classic (UM24C/UM25C/UM34C), BLE (TC66C) and USB serial (TC66C) access.
- Optional MQTT publishing with Home Assistant device discovery.
- Optional on-receive command (a non-executable script runs with bash) and optional direct LAN
  port.
- `rfcomm_bind`: binds UM meters (which publish no SDP record) to `/dev/rfcommN` for rd-usb's
  "<model> Serial" mode; needs `NET_ADMIN`, the only extra capability.
- Bindings are released and bound again on every start and released on stop; `meters` (bound
  addresses) is published in discovery and mDNS so the integration can hand a meter over.
- `autoconnect` (default off: rd-usb no longer grabs the meter at start) and `serial_timeout`.
- No `usb` mapping; cold backups; Watchdog health check.
