#!/usr/bin/env bash
# Request-count probe for the phone-exit lane.
#
# Counts requests the *exit side* saw, so "the app said it sent something" is
# never the only witness. The exit in this lane is reached through a listener on
# the lab host; this counts the connections and bytes it accepted during the
# window the test names.
#
# It is a counter, not a tracer: it does not read packet payloads, and it does
# not claim to attribute a request to a buyer. Attribution is the exit's job.
#
# Usage:
#   scripts/qemu-android/exit-request-count.sh start
#   scripts/qemu-android/exit-request-count.sh stop      # prints EXIT_REQUESTS=
#
# Environment:
#   FIPS_QEMU_EXIT_STATE   counter file (default /tmp/prta-exit-count)
#   FIPS_QEMU_EXIT_LOG     where the listener writes (default /tmp/prta-exit.log)
#   FIPS_QEMU_EXIT_PORT    port the listener accepts on (default 19284)
set -euo pipefail

STATE="${FIPS_QEMU_EXIT_STATE:-/tmp/prta-exit-count}"
LOG="${FIPS_QEMU_EXIT_LOG:-/tmp/prta-exit.log}"
PORT="${FIPS_QEMU_EXIT_PORT:-19284}"
ACTION="${1:-stop}"

case "$ACTION" in
  start)
    # The listener is owned by the test process; this only marks the window and
    # truncates the log, so a count cannot include a previous run's traffic.
    # Call it BEFORE the probe is driven: `start` empties the log, so calling
    # it afterwards would erase the accepts it is meant to count.
    : > "$LOG"
    date +%s%3N > "${STATE}.start"
    echo "EXIT_PROBE_WINDOW_START=$(cat "${STATE}.start")"
    echo "EXIT_PROBE_PORT=${PORT}"
    ;;
  stop)
    if [ ! -f "${STATE}.start" ]; then
        echo "exit-request-count: no window was started" >&2
        exit 2
    fi
    # `grep -c` PRINTS 0 and exits 1 when there is no match; `|| echo 0` then
    # appends a second bare 0, so EXIT_REQUESTS became "0\n0". Count in a way
    # that cannot print twice.
    requests=$(grep -c '^ACCEPT ' "$LOG" 2>/dev/null || true)
    requests=${requests:-0}
    bytes=$(awk '/^ACCEPT /{sum+=$3} END{print sum+0}' "$LOG" 2>/dev/null || true)
    bytes=${bytes:-0}
    echo "EXIT_REQUESTS=${requests}"
    echo "EXIT_BYTES=${bytes}"
    echo "EXIT_PROBE_WINDOW_MS=$(( $(date +%s%3N) - $(cat "${STATE}.start") ))"
    ;;
  *)
    echo "usage: $0 {start|stop}" >&2
    exit 2
    ;;
esac
