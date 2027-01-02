"""Guest timeout-multiplier gate for the no-KVM/TCG QEMU guest.

Why this exists (measured on x280, 2027-01-02, runs #5-#7):

Under ``-accel off`` (QEMU TCG) the guest is 10-50x slower than native. Android's
framework Watchdog uses a *fixed* deadline (60 s) that does not know it is running
emulated, so it kills ``system_server`` whenever its main thread blocks on work
that would be instant on real hardware:

    W Watchdog: *** WATCHDOG KILLING SYSTEM PROCESS: Blocked in handler on main
                thread (main) for 110s
    W Watchdog: *** GOODBYE!
    I Process : Sending signal. PID: <system_server> SIG: 9
    D Zygote  : begin preload          <- framework restarts, loop repeats

The guest then doom-loops: it can look "ready" for a moment (``dumpsys window``
resolves, ``pm list packages`` = 223) and lose the framework services seconds
later, which surfaces in the lane as

    adb: failed to install app-debug.apk: cmd: Can't find service: package
    restart-guest.sh: cmd: Can't find service: activity

Three lane runs burned ~1 h each discovering this *after* a full cold boot. The
boot itself is fine; the failure only shows up once the lane drives the guest.

The standard accommodation (``ro.hw_timeout_multiplier``, read by
``android.os.Build.HW_TIMEOUT_MULTIPLIER``) scales those framework deadlines. It
is a read-only ``ro.`` property, so it CANNOT be set at runtime:

  * ``emulator -prop ro.hw_timeout_multiplier=20``        -> does not land
    (probed on x280 2027-01-02; ``getprop`` stayed empty)
  * ``emulator -append-userspace-opt ro.hw_timeout_multiplier=20`` -> does not
    land either (same probe)

It must be present in the system image's ``/build.prop``. Until an image carrying
it is provisioned, a TCG guest is *known-unreliable*.

The property cannot be read before the guest is up, so the check runs as soon as
the guest reports ready and BEFORE the lane drives it. That converts a confusing
post-boot failure — ``Can't find service: package`` after an hour of cold boot,
which reads like a lane bug — into an explicit, actionable diagnosis that names
the missing property and the fix.

These tests run ``start-guest.sh`` against recording doubles and never touch a
real emulator.
"""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "qemu-android"


def _start_guest(tmp_path, *, multiplier, window=True, activity=True,
                 packages=223, allow_no_kvm="1", override="",
                 timeout="20"):
    """Run start-guest.sh with an adb double that simulates one boot state.

    multiplier : value returned by `getprop ro.hw_timeout_multiplier`
                 ("" = the property is unset, i.e. the stock image)
    """
    sdk = tmp_path / "sdk"
    (sdk / "emulator").mkdir(parents=True)
    (sdk / "platform-tools").mkdir()
    calls = tmp_path / "calls.log"

    (sdk / "emulator/emulator").write_text(
        "#!/usr/bin/env bash\n"
        "printf 'emulator %s\\n' \"$*\" >> \"$CALL_LOG\"\n"
        "if [ \"${1:-}\" = \"-list-avds\" ]; then printf 'existing\\n'; fi\n"
        "exit 0\n", encoding="utf-8")

    (sdk / "platform-tools/adb").write_text(f"""#!/usr/bin/env bash
printf 'adb %s\\n' "$*" >> "$CALL_LOG"
case " $* " in
    *" emu kill "*) exit 0 ;;
    *" getprop ro.hw_timeout_multiplier "*)
        printf '{multiplier}\\n'; exit 0 ;;
    *" getprop sys.boot_completed "*)
        printf '\\n'; exit 0 ;;
    *" dumpsys window "*)
        if [ "{1 if window else 0}" = "1" ]; then
            printf 'WINDOW MANAGER LAST ANR (dumpsys window lastanr)\\n'
        else
            printf "Can't find service: window\\n"
        fi
        exit 0 ;;
    *" dumpsys activity "*)
        if [ "{1 if activity else 0}" = "1" ]; then
            printf 'ACTIVITY MANAGER LRU PROCESSES (dumpsys activity lru)\\n'
        else
            printf "Can't find service: activity\\n"
        fi
        exit 0 ;;
    *" pm list packages "*)
        i=0; while [ $i -lt {packages} ]; do printf 'package:com.x%s\\n' "$i"; i=$((i+1)); done
        exit 0 ;;
    *" shell input keyevent "*) exit 0 ;;
    *" devices "*) printf 'List of devices attached\\n'; exit 0 ;;
esac
exit 0
""", encoding="utf-8")

    for exe in (sdk / "emulator/emulator", sdk / "platform-tools/adb"):
        exe.chmod(0o755)

    env = os.environ.copy()
    env.update({
        "CALL_LOG": str(calls),
        "FIPS_QEMU_HOST": "localhost",
        "FIPS_QEMU_AVD": "existing",
        "FIPS_QEMU_SDK": str(sdk),
        "FIPS_QEMU_RESULTS": str(tmp_path / "results"),
        "FIPS_QEMU_BOOT_TIMEOUT": timeout,
        "FIPS_QEMU_ALLOW_NO_KVM": allow_no_kvm,
    })
    if override:
        env["FIPS_QEMU_ALLOW_LOW_TIMEOUT_MULTIPLIER"] = override
    result = subprocess.run(["bash", str(SCRIPTS / "start-guest.sh")],
                            check=False, capture_output=True, text=True,
                            env=env, timeout=180)
    return result


def test_tcg_guest_without_timeout_multiplier_fails_fast(tmp_path):
    """The stock image under TCG is known-doomed: say so in minutes.

    ``ro.hw_timeout_multiplier`` unset (or 1) means the framework Watchdog keeps
    its native deadline and will SIGKILL system_server once the lane starts
    driving the guest. Failing here costs seconds; discovering it after a 1-hour
    cold boot cost three lane runs on x280.
    """
    result = _start_guest(tmp_path, multiplier="")
    assert result.returncode == 7, (
        "a TCG guest without a timeout multiplier must fail fast (exit 7), "
        f"not boot: rc={result.returncode}\n{result.stdout}\n{result.stderr}"
    )
    assert "ro.hw_timeout_multiplier" in result.stderr, (
        "the failure must name the missing property: " + result.stderr
    )
    assert "FIPS_QEMU_ALLOW_LOW_TIMEOUT_MULTIPLIER" in result.stderr, (
        "the failure must name the opt-out for a deliberate low-multiplier run: "
        + result.stderr
    )


def test_tcg_guest_with_multiplier_one_fails_fast(tmp_path):
    """An explicit 1 is the same hazard as unset — the native deadline."""
    result = _start_guest(tmp_path, multiplier="1")
    assert result.returncode == 7, (
        f"multiplier=1 is not an accommodation: rc={result.returncode}\n"
        f"{result.stdout}\n{result.stderr}"
    )


def test_tcg_guest_with_scaled_multiplier_is_accepted(tmp_path):
    """A patched image (multiplier >= 2) is the supported TCG configuration."""
    result = _start_guest(tmp_path, multiplier="20")
    assert result.returncode == 0, (
        f"a scaled timeout multiplier must be accepted: rc={result.returncode}\n"
        f"{result.stdout}\n{result.stderr}"
    )


def test_low_multiplier_optout_allows_a_deliberate_run(tmp_path):
    """The gate is a guard-rail, not a lock: an explicit opt-out proceeds.

    Needed for the one legitimate case — measuring the failure itself, or an
    image that sets the multiplier through a channel the probe cannot see.
    """
    result = _start_guest(tmp_path, multiplier="", override="1")
    assert result.returncode == 0, (
        f"the documented opt-out must permit the run: rc={result.returncode}\n"
        f"{result.stdout}\n{result.stderr}"
    )


def test_accelerated_guest_skips_the_multiplier_gate(tmp_path):
    """KVM guests are native-speed; the multiplier is irrelevant there."""
    result = _start_guest(tmp_path, multiplier="", allow_no_kvm="")
    assert result.returncode == 0, (
        f"an accelerated guest must not be gated: rc={result.returncode}\n"
        f"{result.stdout}\n{result.stderr}"
    )
