# RD-USB add-on

Web interface and logger for RuiDeng / RDTech USB meters inside Home Assistant, based on
[kolinger/rd-usb](https://github.com/kolinger/rd-usb).

- UM24C, UM25C, UM34C over Bluetooth classic (RFCOMM, through a built-in serial bridge)
- TC66C over Bluetooth Low Energy or USB serial
- Opens in the Home Assistant sidebar through Ingress
- Optionally publishes readings to MQTT, where they show up as Home Assistant sensors

**Companion integration:** [RuiDeng USB Meter for Home
Assistant](https://github.com/Bluscream/hass-ruideng-usb-ble-integration) discovers this add-on
and hands meters over between rd-usb and its direct mode.
[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Bluscream&repository=hass-ruideng-usb-ble-integration&category=integration)

See the **Documentation** tab for setup.
