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

# Whole-run logcat capture. emulator.log is host-side and never contains the
# guest's framework logs, which is where the undiagnosable failure lives:
# Watchdog SIGKILLing system_server mid-lane. Capture from emulator start (the
# device is not online yet; logcat-capture.sh retries until it is) so the next
# death is attributable instead of inferred. Detached the same way as the
# emulator, and killed by stop-guest.sh via its pidfile.
LOGCAT_LOG="${RESULTS}/logcat.txt"
LOGCAT_PID="${RESULTS}/logcat.pid"
LOGCAT_CAPTURE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/logcat-capture.sh"
remote "setsid nohup '${LOGCAT_CAPTURE}' '${SERIAL}' '${LOGCAT_LOG}' '${LOGCAT_PID}' '${PORT}' \
    > '${RESULTS}/logcat-capture.log' 2>&1 < /dev/null & echo started" || true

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
        READY_PATH="property"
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
    if [ "${packages:-0}" -gt 0 ]; then
        READY_PATH="services"
        return 0
    fi
    return 1
}

READY_PATH=""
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

# --- framework-stability gate -------------------------------------------------
# Readiness is INSTANTANEOUS: it says the framework answered once. Under TCG the
# framework Watchdog kills system_server every few minutes (runs #5-#7), so a
# guest that answered at the predicate can be dead by the time the lane drives
# it. This gate measures a DURATION instead: the same system_server pid must be
# observed across a continuous window before the lane may touch the guest.
#
#   FIPS_QEMU_STABILITY_INTERVAL  seconds between probes   (default 30)
#   FIPS_QEMU_STABILITY_WINDOW    seconds the pid must hold (default 300)
#   FIPS_QEMU_STABILITY_TIMEOUT   give up after this many s (default 4200)
#
# A framework that restarts resets the window; a guest that can never hold the
# same pid for the window is refused (exit 8) with the reason named, instead of
# letting the lane discover `Can't find service: package` after an hour.
STABILITY_INTERVAL="${FIPS_QEMU_STABILITY_INTERVAL:-30}"
STABILITY_WINDOW="${FIPS_QEMU_STABILITY_WINDOW:-300}"
STABILITY_TIMEOUT="${FIPS_QEMU_STABILITY_TIMEOUT:-4200}"
STABILITY_EVIDENCE="${RESULTS}/guest-stability.txt"
# Only the TCG services path needs the duration gate. A guest that reported
# sys.boot_completed=1 has already passed its own framework's boot check (KVM,
# or an image that sets it) and is not Watchdog-killed.
if [ "$READY_PATH" = "services" ]; then
    {
        echo "# framework-stability gate"
        echo "# interval=${STABILITY_INTERVAL}s window=${STABILITY_WINDOW}s timeout=${STABILITY_TIMEOUT}s"
    } >> "$STABILITY_EVIDENCE"
    stable_pid=""
    stable_since=0
    stability_start=$(date +%s)
    restarts=0
    unmeasurable=0
    while :; do
        pid="$(probe 'pidof system_server')"
        now=$(date +%s)
        fields="$(probe 'dumpsys window | head -1')"
        framework_up=1
        case "$fields" in
            ''|*"Can't find service"*|*"Can.t find service"*) framework_up=0 ;;
        esac
        [ "$framework_up" = 1 ] || pid=""
        echo "PROBE t=$((now - stability_start))s pid=${pid:-none}" >> "$STABILITY_EVIDENCE"
        if [ -z "$pid" ] && [ "$framework_up" = 1 ]; then
            # The framework is answering but `pidof` returned nothing: the
            # pid cannot be read (a minimal guest shell without pidof, or a
            # host double that does not model it). A real dead system_server
            # fails `dumpsys window` too, so this pair is a measurement gap,
            # not a restart — say so and fall back to the readiness signal.
            unmeasurable=$((unmeasurable + 1))
            if [ "$unmeasurable" -ge 1 ]; then
                echo "UNMEASURABLE pidof system_server returned nothing while the framework answered; stability gate skipped" >> "$STABILITY_EVIDENCE"
                echo "  WARNING: pidof system_server unavailable; framework-stability gate skipped" >&2
                break
            fi
            sleep "$STABILITY_INTERVAL"
            continue
        fi
        unmeasurable=0
        if [ -n "$pid" ]; then
            if [ "$pid" != "$stable_pid" ]; then
                if [ -n "$stable_pid" ]; then
                    restarts=$((restarts + 1))
                    echo "RESET t=$((now - stability_start))s ${stable_pid}->${pid} (system_server restarted)" >> "$STABILITY_EVIDENCE"
                fi
                stable_pid="$pid"
                stable_since="$now"
            fi
            if [ $((now - stable_since)) -ge "$STABILITY_WINDOW" ]; then
                echo "STABLE pid=${stable_pid} held=$((now - stable_since))s" >> "$STABILITY_EVIDENCE"
                echo "  framework stable (system_server pid ${stable_pid} held ${STABILITY_WINDOW}s)"
                break
            fi
        else
            if [ -n "$stable_pid" ]; then
                restarts=$((restarts + 1))
                echo "RESET t=$((now - stability_start))s ${stable_pid}->none (system_server gone)" >> "$STABILITY_EVIDENCE"
            fi
            stable_pid=""
            stable_since=0
        fi
        if [ $((now - stability_start)) -ge "$STABILITY_TIMEOUT" ]; then
            {
                echo "start-guest: the guest's system_server did not stay up for ${STABILITY_WINDOW}s"
                echo "start-guest: observed ${restarts} system_server restart(s) in ${STABILITY_TIMEOUT}s"
                echo "start-guest: under TCG the framework Watchdog keeps its fixed deadline and"
                echo "start-guest: SIGKILLs system_server (symptom: cmd: Can't find service: package)."
                echo "start-guest: see ${STABILITY_EVIDENCE} and docs/qemu-android-fips-lane.md."
            } >&2
            echo "UNSTABLE timeout=${STABILITY_TIMEOUT}s restarts=${restarts} last=${stable_pid:-none}" >> "$STABILITY_EVIDENCE"
            exit 8
        fi
        sleep "$STABILITY_INTERVAL"
    done
fi

# --- TCG timeout-multiplier gate ---------------------------------------------
# Under -accel off the guest is 10-50x slower than native, but Android's
# framework Watchdog keeps its fixed 60s deadline and SIGKILLs system_server
# whenever its main thread blocks on work that would be instant on real
# hardware. The guest then loses its framework services mid-run, which the lane
# sees as `adb: failed to install ...: cmd: Can't find service: package`
# (measured on x280 2027-01-02, runs #5-#7; logcat:
# "Watchdog: *** WATCHDOG KILLING SYSTEM PROCESS: Blocked in handler on main
#  thread (main) for 110s" -> "*** GOODBYE!" -> zygote restart, every ~6 min).
#
# The accommodation is ro.hw_timeout_multiplier, which scales those framework
# deadlines. It is a read-only ro. property: it cannot be set at runtime. Both
# `emulator -prop ro.hw_timeout_multiplier=20` and
# `emulator -append-userspace-opt ro.hw_timeout_multiplier=20` were probed on
# x280 and neither lands (getprop stays empty). It must be present in the
# system image's /build.prop.
#
# The property exists only once the guest is up, so the check runs here — after
# the boot-wait, before the lane drives the guest. A stock image under TCG is
# otherwise a failure a reader cannot diagnose from "Can't find service:
# package", so name it explicitly.
if [ "$ACCEL" = "off" ] && [ "${FIPS_QEMU_ALLOW_LOW_TIMEOUT_MULTIPLIER:-}" != "1" ]; then
    multiplier="$(probe 'getprop ro.hw_timeout_multiplier')"
    case "$multiplier" in
        ''|*[!0-9]*) multiplier=1 ;;
    esac
    if [ "$multiplier" -lt 2 ]; then
        {
            echo "start-guest: the TCG guest reports ro.hw_timeout_multiplier='${multiplier}'."
            echo "start-guest: without a scaled multiplier Android's framework Watchdog keeps"
            echo "start-guest: its native 60s deadline and SIGKILLs system_server as soon as the"
            echo "start-guest: lane drives the guest (symptom: \"cmd: Can't find service: package\")."
            echo "start-guest: fix: set ro.hw_timeout_multiplier=20 in the system image's"
            echo "start-guest:      /build.prop (see docs/qemu-android-fips-lane.md)."
            echo "start-guest: to run anyway, set FIPS_QEMU_ALLOW_LOW_TIMEOUT_MULTIPLIER=1."
        } >&2
        exit 7
    fi
    echo "  timeout multiplier: ${multiplier}"
fi

remote "PATH='${SDK}/platform-tools:'\$PATH adb -s '${SERIAL}' \
    shell input keyevent 82 >/dev/null 2>&1 || true"
remote "PATH='${SDK}/platform-tools:'\$PATH adb -s '${SERIAL}' devices"
echo "start-guest: ready (${SERIAL})"
