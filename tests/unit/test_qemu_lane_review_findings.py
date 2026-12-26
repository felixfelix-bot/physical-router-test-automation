"""Second-round guards: the findings a cold review raised that were real.

Each test names the finding it pins so a later edit that reopens the hole
fails here with the reason, not with a mysterious lane failure on a KVM host.
"""
import re
from pathlib import Path

import pytest

from lib.android_fips_evidence import EvidenceClaim
from lib.tollgate_venue import probe_gate

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "qemu-android"


# --- L2: a non-2xx answer is a recorded status, not a swallowed exception ----

def test_probe_gate_records_the_status_of_a_real_http_error(monkeypatch):
    """`urllib` raises HTTPError on non-2xx; the broad except dropped the code.

    The docstring promises "a non-200 is recorded, not raised — reachable but
    unhealthy is a useful answer". With only `opener` injected that was true,
    but the real path raised HTTPError, `status` stayed None, and a 503 looked
    identical to a dead network.
    """
    import urllib.error
    import urllib.request

    def fake_urlopen(url, timeout):
        raise urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    venue = probe_gate("http://192.168.97.1:2121/")
    assert venue.status == 503, "the HTTP status of a non-2xx answer must survive"
    assert venue.reachable is False


# --- L3: a physical-radio claim needs the client to have actually run -------

def test_radio_claim_needs_a_client_observation_not_just_a_byte_count():
    """One byte count from the exit side is not a radio observation.

    ``proves_physical_radio`` accepted any single runtime observation, so a
    venue that only recorded `byte_count` (which says nothing about the
    client's link) certified radio behaviour. The client must have sent.
    """
    hollow = EvidenceClaim(
        venue="physical", guest="ZY326DPC7R", emulator=False,
        observed=("byte_count",),
    )
    assert hollow.proves_physical_radio() is False
    real = EvidenceClaim(
        venue="physical", guest="ZY326DPC7R", emulator=False,
        observed=("request_sent", "exit_received", "byte_count"),
    )
    assert real.proves_physical_radio() is True


# --- M3: the exit-side listener must record who connected -------------------

def test_exit_listener_records_the_peer_address():
    """Without attribution, any connection on the lab network is 'the exit saw it'."""
    text = (ROOT / "tests" / "phone" / "test_qemu_android_fips_lane.py").read_text(
        encoding="utf-8"
    )
    assert "conn, peer" in text or "conn, addr" in text, (
        "ExitListener must keep the peer address from accept()"
    )
    assert "ACCEPT " in text
    # the log line keeps the connection count in field 2 and the byte count in
    # field 3 (exit-request-count.sh sums $3) with the peer appended
    assert re.search(r"ACCEPT \{self\.connections\} \{len\(payload\)\}", text)


# --- M1: the KVM claim in the docstring must match what the code checks -----

def test_plan_lane_does_not_claim_a_kvm_probe_it_does_not_perform():
    """`plan_lane` cannot check /dev/kvm on a remote host from here.

    Its docstring said it raises "when the named host is not declared as
    KVM-capable" — the code only requires a host to be *named*, plus the
    explicit FIPS_QEMU_ALLOW_NO_KVM opt-out. Say that.
    """
    from lib.android_qemu_lane import plan_lane

    doc = plan_lane.__doc__ or ""
    assert "declared as KVM-capable" not in doc, (
        "docstring promises a KVM probe the function does not perform"
    )
    assert "FIPS_QEMU_ALLOW_NO_KVM" in doc


# --- L4 / M4: ssh calls must not hang forever; emulator.log must be collected --

def test_run_lane_ssh_invocations_all_carry_a_connect_timeout():
    text = (SCRIPTS / "run-lane.sh").read_text(encoding="utf-8")
    for line in text.splitlines():
        if "ssh " in line and "BatchMode" in line:
            assert "ConnectTimeout" in line, (
                "an ssh call without ConnectTimeout hangs the lane forever: "
                + line.strip()
            )


def test_run_lane_forwards_the_exit_port_to_the_remote_environment():
    """A locally set FIPS_QEMU_EXIT_PORT was silently ignored on the far side."""
    text = (SCRIPTS / "run-lane.sh").read_text(encoding="utf-8")
    assert "FIPS_QEMU_EXIT_PORT=" in text, (
        "FIPS_QEMU_EXIT_PORT must be forwarded into the remote env"
    )


def test_emulator_log_is_written_inside_the_collected_run_tree():
    """start-guest.sh's relative RESULTS resolved against the ssh login dir.

    `${RESULTS}/emulator.log` became `$HOME/results/qemu-android/emulator.log`
    while the evidence rsync pulls `$REMOTE_TREE/results/...` — so the boot log
    was never collected. run-lane.sh now passes an absolute remote results
    path that lives inside the run tree.
    """
    text = (SCRIPTS / "run-lane.sh").read_text(encoding="utf-8")
    assert "REMOTE_RESULTS=" in text, (
        "run-lane.sh must pass an absolute remote results path to start-guest.sh"
    )
    assert "${REMOTE_TREE}" in text.split("REMOTE_RESULTS=")[1].splitlines()[0], (
        "the remote results path must live inside the run tree that gets collected"
    )
