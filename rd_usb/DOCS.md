# RD-USB

This add-on runs [rd-usb](https://github.com/kolinger/rd-usb) by kolinger, a web interface and
logger for RuiDeng / RDTech USB power meters. It opens in the Home Assistant sidebar through
Ingress.

| Meter | Connection |
| :--- | :--- |
| UM24C, UM25C, UM34C | Bluetooth classic (RFCOMM), or USB serial on models that have it |
| TC66C | Bluetooth Low Energy, or USB serial (`TC66C-USB`) |

## Installation

1. Add this repository under **Settings → Add-ons → Add-on store → ⋮ → Repositories**.
2. Install **RD-USB**, start it, and open it from the sidebar.
3. On the **Setup** page, pick your meter model, then scan for it (Bluetooth) or pick its serial
   port (USB), and press **Connect**.

The Supervisor builds the image on the device the first time, which takes a few minutes on a
Raspberry Pi.

## Bluetooth

The add-on uses the host's Bluetooth stack (BlueZ, over D-Bus) instead of running its own. It
needs host networking because Bluetooth classic sockets only work in the host's network
namespace, and `NET_ADMIN` to bind `/dev/rfcommN` (see below). Adapter power and pairing stay
with the host's `bluetoothd`.

### UM24C, UM25C, UM34C: use rfcomm_bind

UM meters do not publish the SDP service record rd-usb's Bluetooth mode looks for, so connecting
in that mode fails with *"Bluetooth service not found, try to initiate Setup again"*. Bind the
meter to a serial device instead:

1. Find the meter's address (rd-usb's Bluetooth scan on the Setup page shows it, for example
   `00:16:A6:00:1C:E3`) and add it to `rfcomm_bind`. The first address becomes `/dev/rfcomm0`,
   the second `/dev/rfcomm1`, and so on (up to four). Restart the add-on.
2. On rd-usb's Setup page choose **"<model> Serial"** (for example *UM34C Serial*) and the port
   `/dev/rfcomm0`, then connect.

The connection opens when rd-usb opens the port; no pairing or PIN is needed. The binding stays
in place when the add-on stops, so the port is ready at the next start.

Home Assistant's own Bluetooth integration uses the same adapters. Pair nothing by hand. If the TC66C BLE scan
finds nothing while Home Assistant is scanning actively, try again, or dedicate a second adapter
to Home Assistant and leave the other for the meter.

A UM meter can only hold one Bluetooth connection at a time. Disconnect the phone app first.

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
| `rfcomm_bind` | *(empty)* | UM meter addresses bound to `/dev/rfcomm0`… for rd-usb's "<model> Serial" mode. Up to four. |
| `mdns_advertise` | `true` | Announce `direct_port` on the network as `_rd-usb._tcp`. Needs `direct_port`. |
| `direct_port` | *(empty)* | Also serve the interface on this port on your network. **No login.** |

### Discovery

The add-on announces itself to the **RuiDeng USB meter** integration (`ruideng_usb_meter`) in
two ways:

- **Home Assistant discovery**, always: once rd-usb answers, the add-on sends the Supervisor
  `{"host": "<add-on hostname>", "port": 45010, "path": "/api/hassio_ingress/<token>"}`. Home
  Assistant then offers to set up the integration. The add-on repeats it every 10 minutes, so it
  comes back after a Supervisor or Core restart. That endpoint only accepts connections from
  Home Assistant itself.
- **mDNS** (`mdns_advertise`), when `direct_port` is set: service `_rd-usb._tcp.local.` on
  `direct_port`, with TXT records `version` (rd-usb version), `path` (the Ingress path rd-usb
  runs under) and `ingress=1`.

### MQTT sensors

With an MQTT broker (for example the Mosquitto add-on) installed, the meter appears under
**Settings → Devices** as `<model> (<address>)` with voltage, current, power, temperature,
resistance, data line voltages, accumulated charge (mAh) and energy (mWh), accumulated time and
charging mode. Values a model does not report stay *unknown*. If the broker requires TLS, the
add-on verifies its certificate against the system CA store. The sensors become unavailable when no
reading arrives for three report intervals (at least a minute), for example while rd-usb is
disconnected.

The discovery message is retained on the broker. After uninstalling the add-on, delete the
device under **Settings → Devices** (MQTT) so it does not come back.

Readings are only sent while rd-usb is connected to the meter. Set **Connect automatically** to
*Yes* on rd-usb's Setup page so it reconnects after the add-on restarts.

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

The add-on deletes the file afterwards, so copy what you need. The command does not see the
MQTT broker credentials.

### Direct access

`direct_port` serves the same interface at `http://<home-assistant>:<port>/`. It listens on
every interface of the host, VPN interfaces such as Tailscale or ZeroTier included, and rd-usb
accepts cross-origin requests from any site (CORS `*`). Anyone who reaches the port can control
the meter connection and delete data. Leave it empty unless you need it. It cannot be 45010,
which the add-on uses itself.

## Restarts

Turn on **Watchdog** on the add-on's Info page to have the Supervisor restart it when rd-usb or
nginx stops. Without it, a crashed add-on stays stopped.

## Data

Settings and the measurement database live in the add-on's `/data/rd-usb` and are part of Home
Assistant backups. Because rd-usb writes its database continuously, the add-on is stopped
during a backup (a cold backup) and started again afterwards; logging pauses for that time.
Temporary import files and rd-usb's error log are left out.

## Support

- Add-on issues: <https://github.com/Bluscream/hass-ruideng-usb-ble-addon/issues>
- rd-usb itself: <https://github.com/kolinger/rd-usb/issues>

rd-usb is licensed under the GPL-3.0; so is this add-on.
