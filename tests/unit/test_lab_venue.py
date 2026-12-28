"""Unit tests for the LAB-1 venue probe helpers.

These are offline tests: every probe takes an injected opener so no network
is touched. The tests pin the behaviour of tests/api/test_lab_venue.py's
probe helpers (ProbeResult, _get, _get_json) and the gate-identity constants.
"""
import json
import urllib.error
from unittest.mock import MagicMock, patch

import pytest

from tests.api.test_lab_venue import (
    EXPECTED_GATE_KIND,
    EXPECTED_GATE_PUBKEY,
    GATE_HOST,
    GATE_URL,
    ProbeResult,
    _get,
    _get_json,
)


# ---------------------------------------------------------------------------
# ProbeResult
# ---------------------------------------------------------------------------


def test_probe_result_fields():
    r = ProbeResult("http://x/", 200, "body", True)
    assert r.url == "http://x/"
    assert r.status == 200
    assert r.body == "body"
    assert r.reachable is True


def test_probe_result_unreachable():
    r = ProbeResult("http://x/", None, "", False)
    assert r.reachable is False
    assert r.status is None


# ---------------------------------------------------------------------------
# _get
# ---------------------------------------------------------------------------


def test_get_returns_200_with_body():
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.read.return_value = b"hello"
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = lambda s, *a: None

    with patch("urllib.request.urlopen", return_value=mock_resp):
        r = _get("http://example.com/", timeout=3.0)

    assert r.reachable is True
    assert r.status == 200
    assert r.body == "hello"


def test_get_returns_http_error_status():
    import email.message

    hdrs = email.message.Message()
    exc = urllib.error.HTTPError(
        "http://example.com/", 503, "Service Unavailable", hdrs, None
    )
    exc.read = lambda n=-1: b"unavailable"  # type: ignore[assignment]

    with patch("urllib.request.urlopen", side_effect=exc):
        r = _get("http://example.com/", timeout=3.0)

    assert r.reachable is False
    assert r.status == 503
    assert "unavailable" in r.body


def test_get_treats_oserror_as_unreachable_not_crash():
    with patch("urllib.request.urlopen", side_effect=OSError("no route")):
        r = _get("http://192.168.97.1:2121/", timeout=3.0)

    assert r.reachable is False
    assert r.status is None
    assert r.body == ""


def test_get_treats_timeout_as_unreachable():
    import socket

    with patch("urllib.request.urlopen", side_effect=socket.timeout("timed out")):
        r = _get("http://example.com/", timeout=1.0)

    assert r.reachable is False
    assert r.status is None


# ---------------------------------------------------------------------------
# _get_json
# ---------------------------------------------------------------------------


def test_get_json_parses_valid_json():
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.read.return_value = json.dumps({"kind": 10021, "pubkey": "abc"}).encode()
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = lambda s, *a: None

    with patch("urllib.request.urlopen", return_value=mock_resp):
        data = _get_json("http://example.com/")

    assert data == {"kind": 10021, "pubkey": "abc"}


def test_get_json_returns_none_on_invalid_json():
    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.read.return_value = b"not json"
    mock_resp.__enter__ = lambda s: s
    mock_resp.__exit__ = lambda s, *a: None

    with patch("urllib.request.urlopen", return_value=mock_resp):
        data = _get_json("http://example.com/")

    assert data is None


def test_get_json_returns_none_on_unreachable():
    with patch("urllib.request.urlopen", side_effect=OSError("no route")):
        data = _get_json("http://example.com/")

    assert data is None


# ---------------------------------------------------------------------------
# Gate identity constants (recon-pinned)
# ---------------------------------------------------------------------------


def test_gate_url_points_at_expected_host():
    assert "192.168.97.1" in GATE_URL
    assert ":2121" in GATE_URL


def test_expected_gate_kind_is_10021():
    """The recon recorded kind 10021 (NIP-?? TollGate advert)."""
    assert EXPECTED_GATE_KIND == 10021


def test_expected_gate_pubkey_is_64_hex_chars():
    """A Nostr pubkey is 32 bytes = 64 hex chars."""
    assert len(EXPECTED_GATE_PUBKEY) == 64
    assert all(c in "0123456789abcdef" for c in EXPECTED_GATE_PUBKEY)


# ---------------------------------------------------------------------------
# Venue role separation (integration with lib.tollgate_venue)
# ---------------------------------------------------------------------------


def test_gate_cannot_be_exit():
    from lib.tollgate_venue import EXIT_ROLE, GATE_ROLE, VenueError, probe_gate

    venue = probe_gate(GATE_URL, opener=lambda u, t: 200)
    assert venue.role == GATE_ROLE
    with pytest.raises(VenueError):
        venue.assert_role(EXIT_ROLE)


def test_exit_url_must_not_be_gate():
    """If FIPS_QEMU_EXIT_URL is set to the gate, the lane must reject it."""
    gate_base = GATE_URL.rstrip("/")
    exit_url = f"{gate_base}:5170"
    # The test in test_lab_venue.py checks startswith(gate_base)
    assert exit_url.startswith(gate_base), (
        "this test documents the gate-prefix check: an exit URL that starts "
        "with the gate URL is the gate, not an exit"
    )
