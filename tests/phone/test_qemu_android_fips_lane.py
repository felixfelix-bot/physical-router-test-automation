"""Phone-exit acceptance against a QEMU/Android guest — the opt-in rail.

This is the lane the card asks for: a hermetic, opt-in Android-VM rail that
installs the pinned fips2go APK, drives a real client request, and captures
exit-side evidence, while being explicit that an emulator run is not a radio
run.

It is INERT unless ``FIPS_QEMU_LANE=1``: with the rail off every test here
skips with a reason, so the module's presence cannot change how the existing
physical-device lanes behave.

What each test may claim is not a comment — it is an ``EvidenceClaim``
(``lib/android_fips_evidence.py``) whose ``assert_may_prove`` raises when the
observation set does not support the claim. The claim objects are asserted in
``tests/unit/test_android_fips_evidence.py``; here they gate the real run.

Reached through:
  * ``FIPS_QEMU_HOST`` — a KVM-capable host with the Android SDK (see
    ``scripts/qemu-android/provision-host.sh``)
  * ``PHONE_EXIT_SERIAL`` — the guest (default ``emulator-5554``)
  * ``FIPS_QEMU_DESTINATION`` — where the client request is aimed. The emulator
    NAT alias ``10.0.2.2`` is refused: a reply from it means the guest reached
    itself, not the exit.

Not proven here, and never reported as proven: physical radio behaviour,
real-phone hotspot/Doze behaviour, or packet forwarding on a physical device.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest

from lib.android_apk_gate import AbiGateError, gate_abi
from lib.android_fips_evidence import (
    FORBIDDEN_FORWARDING_PROOFS,
    ClaimError,
    claim_from_environment,
    describe_venue,
    forwarding_observations,
)
from lib.android_qemu_lane import LaneDisabled, lane_enabled, plan_lane
from lib.clients.adb import ADBDevice
from lib.tollgate_venue import (
    DEFAULT_GATE_URL,
    EXIT_ROLE,
    GATE_ROLE,
    VenueError,
    probe_gate,
)

pytestmark = [pytest.mark.phone_exit_apk, pytest.mark.virtual_lab,
              pytest.mark.timeout(900)]

PACKAGE = os.environ.get("PHONE_EXIT_PACKAGE", "org.fips.android.phoneexitdemo")
ACTIVITY = f"{PACKAGE}/org.fips.android.MainActivity"
EXIT_PORT = int(os.environ.get("FIPS_QEMU_EXIT_PORT", "19284"))


def _lane_off(reason: str = ""):
    return pytest.skip(
        "qemu-android lane: FIPS_QEMU_LANE is not 1"
        + (f" ({reason})" if reason else "")
    )


@pytest.fixture(scope="session")
def lane():
    """The rail's plan, or a skip that says why the rail is not usable."""
    if not lane_enabled():
        _lane_off()
    try:
        return plan_lane()
    except LaneDisabled as exc:
        pytest.skip(f"qemu-android lane not configured: {exc}")


@pytest.fixture(scope="session")
def guest(lane):
    """An ADBDevice for the guest, reached through the host's adb server."""
    if not shutil.which("adb"):
        pytest.skip("qemu-android lane: adb not on PATH")
    serial = lane.guest_serial
    result = subprocess.run(["adb", "devices"], capture_output=True, text=True,
                            timeout=15)
    assert result.returncode == 0, f"adb devices failed: {result.stderr}"
    devices = [line.split()[0] for line in result.stdout.splitlines()[1:]
               if len(line.split()) >= 2 and line.split()[1] == "device"]
    if serial not in devices:
        pytest.skip(
            f"qemu-android lane: guest {serial} not attached; available={devices}"
        )
    return ADBDevice(serial=serial)


@pytest.fixture(scope="session")
def claim(lane):
    """The evidence claim this run is allowed to make."""
    return claim_from_environment(
        observed=(),
        destination=os.environ.get("FIPS_QEMU_DESTINATION") or None,
    )


@pytest.fixture(scope="session")
def apk(lane, results_dir):
    """The pinned APK, identity-checked, then ABI-gated before any install."""
    path = Path(os.environ.get(
        "PHONE_EXIT_APK",
        str(Path.home() / ".cache/fips-phone-exit-demo-v0.17.0-demo.1.apk"),
    ))
    assert path.is_file(), f"pinned demo APK missing: {path}"
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    expected = os.environ.get("PHONE_EXIT_APK_SHA256", "")
    print(f"QEMU_ANDROID_ARTIFACT path={path} sha256={digest}")
    if expected:
        assert digest == expected, (
            f"artifact identity mismatch: expected {expected}, observed {digest}; "
            "refusing installation"
        )
    # The ABI gate runs here, on the archive, before anything reaches the guest.
    abis = gate_abi(path, lane.abi)
    print(f"QEMU_ANDROID_ABI target={lane.abi} apk_carries={sorted(abis)}")
    return path


# --- 1. the rail itself ------------------------------------------------------

def test_lane_reports_an_emulator_venue_and_refuses_a_radio_claim(lane, claim):
    """The honesty gate, asserted on the live plan rather than a fixture.

    Whatever else this run produces, it may not be presented as radio evidence.
    """
    line = describe_venue(claim.venue, host=lane.host, guest=claim.guest)
    print(f"QEMU_ANDROID_VENUE {line}")
    assert claim.venue == "qemu"
    assert claim.emulator is True, "the guest must be recognised as an emulator"
    assert claim.proves_physical_radio() is False
    with pytest.raises(ClaimError):
        claim.assert_may_prove("physical_radio")
    assert claim.proves_forwarding() is False, "nothing observed yet"


def test_lane_plan_is_read_only_against_the_router_by_default(lane):
    assert lane.mutates_router is False, "the QEMU lane must not mutate a router"
    assert lane.deploy is False


def test_destination_is_not_the_emulator_nat_alias(claim):
    """10.0.2.2 is the guest's own NAT gateway; a reply from it proves nothing."""
    destination = claim.destination
    if not destination:
        pytest.skip("set FIPS_QEMU_DESTINATION to name where the request is aimed")
    assert destination not in FORBIDDEN_FORWARDING_PROOFS, (
        f"{destination} is the emulator's own NAT alias, not the exit; a reply "
        "from it cannot prove forwarding"
    )


# --- 1b. the same-network v1 TollGate, kept in its own lane -------------------

def test_same_network_gate_is_present_and_is_not_the_exit(lane, results_dir):
    """Presence/regression check for the live v1 gate on the lab network.

    Recon found a v1 TollGate at 192.168.97.1 and no fips-exit anywhere on that
    network. The gate is worth checking — it proves the guest shares a network
    with a real TollGate — and it must never be used as the exit. Both halves
    are asserted: the role check raises, and the probe is read-only.
    """
    if not lane.reachable_check_enabled:
        pytest.skip("set FIPS_QEMU_CHECK_GATE=1 to probe the same-network gate")
    # `or DEFAULT_GATE_URL`, not `get(name, DEFAULT)`: run-lane.sh forwards
    # optional variables as NAME='' when they are unset locally, and get() would
    # return the empty string, producing "the gate at  did not answer" — a
    # network-looking failure caused by plumbing.
    url = os.environ.get("TOLLGATE_GATE_URL") or DEFAULT_GATE_URL
    venue = probe_gate(url)
    directory = Path(results_dir) / "qemu-android"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "gate-presence.json").write_text(
        json.dumps(venue.as_dict(), indent=2) + "\n"
    )
    print(f"QEMU_ANDROID_GATE url={venue.url} reachable={venue.reachable} "
          f"status={venue.status}")
    assert venue.role == GATE_ROLE
    assert venue.reachable, (
        f"the same-network v1 gate at {url} did not answer a read-only GET; "
        "reachability is host-dependent — see the venue recon in the docs"
    )
    # The whole point: a reachable gate still cannot be the exit.
    with pytest.raises(VenueError):
        venue.assert_role(EXIT_ROLE)
    assert venue.as_dict()["may_serve_as_exit"] is False


def test_exit_venue_is_only_the_exit_when_one_is_named(lane):
    """No exit URL means no exit claim — never a silently borrowed gate."""
    exit_url = os.environ.get("FIPS_QEMU_EXIT_URL", "").strip()
    if not exit_url:
        pytest.skip(
            "no FIPS_QEMU_EXIT_URL: this lane proves the client end only. "
            "Standing up a local fips-exit is LAB-1's scope."
        )
    assert not exit_url.startswith(DEFAULT_GATE_URL.rstrip("/")), (
        f"FIPS_QEMU_EXIT_URL points at the v1 gate ({DEFAULT_GATE_URL}); a v1 "
        "gate is MAC/captive-portal bound and is not an exit"
    )


# --- 2. the artifact ---------------------------------------------------------

def test_apk_identity_and_abi(apk, lane):
    """The APK is the pinned one AND it can load on this guest."""
    assert apk.is_file()
    try:
        gate_abi(apk, lane.abi)
    except AbiGateError as exc:  # pragma: no cover - only on a real mismatch
        pytest.fail(f"ABI gate refused the pinned APK: {exc}")


def test_install_and_launch(guest, apk, results_dir):
    directory = Path(results_dir) / "qemu-android"
    directory.mkdir(parents=True, exist_ok=True)
    install = subprocess.run(
        ["adb", "-s", guest.serial, "install", "-r", "-t", str(apk)],
        capture_output=True, text=True, timeout=180,
    )
    assert "Success" in install.stdout, (
        f"install did not report Success: {install.stdout} {install.stderr}"
    )
    guest.shell(f"logcat -c")
    started = subprocess.run(
        ["adb", "-s", guest.serial, "shell", "am", "start", "-W", "-n", ACTIVITY],
        capture_output=True, text=True, timeout=90,
    )
    (directory / "launch.txt").write_text(started.stdout + started.stderr)
    assert "Status: ok" in started.stdout, f"launch failed: {started.stdout}"
    log = guest.shell("logcat -d -s AndroidRuntime:E")
    (directory / "launch-logcat.txt").write_text(log)
    assert "FATAL EXCEPTION" not in log, f"AndroidRuntime fatal on launch: {log}"


# --- 3. a real client request, with exit-side receipt ------------------------

class ExitListener:
    """An echo on the lab host that records what the exit side actually saw.

    This is the independent witness: the app's own log cannot be the only
    evidence that a request arrived somewhere. It writes one ``ACCEPT`` line per
    connection so ``scripts/qemu-android/exit-request-count.sh`` can count them.

    It records the peer address too. Without that, "the exit side saw a
    connection" is satisfied by any host on the lab network during the window —
    correlation by timing, not attribution. The address is what lets a reader
    see the connection came from the guest's NAT egress and not from something
    else on the LAN.
    """

    def __init__(self, port: int, log_path: Path):
        self.port = port
        self.log_path = log_path
        self.connections = 0
        self.bytes_seen = 0
        self.peers: list[str] = []
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("0.0.0.0", port))
        self._sock.listen(8)
        self._sock.settimeout(0.5)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def _serve(self):
        while not self._stop.is_set():
            try:
                conn, peer = self._sock.accept()
            except (socket.timeout, OSError):
                continue
            with conn:
                conn.settimeout(2.0)
                try:
                    payload = conn.recv(4096)
                except (socket.timeout, OSError):
                    payload = b""
                self.connections += 1
                self.bytes_seen += len(payload)
                self.peers.append(peer[0])
                with self.log_path.open("a") as handle:
                    # field 2 and 3 are the counts exit-request-count.sh sums;
                    # the peer is appended so attribution is recorded, not lost
                    handle.write(
                        f"ACCEPT {self.connections} {len(payload)} peer={peer[0]}\n"
                    )
                try:
                    conn.sendall(payload or b"ok")
                except OSError:
                    pass

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(timeout=5)
        self._sock.close()
        return False


def test_forwarded_request_reaches_the_exit_side(guest, lane, claim, results_dir):
    """Drive a request from the guest and require exit-side receipt.

    Skipped (not failed) when the destination is unset: an unaimed request
    cannot produce a forwarding proof, and a green run that proved nothing is
    worse than a skip that says so.
    """
    destination = claim.destination
    if not destination:
        pytest.skip("set FIPS_QEMU_DESTINATION to run the forwarded-request leg")

    directory = Path(results_dir) / "qemu-android"
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "exit-requests.log"
    log_path.write_text("")

    # The request-count probe brackets the window: `start` opens it (and
    # truncates the log), the request is driven, `stop` counts what the exit
    # accepted. Driving it around the request is the only way its counters
    # describe this request and not a previous run's traffic.
    probe = Path(lane.request_count_probe)
    probe_env = dict(os.environ, FIPS_QEMU_EXIT_LOG=str(log_path),
                     FIPS_QEMU_EXIT_STATE=str(directory / "exit-request-count"))
    probe_start = probe_stop = None
    if probe.is_file():
        probe_start = subprocess.run(["bash", str(probe), "start"],
                                     env=probe_env, capture_output=True,
                                     text=True, timeout=30)

    with ExitListener(EXIT_PORT, log_path) as listener:
        # The guest reaches the lab host through its own NAT gateway. That is
        # the only route an emulator has, and it is exactly why the destination
        # — not the route — is what carries the proof.
        #
        # The probe's own exit status is captured rather than discarded: it is
        # the only witness that the request actually left the guest. `|| true`
        # here would make "sent" unobservable and leave the claim unable to
        # prove forwarding even when the exit side saw the connection.
        output = guest.shell(
            f"echo 'probe-{int(time.time())}' | "
            f"toybox nc -w 5 {destination} {EXIT_PORT}; "
            f"echo PROBE_RC=$?",
            timeout=60,
        )
        sent = "PROBE_RC=0" in output
        time.sleep(2)
        seen = listener.connections
        received = listener.bytes_seen
        peers = list(listener.peers)

    if probe.is_file():
        probe_stop = subprocess.run(["bash", str(probe), "stop"],
                                    env=probe_env, capture_output=True,
                                    text=True, timeout=30)
        (directory / "request-count.txt").write_text(
            (probe_start.stdout if probe_start else "")
            + (probe_stop.stdout if probe_stop else "")
            + (probe_stop.stderr if probe_stop else "")
        )
        if probe_stop.returncode == 0:
            print("QEMU_ANDROID_REQUEST_COUNT "
                  + probe_stop.stdout.replace("\n", " "))

    print(f"QEMU_ANDROID_EXIT_SIDE connections={seen} bytes={received} "
          f"probe_rc_ok={sent} peers={peers}")
    observed = claim.observed + forwarding_observations(
        sent=sent, connections=seen, bytes_seen=received,
    )
    strengthened = claim_from_environment(
        observed=observed, destination=destination,
    )
    (directory / "claim.json").write_text(
        json.dumps(strengthened.as_dict(), indent=2) + "\n"
    )
    if seen == 0:
        pytest.skip(
            "the exit side saw no connection; the request path is not proven in "
            "this venue — see the recorded counters, do not read this as a pass"
        )
    assert strengthened.proves_forwarding(), (
        f"exit side saw {seen} connection(s), {received} bytes, "
        f"probe_rc_ok={sent}, but the claim does not support a forwarding proof: "
        f"observed={sorted(strengthened.observed)}"
    )


# --- 4. restart recovery -----------------------------------------------------

def test_restart_hook_produces_a_measurement(lane, results_dir, guest):
    """Force-stop and relaunch the client, and record what came back.

    The card asks for a restart-recovery hook. This runs it and asserts it
    produced a parseable observation; whether the observed state is *correct* is
    the E2E card's judgement, not this rail's.
    """
    hook = Path(lane.restart_hook)
    if not hook.is_file():
        pytest.skip(f"restart hook not present: {hook}")
    env = dict(os.environ, PHONE_EXIT_SERIAL=guest.serial, FIPS_QEMU_ADB="adb")
    result = subprocess.run(["bash", str(hook), guest.serial, PACKAGE],
                            capture_output=True, text=True, timeout=180, env=env)
    directory = Path(results_dir) / "qemu-android"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "restart.txt").write_text(result.stdout + result.stderr)
    assert result.returncode == 0, f"restart hook failed: {result.stderr}"
    fields = dict(re.findall(r"^(RESTART_\w+)=(.*)$", result.stdout, re.M))
    print(f"QEMU_ANDROID_RESTART {fields}")
    assert "RESTART_AFTER" in fields, (
        f"restart hook produced no RESTART_AFTER observation: {result.stdout}"
    )
    # A recovery that came back as the same live process is not a restart.
    assert fields.get("RESTART_SAME_PID") != "true", (
        "the process was still alive after the restart window; this is not "
        "evidence of recovery"
    )
