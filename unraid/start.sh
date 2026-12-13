#!/usr/bin/env bash
# rd-usb launcher for Unraid, run inside the upstream kolinger/rd-usb image.
#
# Unraid ships no BlueZ, so the container runs its own D-Bus system bus and bluetoothd (host
# network + privileged give it the adapter), then rd-usb, and optionally advertises it over mDNS
# as _rd-usb._tcp with rd-usb-mdns.py from the same directory as this script.
#
# This container replaces any other rd-usb container on the host: two bluetoothd instances on one
# adapter fight over it, and a UM meter accepts only one RFCOMM link at a time.
set -euo pipefail

readonly DATA_DIR=/opt/rd-usb/data
readonly ZEROCONF_VERSION=0.154.1
port="${RD_PORT:-5010}"
launcher_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
pids=()
helper_pids=()
declare -A service_names=()
bluetoothd_pid=""

log() { printf '%s - launcher - %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }

# The trap is in place before any child starts, so a stop during start-up still stops them all
# and releases the bindings.
stopping=false
shutdown() {
    local all=("${pids[@]}" "${helper_pids[@]}")
    ((${#all[@]} > 0)) && kill -TERM "${all[@]}" 2>/dev/null
    return 0
}
trap 'stopping=true; shutdown' TERM INT

# Starts "$@" in the background as a supervised service called $name.
supervise() {
    local name="$1"
    shift
    "$@" &
    pids+=("$!")
    service_names["$!"]="${name}"
}

is_mount_point() {
    # Field 5 of mountinfo is the mount point; no dependency on util-linux being in the image.
    awk -v target="$1" '$5 == target { found = 1 } END { exit !found }' /proc/self/mountinfo
}

if [[ "${RD_BLUETOOTH:-true}" == true ]]; then
    if is_mount_point /run/dbus; then
        # The host's system bus is mounted in; never delete its socket or start a second bus on it.
        log "/run/dbus is mounted from the host; not starting a private D-Bus/bluetoothd. Set RD_BLUETOOTH=false to silence this."
    else
        mkdir -p /run/dbus
        rm -f /run/dbus/pid /run/dbus/system_bus_socket
        supervise dbus-daemon dbus-daemon --system --nofork --nopidfile
        # dbus-daemon has no readiness signal either; wait for its socket.
        for _ in {1..50}; do
            [[ -S /run/dbus/system_bus_socket ]] && break
            sleep 0.1
        done
        supervise bluetoothd /usr/libexec/bluetooth/bluetoothd --noplugin=sap
        bluetoothd_pid="${pids[-1]}"
        # bluetoothd has no readiness signal; give it a moment to claim the adapter before powering it.
        sleep 2
        if ! hciconfig hci0 up 2>/dev/null && ! btmgmt --index 0 power on >/dev/null 2>&1; then
            log "Could not power on hci0; Bluetooth meters will not connect until an adapter is up."
        fi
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
# "N MAC" for every position actually bound to its MAC; failed or foreign positions are left out.
bound=()
if ((${#rfcomm_macs[@]} > 0)); then
    mapfile -t bound < <("${launcher_dir}/rd-usb-rfcomm-bind.sh" --bound "${rfcomm_macs[@]}")
fi
# Published as TXT "meters": which meters this server holds, for the integration's handover.
bound_macs=()
watchdog_meters=()
for entry in "${bound[@]}"; do
    bound_macs+=("${entry#* }")
    watchdog_meters+=(--meter "${entry%% *}=${entry#* }")
done
meters="$(IFS=,; echo "${bound_macs[*]}")"

# A UM meter accepts one RFCOMM link. RD_AUTOCONNECT=true/false sets rd-usb's "Connect
# automatically" option before it starts; empty keeps whatever its setup page saved. Same for
# RD_SERIAL_TIMEOUT (seconds rd-usb waits for a serial frame).
if ! python "${launcher_dir}/rd-usb-config.py" --data-dir "${DATA_DIR}" \
    --auto-connect "${RD_AUTOCONNECT:-}" --serial-timeout "${RD_SERIAL_TIMEOUT:-}"; then
    log "Could not apply RD_AUTOCONNECT/RD_SERIAL_TIMEOUT; rd-usb's saved settings apply."
fi

args=("${port}" --listen "${RD_LISTEN:-0.0.0.0}" --daemon --data-dir "${DATA_DIR}")
if [[ -n "${RD_ON_RECEIVE:-}" ]]; then
    args+=(--on-receive "${RD_ON_RECEIVE}" --on-receive-interval "${RD_ON_RECEIVE_INTERVAL:-60}")
fi
# rd-usb writes on-receive payload files into its working directory.
cd "${DATA_DIR}"
supervise rd-usb python /opt/rd-usb/web.py "${args[@]}"

start_mdns() {
    # zeroconf is not in the upstream image; install it once into the data volume, per Python
    # version so an image update with a newer Python does not load incompatible wheels.
    local deps
    deps="${DATA_DIR}/.pydeps/py$(python -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
    if ! PYTHONPATH="${deps}" python -c "import zeroconf, sys; sys.exit(zeroconf.__version__ != '${ZEROCONF_VERSION}')" 2>/dev/null; then
        log "Installing zeroconf ${ZEROCONF_VERSION} into ${deps} for mDNS."
        # pip runs in its own process group and is killed with this helper, so a stop does not
        # wait for (or orphan) a running install and the bindings are released promptly.
        local pip_pid status
        setsid pip install --quiet --disable-pip-version-check --root-user-action=ignore --upgrade \
            --target "${deps}" "zeroconf==${ZEROCONF_VERSION}" &
        pip_pid=$!
        trap 'kill -TERM -- "-${pip_pid}" 2>/dev/null; exit 143' TERM INT
        wait "${pip_pid}"
        status=$?
        trap - TERM INT
        if ((status != 0)); then
            log "Could not install zeroconf; rd-usb runs without mDNS advertising."
            return
        fi
    fi
    exec env PYTHONPATH="${deps}" python "${launcher_dir}/rd-usb-mdns.py" --port "${port}" --path / \
        --version "${RD_USB_VERSION:-1.24.2}" --meters "${meters}" --name "${RD_MDNS_NAME:-rd-usb on $(hostname)}"
}
if [[ "${RD_MDNS:-true}" == true ]]; then
    # Best effort and outside the fatal wait set: mDNS failing must not stop rd-usb.
    start_mdns &
    helper_pids+=("$!")
fi

# After a dropped RFCOMM link rd-usb gives up and stays disconnected; the watchdog asks it to
# connect again. It follows rd-usb's saved "Connect automatically" option at runtime (so an empty
# RD_AUTOCONNECT keeps the setup page in charge), and only for meters bound above.
if [[ "${RD_RECONNECT:-true}" == true && "${RD_AUTOCONNECT:-}" != false ]] && ((${#watchdog_meters[@]} > 0)); then
    watchdog_host="${RD_LISTEN:-0.0.0.0}"
    [[ "${watchdog_host}" == 0.0.0.0 ]] && watchdog_host=127.0.0.1
    log "Starting the reconnect watchdog."
    python "${launcher_dir}/rd-usb-watchdog.py" --url "http://${watchdog_host}:${port}/" --data-dir "${DATA_DIR}" \
        --bind-command "${launcher_dir}/rd-usb-rfcomm-bind.sh" "${watchdog_meters[@]}" &
    helper_pids+=("$!")
fi

set +e
while [[ "${stopping}" != true ]]; do
    died=""
    wait -n -p died "${pids[@]}"
    status=$?
    if [[ "${stopping}" == true ]]; then
        break
    fi
    name="${service_names[${died}]:-unknown service}"
    if [[ -n "${died}" && "${died}" == "${bluetoothd_pid}" ]]; then
        # USB meters keep working without bluetoothd, so this is not a reason to stop rd-usb.
        log "bluetoothd exited (status ${status}); Bluetooth meters are unavailable until the container restarts. rd-usb keeps running."
        remaining=()
        for pid in "${pids[@]}"; do
            [[ "${pid}" != "${died}" ]] && remaining+=("${pid}")
        done
        pids=("${remaining[@]}")
        bluetoothd_pid=""
        continue
    fi
    log "${name} stopped unexpectedly (exit status ${status}); stopping the container."
    break
done
shutdown
wait
# rd-usb has closed its ports now; release the bindings so none stays stuck in
# "disconnecting [tty-attached]" for the next start or for another consumer of the meter.
if ((${#rfcomm_macs[@]} > 0)); then
    "${launcher_dir}/rd-usb-rfcomm-bind.sh" --release "${rfcomm_macs[@]}"
fi
if [[ "${stopping}" == true ]]; then
    exit 0
fi
exit 1
