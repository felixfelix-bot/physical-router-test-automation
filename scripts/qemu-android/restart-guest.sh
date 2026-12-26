#!/usr/bin/env bash
# Restart-recovery hook for the phone-exit lane.
#
# Force-stops the client on the guest and brings it back, then reports the state
# it came back in. The card asks for a restart-recovery hook, not a restart
# claim: this script produces the observation, the test decides whether the
# observation is acceptable.
#
# It deliberately does NOT restart a router. A guest restart is the client-side
# recovery the QEMU venue can honestly exercise.
#
# Usage:
#   scripts/qemu-android/restart-guest.sh <serial> [package]
#   scripts/qemu-android/restart-guest.sh            # env-selected guest
#
# Prints KEY=VALUE lines for the test to parse:
#   RESTART_BEFORE=<pid or empty>
#   RESTART_AFTER=<pid or empty>
#   RESTART_SAME_PID=<true|false>
#   RESTART_ELAPSED_MS=<int>
set -euo pipefail

SERIAL="${1:-${PHONE_EXIT_SERIAL:-emulator-5554}}"
PACKAGE="${2:-${PHONE_EXIT_PACKAGE:-org.fips.android.phoneexitdemo}}"
ADB="${FIPS_QEMU_ADB:-adb}"

adb_() { "$ADB" -s "$SERIAL" "$@"; }

before=$(adb_ shell pidof "$PACKAGE" 2>/dev/null | tr -d '\r' || true)
start_ms=$(date +%s%3N)

adb_ shell am force-stop "$PACKAGE"
# Wait for the process to actually go, so "after" cannot be the same process
# still dying.
for _ in $(seq 1 20); do
    [ -z "$(adb_ shell pidof "$PACKAGE" 2>/dev/null | tr -d '\r')" ] && break
    sleep 0.5
done

adb_ shell monkey -p "$PACKAGE" -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1 || \
    adb_ shell am start -n "$PACKAGE/org.fips.android.MainActivity" >/dev/null 2>&1 || true

for _ in $(seq 1 40); do
    after=$(adb_ shell pidof "$PACKAGE" 2>/dev/null | tr -d '\r' || true)
    [ -n "$after" ] && break
    sleep 0.5
done
after="${after:-}"
end_ms=$(date +%s%3N)

echo "RESTART_BEFORE=${before}"
echo "RESTART_AFTER=${after}"
if [ -n "$before" ] && [ "$before" = "$after" ]; then
    echo "RESTART_SAME_PID=true"
else
    echo "RESTART_SAME_PID=false"
fi
echo "RESTART_ELAPSED_MS=$(( end_ms - start_ms ))"
