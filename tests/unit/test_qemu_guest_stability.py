"""Framework-stability gate for the no-KVM/TCG QEMU guest.

Boot-readiness is not the same thing as a *usable* guest. Under ``-accel off``
(QEMU TCG) the guest is 10-50x slower than native, so ``system_server``'s main
thread blocks for longer than Android's fixed 60 s Watchdog deadline while the
framework is starting. The Watchdog then SIGKILLs ``system_server`` and zygote
restarts the whole framework:

    W Watchdog: *** WATCHDOG KILLING SYSTEM PROCESS: Blocked in handler on main
                thread (main) for 110s
    W Watchdog: *** GOODBYE!
    I Process : Sending signal. PID: <system_server> SIG: 9
    D Zygote  : begin preload          <- framework restarts

Measured on x280 (2027-01-02, runs #6/#7): the emulator reported
``Boot completed`` and the very next adb call failed with

    adb: failed to install app-debug.apk: cmd: Can't find service: package
    restart-guest.sh: cmd: Can't find service: activity

because ``system_server`` was dead/restarting at that instant. Both runs burned
a full ~60 min cold boot to rediscover it. ``sys.boot_completed`` and even
"window + activity resolve" are *instantaneous* signals; neither says the
framework will still be there when the lane drives it.

The gate that does say so is a *duration*: require the framework to be up with
the same ``system_server`` pid for a continuous window (default 300 s under TCG)
before the lane is allowed to touch the guest. A guest that restarts its
framework every few minutes can never satisfy it, and the failure is reported in
minutes instead of after a full lane run.

These tests run ``start-guest.sh`` against a recording adb double; no emulator is
touched.
"""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "qemu-android"


def _start_guest(tmp_path, *, pids, interval="1", window="2", timeout="6",
                 extra_env=None):
    """Run start-guest.sh against a double simulating a system_server timeline.

    pids : one entry per stability probe — the value ``pidof system_server``
           returns ("" or "none" = the framework is down). The double keys its
           dumpsys answers off the same timeline, so a probe sees a consistent
           guest: framework services resolve exactly when system_server is up.
    """
    sdk = tmp_path / "sdk"
    (sdk / "emulator").mkdir(parents=True)
    (sdk / "platform-tools").mkdir()
    pid_file = tmp_path / "pids.txt"
    pid_file.write_text("\n".join(pids) + "\n", encoding="utf-8")
    count_file = tmp_path / "count"
    calls = tmp_path / "calls.log"

    (sdk / "emulator/emulator").write_text(
        "#!/usr/bin/env bash\n"
        "printf 'emulator %s\\n' \"$*\" >> \"$CALL_LOG\"\n"
        "if [ \"${1:-}\" = \"-list-avds\" ]; then printf 'existing\\n'; fi\n"
        "exit 0\n", encoding="utf-8")

    (sdk / "platform-tools/adb").write_text(f"""#!/usr/bin/env bash
printf 'adb %s\\n' "$*" >> "$CALL_LOG"
COUNT_FILE="{count_file}"
PID_FILE="{pid_file}"
n=$(cat "$COUNT_FILE" 2>/dev/null || echo 0)
case " $* " in
    *" emu kill "*) exit 0 ;;
    *" getprop ro.hw_timeout_multiplier "*) printf '20\\n'; exit 0 ;;
    *" getprop sys.boot_completed "*) printf '\\n'; exit 0 ;;
    *" pidof system_server "*)
        # Only this probe advances the timeline: it is the stability gate's clock.
        n=$((n + 1)); printf '%s' "$n" > "$COUNT_FILE"
        pid=$(sed -n "${{n}}p" "$PID_FILE")
        [ -n "$pid" ] && [ "$pid" != "none" ] && printf '%s\\n' "$pid"
        exit 0 ;;
    *" dumpsys window "*|*" dumpsys activity "*)
        # Readiness (before the stability gate runs) is answered from the boot
        # state, so the boot-wait completes; the stability gate then sees the
        # framework going up and down on the timeline.
        if [ "$n" = 0 ]; then
            printf 'WINDOW MANAGER LAST ANR (dumpsys window lastanr)\\n'; exit 0
        fi
        pid=$(sed -n "${{n}}p" "$PID_FILE")
        if [ -n "$pid" ] && [ "$pid" != "none" ]; then
            printf 'WINDOW MANAGER LAST ANR (dumpsys window lastanr)\\n'
        else
            printf "Can't find service: window\\n"
        fi
        exit 0 ;;
    *" pm list packages "*)
        i=0; while [ $i -lt 223 ]; do printf 'package:com.x%s\\n' "$i"; i=$((i+1)); done
        exit 0 ;;
    *" shell input keyevent "*) exit 0 ;;
    *" devices "*) printf 'List of devices attached\\n'; exit 0 ;;
    *" logcat "*) exit 0 ;;
esac
exit 0
""", encoding="utf-8")

    for exe in (sdk / "emulator/emulator", sdk / "platform-tools/adb"):
        exe.chmod(0o755)

    results = tmp_path / "results"
    env = os.environ.copy()
    env.update({
        "CALL_LOG": str(calls),
        "FIPS_QEMU_HOST": "localhost",
        "FIPS_QEMU_AVD": "existing",
        "FIPS_QEMU_SDK": str(sdk),
        "FIPS_QEMU_RESULTS": str(results),
        "FIPS_QEMU_BOOT_TIMEOUT": "20",
        "FIPS_QEMU_ALLOW_NO_KVM": "1",
        "FIPS_QEMU_STABILITY_INTERVAL": interval,
        "FIPS_QEMU_STABILITY_WINDOW": window,
        "FIPS_QEMU_STABILITY_TIMEOUT": timeout,
    })
    env.update(extra_env or {})
    result = subprocess.run(["bash", str(SCRIPTS / "start-guest.sh")],
                            check=False, capture_output=True, text=True,
                            env=env, timeout=180)
    stability = results / "guest-stability.txt"
    return result, (stability.read_text(encoding="utf-8")
                    if stability.exists() else "")


def test_a_guest_whose_framework_stays_up_is_accepted(tmp_path):
    """The happy path: same system_server pid across the whole window."""
    result, evidence = _start_guest(
        tmp_path, pids=["5317", "5317", "5317", "5317"])
    assert result.returncode == 0, result.stderr + result.stdout
    assert "stable" in result.stdout, result.stdout
    assert "5317" in evidence, evidence


def test_a_framework_that_comes_back_late_is_waited_for(tmp_path):
    """A slow restart is not a failure: wait for the framework to settle.

    This is the difference between the old behaviour (a single instantaneous
    readiness probe, which accepted a guest whose framework died a second later)
    and this gate (a window, which tolerates a restart and then requires the
    guest to stay up).
    """
    result, evidence = _start_guest(
        tmp_path, pids=["none", "none", "9001", "9001", "9001"])
    assert result.returncode == 0, result.stderr + result.stdout
    assert "9001" in evidence


def test_a_framework_that_keeps_restarting_is_refused(tmp_path):
    """The measured failure: system_server SIGKILLed and restarted repeatedly.

    A changing pid means the framework is restarting under the lane; driving it
    would fail at the first install with ``Can't find service: package``. The
    gate must refuse *and* say why, instead of letting the lane discover it.
    """
    result, _ = _start_guest(
        tmp_path, pids=["5317", "5318", "5319", "5320", "5321", "5322"])
    assert result.returncode == 8, (
        f"a restarting framework must be refused (exit 8): rc={result.returncode}\n"
        f"{result.stdout}\n{result.stderr}"
    )
    assert "system_server" in result.stderr, result.stderr
    assert "restart" in result.stderr.lower(), result.stderr


def test_a_framework_that_never_comes_up_is_refused(tmp_path):
    """No pid at all for the whole window: the framework never started."""
    result, _ = _start_guest(
        tmp_path, pids=["none", "none", "none", "none", "none", "none"],
        timeout="3")
    assert result.returncode == 8, result.stderr + result.stdout
    assert "system_server" in result.stderr


def test_the_stability_window_is_recorded_as_evidence(tmp_path):
    """The verdict must be auditable: what was probed, and what came back.

    A bare "stable" is not evidence. The probe history is written next to the
    other run artifacts so a reader can see the pids and how long the framework
    held, without re-running the boot.
    """
    result, evidence = _start_guest(tmp_path, pids=["5317", "5317", "5317"])
    assert result.returncode == 0, result.stderr + result.stdout
    lines = [ln for ln in evidence.splitlines() if ln.startswith("PROBE ")]
    assert len(lines) >= 3, evidence
    assert any("pid=5317" in ln for ln in lines), evidence
    assert any(ln.startswith("STABLE ") for ln in evidence.splitlines()), evidence
