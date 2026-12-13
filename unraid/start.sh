#!/usr/bin/env bash
# rd-usb launcher for Unraid, run inside the upstream kolinger/rd-usb image.
#
# Unraid ships no BlueZ, so the container runs its own D-Bus system bus and bluetoothd (host
# network + privileged give it the adapter), then rd-usb, and optionally advertises it over mDNS
# as _rd-usb._tcp with rd-usb-mdns.py from the same directory as this script.
set -euo pipefail

readonly DATA_DIR=/opt/rd-usb/data
readonly ZEROCONF_VERSION=0.154.1
port="${RD_PORT:-5010}"
launcher_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
pids=()

log() { printf '%s - launcher - %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }

if [[ "${RD_BLUETOOTH:-true}" == true ]]; then
    mkdir -p /run/dbus
    rm -f /run/dbus/pid /run/dbus/system_bus_socket
    dbus-daemon --system --fork
    /usr/libexec/bluetooth/bluetoothd --noplugin=sap &
    pids+=("$!")
    # bluetoothd has no readiness signal; give it a moment to claim the adapter before powering it.
    sleep 2
    if ! hciconfig hci0 up 2>/dev/null && ! btmgmt --index 0 power on >/dev/null 2>&1; then
        log "Could not power on hci0; Bluetooth meters will not connect until an adapter is up."
    fi
else
    # Either the host's BlueZ is reachable through a mounted /run/dbus, or only USB is used.
    log "Not starting D-Bus/bluetoothd (RD_BLUETOOTH=false); using the host's BlueZ if /run/dbus is mounted."
fi

# UM meters publish no SDP record, so rd-usb's Bluetooth mode cannot find them; bind each listed
# MAC to /dev/rfcommN instead and use rd-usb's "<model> Serial" mode with that port.
# RD_RFCOMM_BIND="MAC1 MAC2 ..." -> rfcomm0, rfcomm1, ...
read -r -a rfcomm_macs <<< "${RD_RFCOMM_BIND:-}"
if ((${#rfcomm_macs[@]} > 0)) && ! "${launcher_dir}/rd-usb-rfcomm-bind.sh" "${rfcomm_macs[@]}"; then
    log "Some RD_RFCOMM_BIND entries could not be bound; see above."
fi

args=("${port}" --listen "${RD_LISTEN:-0.0.0.0}" --daemon --data-dir "${DATA_DIR}")
if [[ -n "${RD_ON_RECEIVE:-}" ]]; then
    args+=(--on-receive "${RD_ON_RECEIVE}" --on-receive-interval "${RD_ON_RECEIVE_INTERVAL:-60}")
fi
# rd-usb writes on-receive payload files into its working directory.
cd "${DATA_DIR}"
python /opt/rd-usb/web.py "${args[@]}" &
pids+=("$!")

helper_pids=()
start_mdns() {
    # zeroconf is not in the upstream image; install it once into the data volume.
    local deps="${DATA_DIR}/.pydeps"
    if ! PYTHONPATH="${deps}" python -c 'import zeroconf' 2>/dev/null; then
        log "Installing zeroconf ${ZEROCONF_VERSION} into ${deps} for mDNS."
        if ! pip install --quiet --disable-pip-version-check --root-user-action=ignore \
            --target "${deps}" "zeroconf==${ZEROCONF_VERSION}"; then
            log "Could not install zeroconf; rd-usb runs without mDNS advertising."
            return
        fi
    fi
    exec env PYTHONPATH="${deps}" python "${launcher_dir}/rd-usb-mdns.py" --port "${port}" --path / \
        --version "${RD_USB_VERSION:-latest}" --name "${RD_MDNS_NAME:-rd-usb on $(hostname)}"
}
if [[ "${RD_MDNS:-true}" == true ]]; then
    # Best effort and outside the fatal wait set: mDNS failing must not stop rd-usb.
    start_mdns &
    helper_pids+=("$!")
fi

stopping=false
shutdown() { kill -TERM "${pids[@]}" "${helper_pids[@]}" 2>/dev/null || true; }
trap 'stopping=true; shutdown' TERM INT

set +e
wait -n "${pids[@]}"
status=$?
shutdown
wait
if [[ "${stopping}" == true ]]; then
    exit 0
fi
log "A service stopped unexpectedly (exit status ${status})."
exit 1
