"""Offline guards on the QEMU-lane shell scripts.

The lane's shell entry points are the only place where a bug can reach a real
host: they ssh, they `rm`, they boot emulators. These tests do not run them
against a host; they pin the handful of properties a cold review found were
only *claimed* (hermetic guest, safe cleanup, request counting) and that a
later edit could quietly undo.

Each test here corresponds to a finding from the cross-family review of PR #20.
"""
import os
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "qemu-android"


def _script(name: str) -> str:
    return (SCRIPTS / name).read_text(encoding="utf-8")


# --- BLOCKER: cleanup must remove the run tree, never its parent -------------

def test_run_lane_cleanup_deletes_only_the_run_tree_not_its_parent():
    """`rm -rf '$(dirname "$REMOTE_TREE")'` is `rm -rf $HOME` on the lane host.

    A cold review of the first revision found exactly that: the cleanup after
    evidence collection removed the remote *home directory*, taking the SDK,
    the AVD, the venv and ~/.ssh/authorized_keys with it. That is also the
    real explanation for "the SSH key was revoked mid-run" — the lane deleted
    it. The tree itself is the only thing the lane created and the only thing
    it may remove.
    """
    text = _script("run-lane.sh")
    for line in text.splitlines():
        if "rm -rf" in line:
            assert "dirname" not in line, (
                "cleanup must not delete the parent of REMOTE_TREE: " + line.strip()
            )
            assert "REMOTE_TREE" in line, (
                "the only path the lane may delete is its own run tree: "
                + line.strip()
            )


def test_run_lane_collects_evidence_before_deleting_and_fails_on_a_bad_rsync():
    """A green run with no local artifacts is a lost run, not a pass.

    The remote copy is deleted right after collection, so a silently failed
    rsync makes the evidence unrecoverable. Collection failure must be fatal.
    """
    text = _script("run-lane.sh")
    collect = [ln for ln in text.splitlines() if "rsync" in ln and "$REMOTE_TREE" in ln]
    assert collect, "run-lane.sh must collect the remote results tree"
    assert any("|| true" not in ln for ln in collect), (
        "evidence collection must not swallow its exit status"
    )
    # and it must happen before the cleanup line
    lines = text.splitlines()
    collect_idx = max(i for i, ln in enumerate(lines)
                      if "rsync" in ln and "$REMOTE_TREE" in ln)
    clean_idx = max(i for i, ln in enumerate(lines) if "rm -rf" in ln)
    assert collect_idx < clean_idx


# --- HIGH: the hermetic claim must actually be implemented -------------------


def _start_guest_with_stubs(tmp_path, *, host="localhost", avd="existing",
                            timeout="1", allow_no_kvm="1"):
    """Run start-guest.sh with recording doubles for its external commands."""
    sdk = tmp_path / "sdk"
    bin_dir = tmp_path / "bin"
    (sdk / "emulator").mkdir(parents=True)
    (sdk / "platform-tools").mkdir()
    bin_dir.mkdir()
    calls = tmp_path / "calls.log"

    (bin_dir / "ssh").write_text(r"""#!/usr/bin/env bash
printf 'ssh %s\n' "$*" >> "$CALL_LOG"
if [ "$*" = "-- 'echo \$HOME'" ]; then
    printf '%s\n' "$HOME"
    exit 0
fi
if [[ "$*" == *"-list-avds"* ]]; then
    printf 'existing\nother\n'
    exit 0
fi
if [[ "$*" == *"shell getprop sys.boot_completed"* ]]; then
    printf '1\n'
fi
exit 0
""", encoding="utf-8")
    (sdk / "emulator/emulator").write_text("""#!/usr/bin/env bash
printf 'emulator %s\\n' "$*" >> "$CALL_LOG"
if [ "${1:-}" = "-list-avds" ]; then
    printf 'existing\nother\n'
    exit 0
fi
""", encoding="utf-8")
    (sdk / "platform-tools/adb").write_text("""#!/usr/bin/env bash
printf 'adb %s\\n' "$*" >> "$CALL_LOG"
case " $* " in
    *" emu kill "*) exit 0 ;;
    # A ready TCG guest carries a scaled framework timeout (the supported
    # configuration); answering 1 here would make the double describe the
    # stock-image failure the lane's multiplier gate exists to catch.
    *" shell getprop ro.hw_timeout_multiplier "*) printf '20\\n'; exit 0 ;;
    *" shell getprop "*) printf '1\\n'; exit 0 ;;
esac
""", encoding="utf-8")
    for executable in (bin_dir / "ssh", sdk / "emulator/emulator",
                       sdk / "platform-tools/adb"):
        executable.chmod(0o755)

    env = os.environ.copy()
    env.update({
        "PATH": f"{bin_dir}:{env['PATH']}",
        "CALL_LOG": str(calls),
        "FIPS_QEMU_HOST": host,
        "FIPS_QEMU_AVD": avd,
        "FIPS_QEMU_SDK": str(sdk),
        "FIPS_QEMU_RESULTS": str(tmp_path / "results"),
        "FIPS_QEMU_BOOT_TIMEOUT": timeout,
        "FIPS_QEMU_ALLOW_NO_KVM": allow_no_kvm,
    })
    result = subprocess.run(["bash", str(SCRIPTS / "start-guest.sh")],
                            check=False, capture_output=True, text=True, env=env)
    return result, calls.read_text(encoding="utf-8") if calls.exists() else ""


def test_start_guest_runs_locally_and_disables_acceleration(tmp_path):
    for host in ("", "localhost", "127.0.0.1"):
        result, calls = _start_guest_with_stubs(tmp_path / (host or "empty"),
                                                host=host)
        assert result.returncode == 0, result.stderr + result.stdout
        assert "timeout 1s" in result.stdout  # the explicit override still wins
        assert "ssh " not in calls
        assert "-accel off" in calls
        assert "-no-snapshot" in calls and "-wipe-data" in calls


def test_start_guest_keeps_ssh_and_auto_acceleration_for_a_remote_host(tmp_path):
    result, calls = _start_guest_with_stubs(tmp_path, host="t440",
                                            allow_no_kvm="", timeout="")
    assert result.returncode == 0, result.stderr + result.stdout
    assert "ssh -o BatchMode=yes -o ConnectTimeout=10 t440" in calls
    assert "-accel auto" in calls
    assert "-accel off" not in calls
    assert "timeout 900s" in result.stdout


def test_start_guest_uses_a_tcg_boot_timeout_and_names_available_avds(tmp_path):
    result, calls = _start_guest_with_stubs(tmp_path / "timeout", timeout="")
    assert result.returncode == 0, result.stderr + result.stdout
    assert "timeout 3600s" in result.stdout
    assert "ssh " not in calls
    assert "-list-avds" in calls

    result, calls = _start_guest_with_stubs(tmp_path / "bad-avd", avd="missing")
    assert result.returncode != 0
    assert "missing" in result.stderr and "existing" in result.stderr
    assert "other" in result.stderr
    assert "emulator -list-avds" in calls
    assert "emulator -avd" not in calls


def test_start_guest_wipes_user_data_so_no_state_survives_a_run():
    """A shared AVD without -wipe-data carries the previous run's consent.

    `-no-snapshot` only skips snapshot restore; the userdata image (installed
    app, granted VPN consent) still persists between runs. Hermetic means the
    guest this run boots is not the guest the last run left behind.
    """
    text = _script("start-guest.sh")
    assert "-wipe-data" in text, "start-guest.sh must wipe guest userdata per run"
    assert "-no-snapshot" in text


def test_start_guest_derives_the_emulator_port_from_the_serial_not_5554():
    """Hardcoding -port 5554 boots the wrong serial when the caller asked 5556."""
    text = _script("start-guest.sh")
    assert "-port 5554" not in text, "the emulator port must come from SERIAL"
    # The port is derived from the serial in a named variable and that variable
    # is what the emulator is launched with.
    assert re.search(r"PORT=\"\$\{SERIAL#emulator-\}\"", text), (
        "start-guest.sh must derive the emulator port from $SERIAL"
    )
    assert re.search(r"-port\s+\"?\$\{?PORT\b", text), (
        "the emulator must be launched on the derived $PORT"
    )


def test_plan_avd_is_named_as_the_shared_avd_not_a_per_run_path(monkeypatch):
    """plan.avd must say what is actually booted.

    The first revision reported `results/<name>.avd` while run-lane.sh booted
    `$HOME/.android/avd/<name>` — a plan field that described a guest nobody
    started. The plan now names the AVD by name; per-run cleanliness comes
    from -wipe-data, not from a directory that is never created.
    """
    from lib.android_qemu_lane import plan_lane

    monkeypatch.setenv("FIPS_QEMU_LANE", "1")
    monkeypatch.setenv("FIPS_QEMU_HOST", "t440")
    plan = plan_lane()
    assert plan.avd == "prta-fips-guest", plan.avd
    assert "/" not in plan.avd


# --- MEDIUM: request counting must be correct and reachable -----------------

def test_exit_request_count_reports_zero_once_when_the_log_is_empty(tmp_path):
    """`grep -c` prints 0 AND exits 1; `|| echo 0` then prints a second 0."""
    log = tmp_path / "exit-requests.log"
    log.write_text("")
    state = tmp_path / "count"
    env = {
        "PATH": "/usr/bin:/bin",
        "FIPS_QEMU_EXIT_LOG": str(log),
        "FIPS_QEMU_EXIT_STATE": str(state),
    }
    subprocess.run(["bash", str(SCRIPTS / "exit-request-count.sh"), "start"],
                   check=True, env=env, capture_output=True)
    out = subprocess.run(["bash", str(SCRIPTS / "exit-request-count.sh"), "stop"],
                         check=True, env=env, capture_output=True, text=True).stdout
    line = [ln for ln in out.splitlines() if ln.startswith("EXIT_REQUESTS=")]
    assert line == ["EXIT_REQUESTS=0"], out
    # grep -c prints 0 *and* exits 1, so `|| echo 0` appends a second bare 0
    # on its own line. Every line the probe emits must be a KEY=value.
    for out_line in out.splitlines():
        assert "=" in out_line, f"probe emitted a bare value line: {out_line!r}"


def test_exit_request_count_sums_accepted_requests_and_bytes(tmp_path):
    log = tmp_path / "exit-requests.log"
    log.write_text("ACCEPT 1 17\nACCEPT 2 23\n")
    state = tmp_path / "count"
    env = {
        "PATH": "/usr/bin:/bin",
        "FIPS_QEMU_EXIT_LOG": str(log),
        "FIPS_QEMU_EXIT_STATE": str(state),
    }
    subprocess.run(["bash", str(SCRIPTS / "exit-request-count.sh"), "start"],
                   check=True, env=env, capture_output=True)
    # start truncates the log by design (a new window); write the accepts after
    log.write_text("ACCEPT 1 17\nACCEPT 2 23\n")
    out = subprocess.run(["bash", str(SCRIPTS / "exit-request-count.sh"), "stop"],
                         check=True, env=env, capture_output=True, text=True).stdout
    assert "EXIT_REQUESTS=2" in out
    assert "EXIT_BYTES=40" in out
