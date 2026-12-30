#!/usr/bin/env bash
# Start the QEMU/Android guest for the phone-exit lane.
#
# Headless, no snapshot: the lane must see a guest that boots the app from a
# clean state, and a snapshot would let a previous run's installed app or
# granted VPN consent survive into this one. That is exactly the "not hermetic"
# failure the rail is built to avoid.
#
# Usage:
#   scripts/qemu-android/start-guest.sh [host] [avd] [serial] [results]
set -euo pipefail

HOST="${1-${FIPS_QEMU_HOST-t440}}"
AVD="${2:-${FIPS_QEMU_AVD:-prta-fips-guest}}"
SERIAL="${3:-${PHONE_EXIT_SERIAL:-emulator-5554}}"
RESULTS="${4:-${FIPS_QEMU_RESULTS:-results/qemu-android}}"
case "$HOST" in
    ''|localhost|127.0.0.1)
        remote() { bash -c "$*"; }
        ;;
    *)
        remote() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" -- "$@"; }
        ;;
esac

# Resolve the SDK to an absolute remote path. A literal $HOME in the default
# would be single-quoted by remote() and never expanded on the far side, which
# fails as "No such file or directory" pointing at a path that looks correct.
if [ -z "${FIPS_QEMU_SDK:-}" ]; then
    SDK="$(remote 'echo $HOME')/android-sdk"
else
    SDK="$FIPS_QEMU_SDK"
fi
# TCG boots Android substantially more slowly than KVM; measured cold boots can
# still be starting system services after 20 minutes. Keep the override explicit.
if [ "${FIPS_QEMU_ALLOW_NO_KVM:-}" = "1" ]; then
    ACCEL=off
    DEFAULT_BOOT_TIMEOUT=3600
else
    ACCEL=auto
    DEFAULT_BOOT_TIMEOUT=900
fi
BOOT_TIMEOUT="${FIPS_QEMU_BOOT_TIMEOUT:-$DEFAULT_BOOT_TIMEOUT}"

AVDS="$(remote "'${SDK}/emulator/emulator' -list-avds")" || {
    echo "start-guest: could not list AVDs with ${SDK}/emulator/emulator -list-avds" >&2
    exit 3
}
if ! grep -Fx -- "$AVD" <<<"$AVDS" >/dev/null; then
    echo "start-guest: unknown AVD '${AVD}'; available AVDs: $(tr '\n' ' ' <<<"$AVDS")" >&2
    exit 3
fi

echo "  starting ${AVD} on ${HOST} (headless, cold boot, no snapshot)"
remote "mkdir -p '${RESULTS}'"

# A guest already running would make this run's state ambiguous; stop it first.
remote "PATH='${SDK}/platform-tools:'\$PATH adb -s '${SERIAL}' emu kill >/dev/null 2>&1 || true"

# setsid + nohup: the emulator must outlive this ssh session. -no-window because
# there is no display; -no-snapshot so every run boots the same way; -wipe-data
# because -no-snapshot alone still carries the previous run's userdata image —
# the installed app and any granted VPN consent — into this one. Hermetic means
# the guest this run boots is not the guest the last run left behind.
#
# The port comes from the serial (`emulator-5556` -> 5556). Hardcoding 5554
# booted the wrong guest when the caller asked for another serial, and the
# boot-wait then polled a serial that was never coming up until the 900s timeout.
PORT="${SERIAL#emulator-}"
case "$PORT" in
    ''|*[!0-9]*) echo "start-guest: SERIAL must be emulator-<port>: ${SERIAL}" >&2; exit 2 ;;
esac
remote "setsid nohup '${SDK}/emulator/emulator' -avd '${AVD}' \
    -no-window -no-audio -no-boot-anim -no-snapshot -wipe-data \
    -accel ${ACCEL} -gpu swiftshader_indirect -port ${PORT} \
    > '${RESULTS}/emulator.log' 2>&1 < /dev/null & echo started"

echo "  waiting for the guest to finish booting (timeout ${BOOT_TIMEOUT}s)"
deadline=$(( $(date +%s) + BOOT_TIMEOUT ))
while :; do
    booted=$(remote "PATH='${SDK}/platform-tools:'\$PATH adb -s '${SERIAL}' \
        shell getprop sys.boot_completed 2>/dev/null | tr -d '\r'" || true)
    if [ "$booted" = "1" ]; then
        echo "  boot completed"
        break
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then
        echo "start-guest: guest ${SERIAL} did not boot within ${BOOT_TIMEOUT}s" >&2
        remote "tail -30 '${RESULTS}/emulator.log'" >&2 || true
        exit 5
    fi
    sleep 10
done

remote "PATH='${SDK}/platform-tools:'\$PATH adb -s '${SERIAL}' \
    shell input keyevent 82 >/dev/null 2>&1 || true"
remote "PATH='${SDK}/platform-tools:'\$PATH adb -s '${SERIAL}' devices"
echo "start-guest: ready (${SERIAL})"
