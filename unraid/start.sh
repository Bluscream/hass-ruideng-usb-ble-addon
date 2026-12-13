#!/usr/bin/env bash
# rd-usb launcher for Unraid and Docker Compose, run inside the upstream kolinger/rd-usb image.
#
# Unraid ships no BlueZ, so the container runs its own D-Bus system bus and bluetoothd (host
# network + privileged give it the adapter), then rd-usb, the RFCOMM bridge for UM meters, the
# reconnect watchdog and the mDNS advertiser. The rd_usb_*.py helpers and requirements.txt are the
# add-on's own files (rd_usb/rootfs/usr/lib/rd-usb), placed next to this script.
#
# This container replaces any other rd-usb container on the host: two bluetoothd instances on one
# adapter fight over it, and a UM meter accepts only one RFCOMM link at a time.
set -euo pipefail

readonly DATA_DIR=/opt/rd-usb/data
readonly RFCOMM_DIR=/run/rd-usb
readonly BLUETOOTHD_RESTARTS=5
port="${RD_PORT:-5010}"
listen="${RD_LISTEN:-0.0.0.0}"
launcher_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
fatal_pids=()
helper_pids=()
declare -A service_names=()
bluetoothd_pid=""
rd_usb_pid=""

log() { printf '%s - launcher - %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }

# The trap is in place before any child starts, so a stop during start-up still stops them all
# and frees the meters.
stopping=false
shutdown() {
    # rd-usb runs the meter interface in a multiprocessing child that keeps the serial port open;
    # rd-usb leads its own process group (setsid), so the whole group is signalled.
    [[ -n "${rd_usb_pid}" ]] && kill -TERM -- "-${rd_usb_pid}" 2>/dev/null
    local all=("${fatal_pids[@]}" "${helper_pids[@]}")
    [[ -n "${bluetoothd_pid}" ]] && all+=("${bluetoothd_pid}")
    ((${#all[@]} > 0)) && kill -TERM "${all[@]}" 2>/dev/null
    return 0
}
trap 'stopping=true; shutdown' TERM INT

# Starts "$@" in the background as a service whose end stops the container.
start_fatal() {
    local name="$1"
    shift
    "$@" &
    fatal_pids+=("$!")
    service_names["$!"]="${name}"
}

is_mount_point() {
    # Field 5 of mountinfo is the mount point; no dependency on util-linux being in the image.
    awk -v target="$1" '$5 == target { found = 1 } END { exit !found }' /proc/self/mountinfo
}

start_bluetoothd() {
    /usr/libexec/bluetooth/bluetoothd --noplugin=sap &
    bluetoothd_pid=$!
    # bluetoothd has no readiness signal; give it a moment to claim the adapter before powering it.
    sleep 2
    if ! hciconfig hci0 up 2>/dev/null && ! btmgmt --index 0 power on >/dev/null 2>&1; then
        log "Could not power on hci0; Bluetooth meters will not connect until an adapter is up."
    fi
}

own_bluetooth=false
if [[ "${RD_BLUETOOTH:-true}" == true ]]; then
    if is_mount_point /run/dbus; then
        # The host's system bus is mounted in; never delete its socket or start a second bus on it.
        log "/run/dbus is mounted from the host; not starting a private D-Bus/bluetoothd. Set RD_BLUETOOTH=false to silence this."
    else
        mkdir -p /run/dbus
        rm -f /run/dbus/pid /run/dbus/system_bus_socket
        start_fatal dbus-daemon dbus-daemon --system --nofork --nopidfile
        # dbus-daemon has no readiness signal either; wait for its socket.
        for _ in {1..50}; do
            [[ -S /run/dbus/system_bus_socket ]] && break
            sleep 0.1
        done
        own_bluetooth=true
        start_bluetoothd
    fi
else
    # Either the host's BlueZ is reachable through a mounted /run/dbus, or only USB is used.
    log "Not starting D-Bus/bluetoothd (RD_BLUETOOTH=false); using the host's BlueZ if /run/dbus is mounted."
fi

# UM meters publish no SDP record, so rd-usb's Bluetooth mode cannot find them. Each MAC in
# RD_RFCOMM_BIND ("MAC1 MAC2 ...") gets a pty at /run/rd-usb/rfcomm0, rfcomm1, ..., backed by an
# RFCOMM socket to channel 1 while rd-usb holds it open; pick "<model> Serial" with that port.
read -r -a rfcomm_macs <<< "${RD_RFCOMM_BIND:-}"
bridge_args=()
index=0
for mac in "${rfcomm_macs[@]}"; do
    bridge_args+=(--meter "${index}=${mac^^}")
    index=$((index + 1))
done
bridged_macs=()
watchdog_meters=()
if ((${#bridge_args[@]} > 0)); then
    rm -rf "${RFCOMM_DIR}"
    start_fatal "RFCOMM bridge" python "${launcher_dir}/rd_usb_rfcomm_bridge.py" --link-dir "${RFCOMM_DIR}" "${bridge_args[@]}"
    for _ in {1..50}; do
        [[ -L "${RFCOMM_DIR}/rfcomm$((${#rfcomm_macs[@]} - 1))" ]] && break
        sleep 0.1
    done
    index=0
    for mac in "${rfcomm_macs[@]}"; do
        if [[ -L "${RFCOMM_DIR}/rfcomm${index}" ]]; then
            bridged_macs+=("${mac^^}")
            watchdog_meters+=(--meter "${index}=${mac^^}")
        else
            log "${mac} has no port at ${RFCOMM_DIR}/rfcomm${index}; see the bridge's log above."
        fi
        index=$((index + 1))
    done
fi
# Published as TXT "meters": which meters this server holds, for the integration's handover.
meters="$(IFS=,; echo "${bridged_macs[*]}")"

# A UM meter accepts one RFCOMM link. RD_AUTOCONNECT=true/false sets rd-usb's "Connect
# automatically" option before it starts; empty keeps whatever its setup page saved. Same for
# RD_SERIAL_TIMEOUT (seconds rd-usb waits for a serial frame).
if ! python "${launcher_dir}/rd_usb_config.py" --data-dir "${DATA_DIR}" \
    --auto-connect "${RD_AUTOCONNECT:-}" --serial-timeout "${RD_SERIAL_TIMEOUT:-}"; then
    log "Could not apply RD_AUTOCONNECT/RD_SERIAL_TIMEOUT; rd-usb's saved settings apply."
fi

# The address the launcher's own helpers reach rd-usb on, as a URL host.
case "${listen}" in
    0.0.0.0 | "") local_host=127.0.0.1 ;;
    :: | "[::]") local_host="[::1]" ;;
    *:*) local_host="[${listen}]" ;;
    *) local_host="${listen}" ;;
esac

# After a dropped link rd-usb gives up and stays disconnected; the watchdog asks it to connect
# again. It follows rd-usb's saved "Connect automatically" option at runtime (so an empty
# RD_AUTOCONNECT keeps the setup page in charge), and only for the bridged meters. It starts
# before rd-usb, so it notes where rd-usb's log ends before rd-usb's own auto-connect begins.
if [[ "${RD_RECONNECT:-true}" == true && "${RD_AUTOCONNECT:-}" != false ]] && ((${#watchdog_meters[@]} > 0)); then
    log "Starting the reconnect watchdog."
    start_fatal "reconnect watchdog" python "${launcher_dir}/rd_usb_watchdog.py" --url "http://${local_host}:${port}/" \
        --data-dir "${DATA_DIR}" --dev-dir "${RFCOMM_DIR}" "${watchdog_meters[@]}"
    sleep 1
fi

args=("${port}" --listen "${listen}" --daemon --data-dir "${DATA_DIR}")
if [[ -n "${RD_ON_RECEIVE:-}" ]]; then
    args+=(--on-receive "${RD_ON_RECEIVE}" --on-receive-interval "${RD_ON_RECEIVE_INTERVAL:-60}")
fi
rd_usb_version="$(cat /opt/rd-usb/version.txt 2>/dev/null || echo unknown)"
rd_usb_version="${rd_usb_version#v}"
log "Starting rd-usb ${rd_usb_version} on ${listen}:${port}."
# rd-usb writes on-receive payload files into its working directory.
cd /tmp
start_fatal rd-usb setsid python /opt/rd-usb/web.py "${args[@]}"
rd_usb_pid="${fatal_pids[-1]}"

start_mdns() {
    # zeroconf is not in the upstream image; install it once into the data volume, hash-checked,
    # per Python version so an image update with a newer Python does not load incompatible wheels.
    local deps requirements="${launcher_dir}/requirements.txt" stamp
    deps="${DATA_DIR}/.pydeps/py$(python -c 'import sys; print(f"{sys.version_info[0]}.{sys.version_info[1]}")')"
    stamp="$(sha256sum "${requirements}" | cut -d' ' -f1)"
    if [[ "$(cat "${deps}/.requirements.sha256" 2>/dev/null)" != "${stamp}" ]]; then
        log "Installing zeroconf into ${deps} for mDNS."
        # pip runs in its own process group and is killed with this helper, so a stop does not
        # wait for (or orphan) a running install.
        local pip_pid status
        rm -rf "${deps}"
        setsid pip install --quiet --disable-pip-version-check --root-user-action=ignore \
            --require-hashes --target "${deps}" -r "${requirements}" &
        pip_pid=$!
        trap 'kill -TERM -- "-${pip_pid}" 2>/dev/null; exit 143' TERM INT
        wait "${pip_pid}"
        status=$?
        trap - TERM INT
        if ((status != 0)); then
            log "Could not install zeroconf; rd-usb runs without mDNS advertising."
            return
        fi
        printf '%s' "${stamp}" > "${deps}/.requirements.sha256"
    fi
    local address_args=()
    case "${listen}" in
        0.0.0.0 | :: | "") ;;
        *) address_args=(--address "${listen}") ;;
    esac
    exec env PYTHONPATH="${deps}" python "${launcher_dir}/rd_usb_mdns.py" --port "${port}" --path / \
        --version "${rd_usb_version}" --meters "${meters}" "${address_args[@]}" \
        --name "${RD_MDNS_NAME:-rd-usb on $(hostname)}"
}
if [[ "${RD_MDNS:-true}" == true ]]; then
    # Best effort and outside the fatal set: mDNS failing must not stop rd-usb.
    start_mdns &
    helper_pids+=("$!")
fi

set +e
bluetoothd_restarts=0
died=""
status=0
while [[ "${stopping}" != true ]]; do
    waiting=("${fatal_pids[@]}")
    [[ -n "${bluetoothd_pid}" ]] && waiting+=("${bluetoothd_pid}")
    died=""
    wait -n -p died "${waiting[@]}"
    status=$?
    [[ "${stopping}" == true ]] && break
    if [[ "${own_bluetooth}" == true && "${died}" == "${bluetoothd_pid}" ]]; then
        bluetoothd_pid=""
        if ((bluetoothd_restarts >= BLUETOOTHD_RESTARTS)); then
            log "bluetoothd exited (status ${status}) ${BLUETOOTHD_RESTARTS} times; stopping the container."
            break
        fi
        bluetoothd_restarts=$((bluetoothd_restarts + 1))
        log "bluetoothd exited (status ${status}); restarting it (${bluetoothd_restarts}/${BLUETOOTHD_RESTARTS})."
        start_bluetoothd
        continue
    fi
    log "${service_names[${died}]:-a service} stopped unexpectedly (exit status ${status}); stopping the container."
    break
done
shutdown
wait
# The multiprocessing child is not our child; give it a moment to close the port.
for _ in {1..50}; do
    [[ -z "${rd_usb_pid}" ]] || ! kill -0 -- "-${rd_usb_pid}" 2>/dev/null && break
    sleep 0.1
done
if [[ "${stopping}" == true ]]; then
    exit 0
fi
exit 1
