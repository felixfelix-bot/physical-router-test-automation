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

# A single adb shell probe, evaluated on the guest. $1 is the guest-side shell
# command; its stdout is captured with CR stripped. Kept as one helper so every
# probe below shares identical PATH/serial/quoting.
probe() {
    remote "PATH='${SDK}/platform-tools:'\$PATH adb -s '${SERIAL}' shell $1 2>/dev/null" \
        | tr -d '\r'
}

# guest_ready: a decoupled boot-readiness predicate.
#
# The sdk_gphone64_x86_64-userdebug Android-14 image NEVER sets
# sys.boot_completed under TCG (-accel off) — the property stays empty even
# once the framework is fully up. A boot-wait that accepts only booted=="1"
# therefore spins to BOOT_TIMEOUT and exits 5 on a guest that is ready and
# usable (measured on x280: working framework at ~3500s, property still empty
# at the 3600s deadline).
#
# So readiness is two independent, complete signals:
#   fast path — sys.boot_completed == 1 (KVM and images that set it), OR
#   TCG path  — the framework's core services are actually registered with
#               ServiceManager: `dumpsys window` AND `dumpsys activity` both
#               resolve (not "Can't find service") AND `pm list packages` is
#               non-empty.
#
# Requiring the window/activity SERVICES, not just `pm list packages`, is
# deliberate: PackageManager can serve 223 packages while WindowManager and
# ActivityManager are still unregistered (startOtherServices has not finished).
# That half-up guest would fail the lane's install/drive steps, so a pm-only
# probe would wrongly report it ready. Window+activity resolving means
# system_server finished registering the services the lane actually drives.
guest_ready() {
    # fast path
    if [ "$(probe 'getprop sys.boot_completed')" = "1" ]; then
        return 0
    fi
    # TCG path: property empty; require the real framework services. dumpsys
    # exits non-zero when a service is unregistered, so the command failing is
    # itself the "not ready" signal; the grep guards builds that print "Can't
    # find service" on stdout with a zero exit.
    local window activity packages
    window="$(probe 'dumpsys window | head -1')"
    case "$window" in ''|*"Can't find service"*|*"Can.t find service"*) return 1 ;; esac
    activity="$(probe 'dumpsys activity | head -1')"
    case "$activity" in ''|*"Can't find service"*|*"Can.t find service"*) return 1 ;; esac
    packages="$(probe 'pm list packages | wc -l' | tr -dc '0-9')"
    [ "${packages:-0}" -gt 0 ]
}

while :; do
    if guest_ready; then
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
