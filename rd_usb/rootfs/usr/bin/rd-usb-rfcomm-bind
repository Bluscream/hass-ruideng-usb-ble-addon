#!/usr/bin/env bash
# Bind RuiDeng UM meters to /dev/rfcomm0, /dev/rfcomm1, ... on RFCOMM channel 1.
#
# UM meters publish no SDP record, so rd-usb's Bluetooth mode cannot find their serial service
# ("Bluetooth service not found"). A bound /dev/rfcommN works instead: pick "<model> Serial" in
# rd-usb's setup with that port. Usage: rd-usb-rfcomm-bind MAC [MAC ...]
#
# Needs CAP_NET_ADMIN (the bind ioctl) and access to character major 216. A binding that already
# points at the same meter is kept, so the node exists when the container starts next time.
set -uo pipefail

readonly RFCOMM_MAJOR=216
# Overridable only so the tests need no writable /dev.
readonly DEV_DIR="${RD_USB_DEV_DIR:-/dev}"
readonly MAC_PATTERN='^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$'
status=0

log() { printf '%s - rfcomm - %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }

index=0
for mac in "$@"; do
    device="${DEV_DIR}/rfcomm${index}"
    if [[ ! "${mac}" =~ ${MAC_PATTERN} ]]; then
        # The index still advances, so list position N always means /dev/rfcommN.
        log "Skipping '${mac}': not a Bluetooth address like 00:16:A6:00:1C:E3."
        status=1
        index=$((index + 1))
        continue
    fi
    mac="${mac^^}"
    # rfcomm exits 0 even when the ioctl fails, so the result is read back with "rfcomm show".
    if [[ "$(rfcomm show "${index}" 2>/dev/null)" != *"${mac}"* ]]; then
        rfcomm release "${index}" >/dev/null 2>&1
        rfcomm bind "${index}" "${mac}" 1
        if [[ "$(rfcomm show "${index}" 2>/dev/null)" != *"${mac}"* ]]; then
            log "Could not bind ${device} to ${mac} (needs CAP_NET_ADMIN and RFCOMM TTY support)."
            status=1
            index=$((index + 1))
            continue
        fi
    fi
    # The kernel creates the node in the host's /dev; a container with its own /dev needs a copy.
    if [[ ! -e "${device}" ]] && ! mknod "${device}" c "${RFCOMM_MAJOR}" "${index}"; then
        log "Bound ${mac}, but ${device} does not exist in this container and could not be created."
        status=1
    else
        log "${device} -> ${mac}"
    fi
    index=$((index + 1))
done
exit "${status}"
