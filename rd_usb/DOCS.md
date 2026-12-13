# RD-USB

This add-on runs [rd-usb](https://github.com/kolinger/rd-usb) by kolinger, a web interface and
logger for RuiDeng / RDTech USB power meters. It opens in the Home Assistant sidebar through
Ingress.

| Meter | Connection |
| :--- | :--- |
| UM24C, UM25C, UM34C | Bluetooth classic (RFCOMM), or USB serial on models that have it |
| TC66C | Bluetooth Low Energy, or USB serial (`TC66C-USB`) |

**Companion integration:** [RuiDeng USB Meter for Home
Assistant](https://github.com/Bluscream/hass-ruideng-usb-ble-integration) discovers this add-on,
reads meters directly or through rd-usb, and hands a meter over between them.
[Open it in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=Bluscream&repository=hass-ruideng-usb-ble-integration&category=integration).

## Installation

1. Add this repository under **Settings → Apps → Install app → ⋮ → Repositories** (Home
   Assistant calls add-ons *apps* now).
2. Install **RD-USB**, start it, and open it from the sidebar.
3. On the **Setup** page, pick your meter model, then scan for it (Bluetooth) or pick its serial
   port (USB), and press **Connect**.

The Supervisor builds the image on the device the first time, which takes a few minutes on a
Raspberry Pi.

## Bluetooth

The add-on uses the host's Bluetooth stack (BlueZ, over D-Bus) instead of running its own. It
needs host networking because Bluetooth classic sockets only work in the host's network
namespace. It needs no extra capabilities and no device nodes. Adapter power and pairing stay
with the host's `bluetoothd`.

### UM24C, UM25C, UM34C: use rfcomm_bind

UM meters do not publish the SDP service record rd-usb's Bluetooth mode looks for, so connecting
in that mode fails with *"Bluetooth service not found, try to initiate Setup again"*. Give the
meter a serial port instead:

1. Find the meter's address (rd-usb's Bluetooth scan on the Setup page shows it, for example
   `00:16:A6:00:1C:E3`) and add it to `rfcomm_bind`. The first address gets the port
   `/run/rd-usb/rfcomm0`, the second `/run/rd-usb/rfcomm1`, and so on. Restart the add-on.
2. On rd-usb's Setup page choose **"<model> Serial"** (for example *UM34C Serial*), type the port
   `/run/rd-usb/rfcomm0`, then connect.

Each port is a pseudo-terminal the add-on bridges to an RFCOMM socket on channel 1 of the meter.
The add-on cannot use a kernel `/dev/rfcommN` binding: such a node is created after the add-on
starts, and Home Assistant only lets an add-on open device nodes that existed at its start (it
failed with *"Operation not permitted"*). The Bluetooth connection opens only while rd-usb holds
the port open, and closes when rd-usb disconnects, so the meter is free for other consumers. No
pairing or PIN is needed. When the link drops, the port is hung up like a dropped Bluetooth
serial port and offered again, so rd-usb's next connect gets a working port.

Upgrading from 0.1.1: change the port on rd-usb's Setup page from `/dev/rfcomm0` to
`/run/rd-usb/rfcomm0`.

On a weak link (around -80 dBm) one UM34C reading takes about 4 seconds over the serial port, so
rd-usb's default 1-second rate times out. Set the rate on rd-usb's Setup page to **2 s or more**
and the add-on's `serial_timeout` to **20**.

Home Assistant's own Bluetooth integration uses the same adapters. Pair nothing by hand. If the TC66C BLE scan
finds nothing while Home Assistant is scanning actively, try again, or dedicate a second adapter
to Home Assistant and leave the other for the meter.

### Sharing a meter: one meter, one consumer

A UM meter accepts exactly **one** Bluetooth (RFCOMM) connection. Whoever holds it (this add-on,
an rd-usb container on another server such as a NAS, the integration's direct mode, or the
phone app) locks everyone else out until it disconnects. Two of them retrying against each other
only produce timeouts on both sides. So:

- Leave `autoconnect` off (the default) unless this add-on is the meter's only consumer. rd-usb
  then waits for **Connect** on its page, or for the integration to switch the meter to it,
  instead of grabbing the meter at every start. Turning `autoconnect` on sets rd-usb's own
  *Connect automatically* option on each start; off clears it. Until a meter has been connected
  once (rd-usb has no stored meter yet), it stays off with a warning in the log, because rd-usb
  would otherwise stop at start.
- With `autoconnect` on, `reconnect_watchdog` (on by default) also reconnects rd-usb after the
  Bluetooth link drops unintentionally, which rd-usb does not do by itself: it asks rd-usb to
  connect again to its `rfcomm_bind` port, backing off from 10 seconds
  to 5 minutes. It never undoes a deliberate disconnect: **Disconnect** on rd-usb's page and the
  integration's handover (`close`) leave a "Disconnecting" entry in rd-usb's log, a dropped link
  does not, and after a deliberate disconnect the watchdog stays idle until rd-usb is connected
  again by someone. It also retries a failed connect at start (meter off), and only counts a
  connection as working once a reading arrives.
- The add-on publishes which meters it holds as `meters` (the `rfcomm_bind` addresses that got
  a port, uppercase) in its Home Assistant discovery and mDNS record. The integration
  uses this to find which rd-usb server a meter belongs to.

Handing a meter over:

- **To the integration's direct mode:** the integration tells rd-usb to disconnect (`close`)
  before it connects itself. By hand: press **Disconnect** in rd-usb.
- **Back to rd-usb (this add-on or the NAS):** the integration disconnects and sends rd-usb
  `open`. By hand: stop the direct mode, then press **Connect** in rd-usb.
- **Between two rd-usb servers** (add-on and NAS): press **Disconnect** on the one holding the
  meter, wait until it shows *disconnected*, then **Connect** on the other. Keep *Connect
  automatically* on for at most one of them; on the NAS template that is `RD_AUTOCONNECT`.
- Close the phone app before any of these.

## USB

Plug a TC66C (or a UM meter with a serial cable) into the Home Assistant host. Its port
(`/dev/ttyACM0`, `/dev/ttyUSB0`, …) appears on the Setup page. Restart the add-on if you plugged
it in while the add-on was running and it does not show up.

## Options

| Option | Default | Description |
| :--- | :--- | :--- |
| `log_level` | `info` | Log level of the add-on's own scripts. rd-usb always logs at info. |
| `mqtt_enabled` | `true` | Publish the newest reading to MQTT with discovery. Ignored when no broker is installed. |
| `mqtt_topic_prefix` | `rd_usb` | State topics are `<prefix>/<meter>/state`. |
| `mqtt_discovery_prefix` | `homeassistant` | Must match the MQTT integration's discovery prefix. |
| `on_receive_interval` | `10` | Seconds between MQTT updates and on-receive command calls. |
| `on_receive_command` | *(empty)* | Script path or bash command run with the path of a JSON file of new readings; see below. |
| `rfcomm_bind` | *(empty)* | UM meter addresses served as the ports `/run/rd-usb/rfcomm0`… for rd-usb's "<model> Serial" mode. |
| `autoconnect` | `false` | Let rd-usb connect to its stored meter at start. Off, so the add-on does not take a meter another consumer uses; see *Sharing a meter*. |
| `reconnect_watchdog` | `true` | Reconnect rd-usb after an unintended link drop to an `rfcomm_bind` meter; never after Disconnect or a handover. Only acts while `autoconnect` is on. |
| `serial_timeout` | *(empty)* | Seconds rd-usb waits for a reading over serial or an `rfcomm_bind` port (rd-usb's default is 10). 20 for weak Bluetooth links. |
| `mdns_advertise` | `true` | Announce `direct_port` on the network as `_rd-usb._tcp`. Needs `direct_port`. |
| `direct_port` | *(empty)* | Also serve the interface on this port on your network. **No login.** |

### Discovery

The add-on announces itself to the **RuiDeng USB meter** integration (`ruideng_usb_meter`) in
two ways:

- **Home Assistant discovery**, always: once rd-usb answers, the add-on sends the Supervisor
  `{"host": "127.0.0.1", "port": 45010, "path": "/", "meters": ["<MAC>", …]}`
  (`meters` is empty without `rfcomm_bind`). Home Assistant then offers to set up the
  integration. The add-on repeats it every 10 minutes, so it comes back after a Supervisor or
  Core restart. That endpoint serves rd-usb without the Ingress path (Ingress itself only admits
  the Supervisor's proxy). It listens on loopback only: Home Assistant Core shares the host
  network and reaches it there, while other machines and other add-ons cannot.
- **mDNS** (`mdns_advertise`), when `direct_port` is set: service `_rd-usb._tcp.local.` on
  `direct_port`, with TXT records `version` (rd-usb version), `path` (the Ingress path rd-usb
  runs under), `ingress=1` and `meters` (as in the discovery payload).

### MQTT sensors

With an MQTT broker (for example the Mosquitto add-on) installed, the meter appears under
**Settings → Devices** as `<model> <MAC>` (for example *UM34C 00:16:A6:00:1C:E3*, also for an
`rfcomm_bind` port) with entity ids `sensor.rd_usb_<model>_<mac>_<value>` (for example
`sensor.rd_usb_um34c_0016a6001ce3_voltage`). Meters without a known MAC (USB serial) keep
`<model> (<port>)`.

| Entity | Enabled by default |
| :--- | :--- |
| Charging mode | yes |
| Voltage, Current, Power, Resistance, Temperature, Data plus voltage, Data minus voltage, Accumulated charge (mAh), Accumulated energy (mWh), Accumulated time | no |

Entities whose value changes all the time start **disabled**, so they do not fill the recorder
unasked; enable the ones you want under the device. Only rarely changing ones are enabled.
Values a model does not report stay *unknown*. If the broker requires TLS, the
add-on verifies its certificate against the system CA store. The sensors become unavailable when no
reading arrives for three report intervals (at least a minute), for example while rd-usb is
disconnected.

The discovery message is retained on the broker. When rd-usb is switched to another meter or
model, the add-on clears the old device's discovery. After uninstalling the add-on, delete the
device under **Settings → Devices** (MQTT) so it does not come back.

Readings are only sent while rd-usb is connected to the meter. To have it connect after the
add-on restarts, turn on the add-on's `autoconnect` option; the add-on sets rd-usb's own
*Connect automatically* from it on every start, so changing that on rd-usb's Setup page does not
last.

### On-receive command

Put a script in the add-on's configuration folder (`/addon_configs/<slug>_rd_usb/` on the
host, `/config` inside the add-on) and make it executable. The path of a JSON file with all
readings since the last call reaches it in one of two ways:

- `on_receive_command` is just a file path, such as `/config/on-receive.sh`: the file path is
  its only argument. An executable file runs directly; a readable file without the executable
  bit (common on SMB shares) runs with bash.
- Anything else runs as a bash command line, with the file path in `"$1"` and in
  `$RD_USB_PAYLOAD`, for example `python3 /config/forward.py "$1"`. Nothing is appended to
  the command, so reference the path yourself.

The add-on deletes the file afterwards, so copy what you need. The command may run for at most
60 seconds, and calls never overlap: while one still runs, the next batch is skipped.

The command runs as root inside the add-on, so it can reach anything the add-on can. The add-on
keeps the MQTT broker credentials out of the environment of rd-usb and of your command (they
live in a root-only file), but that is no security boundary: only use commands you trust.

### Direct access

`direct_port` serves the same interface at `http://<home-assistant>:<port>/`. It listens on
every interface of the host, VPN interfaces such as Tailscale or ZeroTier included, and rd-usb
accepts cross-origin requests from any site (CORS `*`). Anyone who reaches the port can control
the meter connection and delete data. Leave it empty unless you need it. It cannot be 45010 or
45011: the add-on uses these fixed ports on loopback (the discovery endpoint and rd-usb itself).
It listens on IPv4 only.

## Restarts

Turn on **Watchdog** on the add-on's Info page to have the Supervisor restart it when nginx,
rd-usb, the RFCOMM bridge or the reconnect watchdog stops. Without it, a crashed add-on stays
stopped.

## Data

Settings and the measurement database live in the add-on's `/data/rd-usb` and are part of Home
Assistant backups. Because rd-usb writes its database continuously, the add-on is stopped
during a backup (a cold backup) and started again afterwards; logging pauses for that time.
Temporary import files and rd-usb's error log are left out.

## Support

- Add-on issues: <https://github.com/Bluscream/hass-ruideng-usb-ble-addon/issues>
- rd-usb itself: <https://github.com/kolinger/rd-usb/issues>

rd-usb is by kolinger and licensed under the GPL-3.0; the add-on pulls its image and contains
none of its code. The add-on's own files are released into the public domain under the
[Unlicense](https://github.com/Bluscream/hass-ruideng-usb-ble-addon/blob/main/UNLICENSE).
