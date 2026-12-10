"""Synthetic evidence fixtures; these tests do NOT measure a router."""

import copy

import pytest

from lib import guest_isolation_evidence as evidence


def cell():
    return {
        "boundary": "same_bss", "family": "ipv4", "direction": "a_to_b",
        "medium": "physical_wifi", "identity": "private-run/identity.json",
        "lease": "private-run/lease.json", "trace": "private-run/probes.json",
        "baseline_allowed": True, "restored_allowed": True,
        "blocked_reachable": False, "listener_healthy": True,
        "path_verified": True, "clients_present": True,
        "dhcp_ok": True, "dns_ok": True, "portal_ok": True,
    }


def test_controlled_denial_is_only_cell_pass():
    assert evidence.classify(cell()) == "PASS"


@pytest.mark.parametrize("field", [
    "identity", "lease", "trace", "baseline_allowed", "restored_allowed",
    "listener_healthy", "path_verified", "clients_present", "dhcp_ok", "dns_ok", "portal_ok",
])
def test_missing_control_is_not_proof(field):
    row = cell()
    row.pop(field)
    assert evidence.classify(row) == "NOT_VERIFIED"


@pytest.mark.parametrize("value", [None, "false", 0, "timeout"])
def test_only_boolean_denial_is_accepted(value):
    row = cell()
    row["blocked_reachable"] = value
    assert evidence.classify(row) == "NOT_VERIFIED"


def test_reachable_peer_fails():
    row = cell()
    row["blocked_reachable"] = True
    assert evidence.classify(row) == "FAIL"


@pytest.mark.parametrize("medium", ["wired", "macvlan", "netns", "hwsim", ""])
def test_simulation_cannot_prove_real_wifi(medium):
    row = cell()
    row["medium"] = medium
    assert evidence.classify(row) == "NOT_VERIFIED"


def test_wired_boundary_can_use_wired_evidence():
    row = cell()
    row.update(boundary="router_lan", medium="wired")
    assert evidence.classify(row) == "PASS"


def test_no_evidence_is_not_all_skipped_success():
    result = evidence.evaluate([])
    assert result["status"] == "NOT_VERIFIED"
    assert len(result["cells"]) == 18
    assert set(result["cells"].values()) == {"NOT_VERIFIED"}


def test_partial_evidence_does_not_cover_other_boundaries():
    result = evidence.evaluate([cell()])
    assert result["status"] == "NOT_VERIFIED"
    assert list(result["cells"].values()).count("PASS") == 1


def test_complete_synthetic_matrix():
    rows = []
    for boundary, family, direction in evidence.REQUIRED:
        row = cell()
        row.update(boundary=boundary, family=family, direction=direction)
        rows.append(row)
    assert evidence.evaluate(rows)["status"] == "PASS"
    rows[0]["blocked_reachable"] = True
    assert evidence.evaluate(rows)["status"] == "FAIL"


@pytest.mark.parametrize("change", [{"family": "ipv5"}, {"boundary": "unknown"}, {"direction": "both"}])
def test_invalid_scope_rejected(change):
    row = cell()
    row.update(change)
    with pytest.raises(ValueError):
        evidence.evaluate([row])


def test_duplicate_cell_rejected_not_overwritten():
    with pytest.raises(ValueError):
        evidence.evaluate([cell(), copy.deepcopy(cell())])
