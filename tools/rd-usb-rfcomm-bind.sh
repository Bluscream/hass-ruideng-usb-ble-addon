#!/usr/bin/env bash
# Bind RuiDeng UM meters to /dev/rfcomm0, /dev/rfcomm1, ... on RFCOMM channel 1.
#
# UM meters publish no SDP record, so rd-usb's Bluetooth mode cannot find their serial service
# ("Bluetooth service not found"). A bound /dev/rfcommN works instead: pick "<model> Serial" in
# rd-usb's setup with that port.
#
#   rd-usb-rfcomm-bind MAC [MAC ...]            (re)bind each to rfcomm<position>
#   rd-usb-rfcomm-bind --release MAC [MAC ...]  release rfcomm<position> if it holds that MAC
#   rd-usb-rfcomm-bind --rebind N MAC           (re)bind rfcommN to MAC only
#   rd-usb-rfcomm-bind --bound MAC [MAC ...]    print "N MAC" for each position bound to its MAC
#
# A bound node does not connect by itself: the link to the meter only exists while a program
# holds the node open. This script never opens it. Every start releases and binds again, because
# a binding kept from an earlier run can be stuck in "disconnecting [tty-attached]" or "closed"
# and then times out every open; stopping releases it.
#
# Only bindings that "rfcomm show N" reports for our own MAC (in any state) are released. A node
# bound to another address belongs to someone else (the host, another container) and is left
# alone, so that position is reported as failed instead.
#
# Needs CAP_NET_ADMIN (the bind ioctl) and access to character major 216.
set -uo pipefail

readonly RFCOMM_MAJOR=216
# Overridable only so the tests need no writable /dev.
readonly DEV_DIR="${RD_USB_DEV_DIR:-/dev}"
readonly MAC_PATTERN='^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$'
status=0

log() { printf '%s - rfcomm - %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >&2; }

# Prints "rfcomm show N", upper-cased; empty when rfcommN is not bound.
show() { local out; out="$(rfcomm show "$1" 2>/dev/null)"; printf '%s' "${out^^}"; }

# True when rfcommN is bound to MAC (upper-case), whatever its state.
holds() { [[ " $(show "$1") " == *" $2 "* ]]; }

# Releases rfcommN if it is bound to MAC; fails if it is bound to another address.
release_ours() {
    local index="$1" mac="$2" current
    current="$(show "${index}")"
    [[ -z "${current}" ]] && return 0
    if [[ " ${current} " != *" ${mac} "* ]]; then
        log "${DEV_DIR}/rfcomm${index} is bound to another device (${current}); leaving it alone."
        return 1
    fi
    rfcomm release "${index}" >/dev/null 2>&1
    if [[ -n "$(show "${index}")" ]]; then
        log "Could not release ${DEV_DIR}/rfcomm${index}."
        return 1
    fi
    log "Released ${DEV_DIR}/rfcomm${index} (${mac})."
}

bind_one() {
    local index="$1" mac="${2^^}" device="${DEV_DIR}/rfcomm$1"
    release_ours "${index}" "${mac}" || return 1
    rfcomm bind "${index}" "${mac}" 1
    # rfcomm exits 0 even when the ioctl fails, so the result is read back with "rfcomm show".
    if ! holds "${index}" "${mac}"; then
        log "Could not bind ${device} to ${mac} (needs CAP_NET_ADMIN and RFCOMM TTY support)."
        return 1
    fi
    # The kernel creates the node in the host's /dev; a container with its own /dev needs a copy.
    # mknod only creates the inode; it does not open the TTY or connect.
    if [[ ! -e "${device}" ]] && ! mknod "${device}" c "${RFCOMM_MAJOR}" "${index}"; then
        log "Bound ${mac}, but ${device} does not exist in this container and could not be created."
        return 1
    fi
    log "${device} -> ${mac}"
}

valid() {
    [[ "$1" =~ ${MAC_PATTERN} ]] && return 0
    log "Skipping '$1': not a Bluetooth address like 00:16:A6:00:1C:E3."
    return 1
}

mode=bind
case "${1:-}" in
    --release | --bound) mode="${1#--}"; shift ;;
    --rebind)
        if [[ $# -ne 3 || ! "$2" =~ ^[0-9]+$ ]] || ! valid "$3"; then
            log "Usage: rd-usb-rfcomm-bind --rebind N MAC"
            exit 2
        fi
        bind_one "$2" "$3"
        exit
        ;;
esac

# List position N always means /dev/rfcommN, also for skipped entries.
index=0
for mac in "$@"; do
    if valid "${mac}"; then
        mac="${mac^^}"
        case "${mode}" in
            bind) bind_one "${index}" "${mac}" || status=1 ;;
            release) release_ours "${index}" "${mac}" || status=1 ;;
            bound) holds "${index}" "${mac}" && printf '%s %s\n' "${index}" "${mac}" ;;
        esac
    elif [[ "${mode}" != bound ]]; then
        status=1
    fi
    index=$((index + 1))
done
exit "${status}"
