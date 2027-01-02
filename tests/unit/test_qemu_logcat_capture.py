"""Whole-run guest logcat capture, wired into the lane's guest lifecycle.

Under TCG the failure of record is system_server being SIGKILLed by the Android
framework Watchdog mid-lane (runs #5-#7). emulator.log is host-side and holds
none of the guest's framework logs, so the death was unattributable. The lane
must therefore start a logcat capture together with the emulator (it retries
until the device is online) and stop it when the guest is stopped.
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "qemu-android"


def _script(name: str) -> str:
    return (SCRIPTS / name).read_text(encoding="utf-8")


def test_start_guest_launches_the_logcat_capture_detached():
    text = _script("start-guest.sh")
    assert "logcat-capture.sh" in text, (
        "start-guest.sh must start the guest logcat capture"
    )
    # It must be detached like the emulator, or it dies with the ssh session.
    assert any(
        "logcat-capture" in line and "setsid" in line
        for line in text.splitlines()
    ) or (
        "LOGCAT_CAPTURE" in text and "setsid nohup" in text
    ), "logcat capture must be started detached (setsid/nohup)"
    assert "LOGCAT_LOG" in text and "LOGCAT_PID" in text


def test_stop_guest_stops_the_logcat_capture_by_pidfile():
    text = _script("stop-guest.sh")
    assert "logcat.pid" in text, "stop-guest.sh must stop the logcat capture"
    assert "kill" in text


def test_logcat_capture_retries_until_the_device_is_online():
    text = _script("logcat-capture.sh")
    # adb logcat exits when the device is not yet up / drops; the loop must
    # keep retrying rather than ending at the first error.
    assert "while :" in text or "while true" in text
    assert "logcat" in text
    assert "sleep" in text


def test_logcat_capture_ignores_sighup_and_writes_its_pid():
    text = _script("logcat-capture.sh")
    assert "trap '' HUP" in text
    assert "PIDFILE" in text


def test_logcat_capture_ends_when_the_guest_is_gone():
    """It must not spin forever after the emulator for its port exits."""
    text = _script("logcat-capture.sh")
    assert "pgrep" in text or "emulator" in text
    assert "break" in text
