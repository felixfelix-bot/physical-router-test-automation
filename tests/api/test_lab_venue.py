"""LAB-1: Same-network TollGate + fips-exit venue detection.

These tests verify the integration venue for E2E-1: a live v1 TollGate on the
fleet network (192.168.97.1:2121) and the absence of any fips-exit on that
network. They are read-only probes — no mutation, no payment, no config changes.

The tests are SKIPPABLE when the network is unreachable (e.g. running on a host
without a route to 192.168.97.0/24). This follows the feature-detection pattern
used across tests/api.

Run via:
    pytest tests/api/test_lab_venue.py -v
"""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import pytest

pytestmark = [pytest.mark.extended]

# ---------------------------------------------------------------------------
# Configuration (env-overridable, no secrets)
# ---------------------------------------------------------------------------

GATE_URL = os.environ.get("TOLLGATE_GATE_URL", "http://192.168.97.1:2121/")
GATE_HOST = urlparse(GATE_URL).hostname or ""
EXIT_URL = os.environ.get("FIPS_QEMU_EXIT_URL", "")
EXIT_HOST = urlparse(EXIT_URL).hostname if EXIT_URL else ""

# The recon-recorded gate identity. If the live gate answers with a different
# pubkey, something changed on the network and the venue is not what we expect.
EXPECTED_GATE_PUBKEY = "067b25a29ce7b5a73bfcf6d6fcd7f1e556fb3df92940010d6e5eabcdd9483ada"
EXPECTED_GATE_KIND = 10021


# ---------------------------------------------------------------------------
# Read-only HTTP probes
# ---------------------------------------------------------------------------


@dataclass
class ProbeResult:
    url: str
    status: int | None
    body: str
    reachable: bool


def _get(url: str, timeout: float = 5.0) -> ProbeResult:
    """Read-only GET. Returns a ProbeResult; never raises for HTTP errors."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(2048).decode("utf-8", errors="replace")
            return ProbeResult(url, resp.status, body, True)
    except urllib.error.HTTPError as exc:
        return ProbeResult(url, exc.code, exc.read(2048).decode("utf-8", errors="replace"), False)
    except Exception:
        return ProbeResult(url, None, "", False)


def _get_json(url: str, timeout: float = 5.0) -> dict | None:
    """GET and parse JSON, or None on any failure."""
    r = _get(url, timeout)
    if not r.reachable:
        return None
    try:
        return json.loads(r.body)
    except (json.JSONDecodeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def gate_reachable():
    """Skip the module if the same-network gate is unreachable."""
    r = _get(GATE_URL)
    if not r.reachable and r.status is None:
        pytest.skip(
            f"same-network TollGate at {GATE_URL} unreachable "
            f"(no route to {GATE_HOST}?); skipping venue tests"
        )
    return r


# ---------------------------------------------------------------------------
# Tests: same-network v1 TollGate presence
# ---------------------------------------------------------------------------


def test_gate_is_present_and_answers_http(gate_reachable):
    """The v1 TollGate at 192.168.97.1:2121 answers a read-only GET."""
    assert gate_reachable.reachable or gate_reachable.status is not None, (
        f"gate at {GATE_URL} did not answer: {gate_reachable.status}"
    )


def test_gate_whoami_returns_mac(gate_reachable):
    """The /whoami endpoint returns the gate's MAC address."""
    r = _get(f"{GATE_URL.rstrip('/')}/whoami")
    if not r.reachable:
        pytest.skip("gate /whoami unreachable")
    assert "mac" in r.body.lower() or ":" in r.body, (
        f"unexpected /whoami response: {r.body[:200]}"
    )


def test_gate_session_state_is_readable(gate_reachable):
    """The /session-state endpoint is readable (returns JSON with a state field)."""
    data = _get_json(f"{GATE_URL.rstrip('/')}/session-state")
    if data is None:
        pytest.skip("gate /session-state unreachable or not JSON")
    assert "state" in data, f"session-state missing 'state' key: {data}"


def test_gate_advert_matches_recon(gate_reachable):
    """The gate advert matches the recon-recorded identity (kind 10021, pubkey).

    If this fails, the gate on the network is not the one we reconnoitred —
    the venue has changed and E2E-1's assumptions need re-verification.
    """
    data = _get_json(GATE_URL)
    if data is None:
        pytest.skip("gate / unreachable or not JSON")
    if "kind" not in data:
        pytest.skip("gate response has no 'kind' field (not an advert?)")
    assert data["kind"] == EXPECTED_GATE_KIND, (
        f"gate kind {data['kind']} != expected {EXPECTED_GATE_KIND}"
    )
    if "pubkey" in data:
        assert data["pubkey"] == EXPECTED_GATE_PUBKEY, (
            f"gate pubkey {data['pubkey'][:16]}... != expected "
            f"{EXPECTED_GATE_PUBKEY[:16]}..."
        )


# ---------------------------------------------------------------------------
# Tests: fips-exit absence on the same network
# ---------------------------------------------------------------------------


def test_no_fips_exit_on_gate_host(gate_reachable):
    """There is NO fips-exit serving on the gate host's :5170.

    Recon confirmed: curl 192.168.97.1:5170/v1/terms -> 000 (connection refused).
    This test proves the absence — if something answers here, the venue has
    changed and LAB-1's "stand up a local exit" decision needs revisiting.
    """
    terms_url = f"http://{GATE_HOST}:5170/v1/terms"
    r = _get(terms_url, timeout=3.0)
    assert not r.reachable, (
        f"unexpected fips-exit found at {terms_url} (status={r.status}); "
        "recon said none exists — investigate before running E2E-1"
    )


def test_no_fips_exit_on_localhost():
    """No fips-exit daemon is running locally on :5170."""
    r = _get("http://127.0.0.1:5170/v1/terms", timeout=2.0)
    assert not r.reachable, (
        "a fips-exit is already running on localhost:5170; "
        "LAB-1 must not start a second one"
    )


# ---------------------------------------------------------------------------
# Tests: venue role separation (the core LAB-1 guarantee)
# ---------------------------------------------------------------------------


def test_gate_cannot_serve_as_exit(gate_reachable):
    """A v1 TollGate gate is MAC/captive-portal bound, not npub-bound forwarding.

    This is the central LAB-1 guarantee: the same-network gate must never be
    mislabelled as a fips-exit. The test asserts the venue role system rejects
    the substitution.
    """
    from lib.tollgate_venue import EXIT_ROLE, GATE_ROLE, VenueError, probe_gate

    venue = probe_gate(GATE_URL)
    assert venue.role == GATE_ROLE
    with pytest.raises(VenueError):
        venue.assert_role(EXIT_ROLE)


def test_exit_url_is_not_the_gate(gate_reachable):
    """If FIPS_QEMU_EXIT_URL is set, it must not point at the v1 gate."""
    if not EXIT_URL:
        pytest.skip("FIPS_QEMU_EXIT_URL not set — no exit to check")
    gate_base = GATE_URL.rstrip("/")
    assert not EXIT_URL.startswith(gate_base), (
        f"FIPS_QEMU_EXIT_URL ({EXIT_URL}) points at the v1 gate ({gate_base}); "
        "a v1 gate cannot serve as a fips-exit"
    )
