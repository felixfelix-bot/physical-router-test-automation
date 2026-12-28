#!/usr/bin/env bash
# Stop the QEMU/Android guest for the phone-exit lane.
#
# Safe to call when no guest is running. Never touches a router.
#
# Usage:
#   scripts/qemu-android/stop-guest.sh [host] [serial]
set -euo pipefail

HOST="${1:-${FIPS_QEMU_HOST:-t440}}"
SERIAL="${2:-${PHONE_EXIT_SERIAL:-emulator-5554}}"
remote() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" -- "$@"; }

# Absolute remote SDK path (see start-guest.sh for why $HOME cannot be passed
# through literally).
if [ -z "${FIPS_QEMU_SDK:-}" ]; then
    SDK="$(remote 'echo $HOME')/android-sdk"
else
    SDK="$FIPS_QEMU_SDK"
fi

echo "  stopping ${SERIAL} on ${HOST}"
remote "PATH='${SDK}/platform-tools:'\$PATH adb -s '${SERIAL}' emu kill" 2>/dev/null || true

for _ in $(seq 1 12); do
    if ! remote "PATH='${SDK}/platform-tools:'\$PATH adb devices | grep -q '${SERIAL}'"; then
        echo "  stopped"
        exit 0
    fi
    sleep 5
done

echo "stop-guest: ${SERIAL} still listed after 60s; forcing" >&2
remote "pkill -f \"emulator.*-avd ${SERIAL%%-*}\" || true" 2>/dev/null || true
exit 0
