"""A v1 TollGate gate is not a fips-exit, and the code must not pretend it is.

Recon (2026-12-26) found a live v1 TollGate at 192.168.97.1 on the fleet network
and no fips-exit anywhere on it. The tempting shortcut — point the lane at the
gate and call the run green — would be the most misleading result this rail
could produce, so the distinction is a property of the venue object here.

These tests are offline: the probe takes an injected opener.
"""
import pytest

from lib.tollgate_venue import (
    DEFAULT_GATE_URL,
    EXIT_ROLE,
    GATE_ROLE,
    NetworkVenue,
    VenueError,
    probe_gate,
    venue_from_environment,
)


def test_gate_is_not_an_exit_and_refuses_the_role():
    gate = NetworkVenue(role=GATE_ROLE, url=DEFAULT_GATE_URL,
                        host="192.168.97.1", reachable=True, status=200)
    assert gate.is_exit is False
    with pytest.raises(VenueError) as excinfo:
        gate.assert_role(EXIT_ROLE)
    message = str(excinfo.value)
    assert "MAC" in message and "npub" in message
    assert "cannot serve as the exit" in message


def test_exit_may_serve_as_an_exit():
    exit_venue = NetworkVenue(role=EXIT_ROLE, url="http://127.0.0.1:5170",
                              host="127.0.0.1", reachable=True, status=200)
    exit_venue.assert_role(EXIT_ROLE)
    assert exit_venue.is_exit is True
    with pytest.raises(VenueError):
        exit_venue.assert_role(GATE_ROLE)


def test_unknown_role_is_rejected():
    with pytest.raises(VenueError):
        NetworkVenue(role="something-else", url="http://x/", host="x")


def test_probe_gate_is_read_only_and_records_a_200():
    calls = []

    def opener(url, timeout):
        calls.append((url, timeout))
        return 200

    venue = probe_gate("http://192.168.97.1:2121/", opener=opener)
    assert calls == [("http://192.168.97.1:2121/", 8.0)]
    assert venue.reachable is True
    assert venue.status == 200
    assert venue.role == GATE_ROLE
    # A read-only probe: the venue must never be usable as the exit afterwards.
    assert venue.as_dict()["may_serve_as_exit"] is False


def test_probe_gate_treats_unreachable_as_a_result_not_a_crash():
    def opener(url, timeout):
        raise OSError("no route to host")

    venue = probe_gate("http://192.168.97.1:2121/", opener=opener)
    assert venue.reachable is False
    assert venue.status is None


def test_probe_gate_records_a_non_200_without_raising():
    venue = probe_gate("http://192.168.97.1:2121/", opener=lambda u, t: 503)
    assert venue.reachable is False
    assert venue.status == 503


def test_venue_from_environment_keeps_the_roles_in_separate_variables():
    """One env var must not be able to mean both services."""
    gate_only = venue_from_environment({"TOLLGATE_GATE_URL": DEFAULT_GATE_URL})
    assert gate_only.role == GATE_ROLE

    with_exit = venue_from_environment({
        "TOLLGATE_GATE_URL": DEFAULT_GATE_URL,
        "FIPS_QEMU_EXIT_URL": "http://192.168.97.1:5170",
    })
    assert with_exit.role == EXIT_ROLE
    assert with_exit.host == "192.168.97.1"


def test_venue_from_environment_defaults_to_the_gate_not_an_exit():
    """With no exit named, the lane must not silently invent one."""
    venue = venue_from_environment({})
    assert venue.role == GATE_ROLE
    assert venue.url == DEFAULT_GATE_URL
