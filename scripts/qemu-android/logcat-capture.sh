#!/usr/bin/env bash
# Whole-run logcat capture for the QEMU/Android guest.
#
# The emulator's own log (emulator.log) is host-side and does not contain the
# guest's framework logs. Under TCG the failure of record is system_server
# being Watchdog-killed mid-lane (runs #5-#7); that is only attributable from
# logcat, so capture it from emulator start for the whole run and keep it in
# the run evidence.
#
# adb logcat exits when the device drops (a framework restart or adb reset), so
# the capture retries instead of ending at the first hiccup. It ends when the
# emulator for this port is gone — the same lifetime as the guest it watches.
#
# Usage: logcat-capture.sh <serial> <logfile> <pidfile> [emulator-port]
set -u

SERIAL="${1:?serial}"
LOG="${2:?logfile}"
PIDFILE="${3:?pidfile}"
PORT="${4:-${SERIAL#emulator-}}"
ADB="${FIPS_QEMU_ADB:-adb}"

# Detach from the caller's process group so the capture outlives the ssh/shell
# command that started it, and ignore SIGHUP for the same reason.
trap '' HUP

printf '%s\n' "$$" > "$PIDFILE"
trap 'rm -f "$PIDFILE"' EXIT

while :; do
    "$ADB" -s "$SERIAL" logcat -b main,system,crash -v time >> "$LOG" 2>&1
    # Stop when the guest we are watching is gone: pgrep matches the emulator
    # process's own `-port <n>` argument.
    if ! pgrep -f -- "-port ${PORT}( |\$)" >/dev/null 2>&1; then
        break
    fi
    sleep "${FIPS_QEMU_LOGCAT_RETRY:-5}"
done
