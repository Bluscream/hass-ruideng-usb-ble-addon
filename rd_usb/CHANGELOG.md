# Changelog

## 0.1.2

- Fix: with `autoconnect` on but no meter stored yet, rd-usb stopped at start
  (`KeyError: 'version'` in its auto-connect) and the add-on died. Auto-connect now stays off,
  with a warning, until rd-usb's config holds a complete meter (`version`, `name`, `rate`, and
  `port` for Serial/USB models). Also applies to the Unraid and compose launchers.
- Fix: rd-usb could not open `/dev/rfcomm0` ("Operation not permitted"): the Supervisor's device
  cgroup only admits nodes that exist when the add-on starts, and the binding created it later.
  `rfcomm_bind` meters are now served as ptys at `/run/rd-usb/rfcomm0`… bridged to an RFCOMM
  socket on channel 1, connected only while rd-usb holds the port open, hung up and re-offered
  when the link drops. **Change the port in rd-usb's setup to `/run/rd-usb/rfcomm0`.**
- Dropped the `NET_ADMIN` capability and the `/dev/rfcomm0`–`3` device entries; the four-meter
  limit is gone. The reconnect watchdog works on the bridged ports (no rebinding needed).
- Fix: the Home Assistant discovery announced the Ingress path, which answers 403 to anything but
  the Supervisor. nginx now serves rd-usb without that path on `127.0.0.1:45010` only (Core
  shares the host network; nothing else reaches it), and the add-on announces `host: 127.0.0.1`,
  `path: "/"` and `meters` as a list of the meters that got a port. The announcement is retried
  until rd-usb answers. rd-usb itself moved to loopback port 45011.
- Fix: the reconnect watchdog undid a deliberate Disconnect or handover after a few minutes.
  rd-usb logs every reading and trims its log to 250 rows on each index page request (the
  healthcheck made one every 30 s), so the session start left the window the watchdog read. It
  now reads the log incrementally and keeps the session state; the healthcheck requests a static
  file. It also retries a failed connect at start, and on a bridged port counts a connection as
  working only once a reading arrives, so its backoff grows while the meter is away.
- The RFCOMM bridge, the reconnect watchdog and nginx are supervised: if one ends, the add-on
  exits for the Supervisor watchdog to restart it. rd-usb runs in its own process group, so a
  stop also ends its meter process instead of leaving the port open.
- On-receive: calls never overlap and are time-limited (60 s for the command, 30 s for MQTT);
  an MQTT failure is one log line. The broker credentials live in a root-only file instead of
  every process's environment (no security boundary: the command runs as root).
- MQTT: switching rd-usb to another meter or model clears the old device's discovery.
- Version: read from the image's `/opt/rd-usb/version.txt`; Python packages are installed
  hash-checked from one `requirements.txt` shared with Unraid and compose.
- Unraid and compose use the same RFCOMM bridge: `/run/rd-usb/rfcommN` replaces
  `/dev/rfcommN`, the `rfcomm` binding script is gone, and the launcher uses the add-on's own
  helper files (new names, see the README). `RD_USB_VERSION` is gone; the compose time zone
  defaults to UTC. A crashed `bluetoothd` is restarted up to five times.
- MQTT: devices are named `<model> <MAC>` (also for bridged ports) with entity ids
  `sensor.rd_usb_<model>_<mac>_<value>`; the retained 0.1.x discovery named after the port or
  the colon-separated MAC is cleared, so that old device disappears. **Unique ids change once:**
  entity history and customisations of the old entities do not carry over.
- MQTT: "Data plus voltage" and "Data minus voltage" have distinct names; both used to become
  `data_voltage`/`data_voltage_2`, in whichever order Home Assistant created them (values were
  right, the ids were ambiguous).
- MQTT: entities whose value changes all the time (voltage, current, power, resistance,
  temperature, data lines, accumulated charge/energy/time) are disabled by default; charging
  mode stays enabled.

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
