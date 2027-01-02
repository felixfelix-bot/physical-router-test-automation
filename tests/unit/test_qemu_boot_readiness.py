"""Boot-readiness predicate for the no-KVM/TCG QEMU guest.

Under ``-accel off`` (TCG) the ``sdk_gphone64_x86_64-userdebug`` Android-14
image never sets ``sys.boot_completed`` — the property stays empty even when
the framework is fully up. The original ``start-guest.sh`` boot-wait accepted
only ``booted == "1"``, so on a TCG host it spun to ``BOOT_TIMEOUT`` and exited
5 while the guest sat ready and usable. Measured on x280 (no /dev/kvm): the
guest reached a working framework at ~3500s but ``getprop sys.boot_completed``
was still empty at the 3600s deadline.

The correct readiness signal is a *decoupled* predicate:

  * fast path  — ``sys.boot_completed == 1`` (KVM and images that set it), OR
  * TCG path   — the framework's core services are actually registered with
    ServiceManager: ``dumpsys window`` AND ``dumpsys activity`` both resolve
    (not "Can't find service") AND ``pm list packages`` is non-empty.

Requiring *services*, not just ``pm list packages``, is deliberate. A guest can
have PackageManager serving 223 packages while WindowManager/ActivityManager
are still unregistered — a half-up guest that would fail the lane's install and
drive steps. Accepting a pm-only probe would report that guest as ready; the
predicate must not. This is the conservative reading: ready means the window
service resolves, matching the live probe ``dumpsys window`` -> not-found until
``startOtherServices()`` completes.

These tests run ``start-guest.sh`` against recording doubles and never touch a
real emulator.
"""
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "qemu-android"


def _start_guest(tmp_path, *, boot_completed, window, activity, packages,
                 timeout="3"):
    """Run start-guest.sh with an adb double that simulates one boot state.

    boot_completed : value returned by `getprop sys.boot_completed` ("" = unset)
    window         : True  -> `dumpsys window` resolves; False -> not found
    activity       : True  -> `dumpsys activity` resolves; False -> not found
    packages       : number of lines `pm list packages` emits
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

    # The adb double answers each readiness probe from the simulated state.
    (sdk / "platform-tools/adb").write_text(f"""#!/usr/bin/env bash
printf 'adb %s\\n' "$*" >> "$CALL_LOG"
case " $* " in
    *" emu kill "*) exit 0 ;;
    # A ready TCG guest carries a scaled framework timeout; the boot-readiness
    # tests are about the readiness predicate, not the multiplier gate, so the
    # double reports the supported (patched-image) configuration.
    *" getprop ro.hw_timeout_multiplier "*) printf '20\\n'; exit 0 ;;
    *" getprop sys.boot_completed "*)
        printf '{boot_completed}\\n'; exit 0 ;;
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
        "FIPS_QEMU_ALLOW_NO_KVM": "1",
    })
    result = subprocess.run(["bash", str(SCRIPTS / "start-guest.sh")],
                            check=False, capture_output=True, text=True,
                            env=env, timeout=120)
    return result


def test_boot_completed_property_is_a_ready_fast_path(tmp_path):
    """KVM and property-setting images: boot_completed=1 alone means ready."""
    result = _start_guest(tmp_path, boot_completed="1", window=False,
                          activity=False, packages=0)
    assert result.returncode == 0, result.stderr + result.stdout
    assert "boot completed" in result.stdout or "ready" in result.stdout


def test_tcg_guest_is_ready_when_framework_services_resolve(tmp_path):
    """The no-KVM case: sys.boot_completed is empty forever, but the framework
    is genuinely up once window+activity resolve and pm serves packages.

    This is the failure that burned three lane runs: the guest was usable but
    the lane could not see it and exited 5 at the boot deadline.
    """
    result = _start_guest(tmp_path, boot_completed="", window=True,
                          activity=True, packages=223)
    assert result.returncode == 0, result.stderr + result.stdout


def test_half_up_guest_with_packages_but_no_window_is_not_ready(tmp_path):
    """pm-only is NOT readiness. A guest with PackageManager serving packages
    but WindowManager still unregistered is half-up and must keep waiting —
    accepting it would fail the install/drive steps on a guest that is not
    really booted.
    """
    result = _start_guest(tmp_path, boot_completed="", window=False,
                          activity=True, packages=223, timeout="2")
    assert result.returncode != 0, (
        "a guest with packages but no window service is half-up and must not "
        "be reported ready: " + result.stdout
    )


def test_guest_with_no_property_and_no_services_times_out(tmp_path):
    """Neither signal present: the guest never booted and must time out (exit
    5), not be reported ready.
    """
    result = _start_guest(tmp_path, boot_completed="", window=False,
                          activity=False, packages=0, timeout="2")
    assert result.returncode != 0
    assert "did not boot" in result.stderr or result.returncode == 5
