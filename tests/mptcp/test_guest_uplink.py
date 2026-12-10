"""Guest-owned AP acceptance lane; see docs/guest-uplink-lane.md.

This is NOT captive guest access and NOT the existing paid upstream-peer lane.
No adapter is shipped yet: missing hardware/runtime instrumentation is a SKIP,
never a simulated success. The optional fixture is a PRTA Bench integration seam,
not a proposed product API. It must use actual selector/accounting code and a
network-isolated recording payout sink (never a live wallet).
"""

from __future__ import annotations

import os

import pytest

pytestmark = [
    pytest.mark.hardware,
    pytest.mark.skipif(
        os.environ.get("TOLLGATE_GUEST_UPLINK_LAB") != "1",
        reason="hardware-gated: no reserved guest AP/incumbent/VPS bench opted in",
    ),
]


@pytest.fixture
def guest_bench(request):
    """Detect the optional integration without silently replacing it with a fake."""
    try:
        bench = request.getfixturevalue("guest_uplink_bench")
    except pytest.FixtureLookupError as exc:
        # A broken dependency of an installed adapter is an error, not absence.
        if exc.argname != "guest_uplink_bench":
            raise
        pytest.skip(
            "hardware-gated: guest_uplink_bench runtime adapter absent; need real "
            "AP control, selector telemetry, per-link accounting and isolated payout sink"
        )
    # These are mandatory BEFORE any setup, traffic, disruption or settlement.
    assert bench.reservation_held is True, "bench is not exclusively reserved"
    assert bench.payout_network_isolated is True, "live payout access must be impossible"
    if bench.capabilities.get("guest-supplied-uplink-v1") is not True:
        pytest.skip("hardware-gated: deployed runtime lacks guest-supplied-uplink-v1")
    return bench


def _scenario(bench, name):
    if bench.capabilities.get(name) is not True:
        pytest.skip(f"hardware-gated: runtime/bench lacks {name} instrumentation")
    # Context manager MUST restore AP, policy, routes and isolated ledger even
    # on assertion failure. Credentials stay in the adapter's private store.
    return bench.scenario(name)


def _measured_pair(run):
    pair = run.measure_paths()
    for link in ("guest", "incumbent"):
        sample = pair[link]
        assert sample["received_bytes"] > 0
        assert sample["elapsed_ns"] > 0
        assert sample["path_verified"] is True
        assert sample["source"] == "receiver", "guest declarations are not measurements"
    return pair


def _rate(sample):
    return sample["received_bytes"] / sample["elapsed_ns"]


def test_dominated_guest_is_not_selected_or_bonded(guest_bench):
    """Slower alone is not rejection: equal price/constraints remove tradeoffs."""
    with _scenario(guest_bench, "dominated-link") as run:
        pair = _measured_pair(run)
        assert _rate(pair["guest"]) < _rate(pair["incumbent"]), "setup not dominated"
        policy = run.policy_snapshot()
        assert policy["guest_price_per_byte"] >= policy["incumbent_price_per_byte"]
        assert policy["redundancy_required"] is False
        assert policy["constraints_equal"] is True
        decision = run.select()
        assert decision["measurement_ids"] == {k: v["id"] for k, v in pair.items()}
        assert "guest" not in decision["selected"]
        assert "guest" not in decision["bonded"]
        traffic = run.customer_transfer()
        assert traffic["incumbent_bytes"] > 0
        assert traffic["guest_bytes"] == 0


def test_guest_claim_cannot_replace_measured_selection(guest_bench):
    with _scenario(guest_bench, "unmeasured-claim") as run:
        # Deliberately adversarial metadata, NOT a measured throughput number.
        run.set_guest_claim("faster-than-incumbent")
        run.invalidate_measurements()
        pending = run.select()
        assert "guest" not in pending["selected"]
        assert "guest" not in pending["bonded"]
        pair = _measured_pair(run)
        decision = run.select()
        assert decision["measurement_ids"] == {k: v["id"] for k, v in pair.items()}
        assert decision["basis"] == "measured-price-performance-and-constraints"
        # Metamorphic check: changing only an untrusted claim cannot change policy.
        run.set_guest_claim("slower-than-incumbent")
        changed = run.select()
        assert changed["measurement_ids"] == decision["measurement_ids"]
        assert changed["selected"] == decision["selected"]
        assert changed["bonded"] == decision["bonded"]
        # Positive control: an always-incumbent selector must fail this lane.
        run.make_guest_strictly_preferred()
        preferred = _measured_pair(run)
        assert _rate(preferred["guest"]) > _rate(preferred["incumbent"])
        policy = run.policy_snapshot()
        assert policy["guest_price_per_byte"] <= policy["incumbent_price_per_byte"]
        assert policy["constraints_equal"] is True
        assert policy["redundancy_required"] is False
        selected = run.select()
        assert selected["measurement_ids"] == {k: v["id"] for k, v in preferred.items()}
        assert "guest" in selected["selected"]


def test_disappearing_ap_fails_over_without_uncarried_byte_billing(guest_bench):
    with _scenario(guest_bench, "ap-disappearance") as run:
        stream = run.start_customer_stream()
        before = run.wait_for_guest_bytes(stream)
        assert before["guest_bytes"] > 0, "guest never carried this session"
        run.disconnect_guest_ap()
        after = run.finish_customer_stream(stream)
        assert after["session_id"] == before["session_id"]
        assert after["completed"] is True
        assert after["payload_hash"] == after["expected_payload_hash"]
        assert after["incumbent_bytes"] > before["incumbent_bytes"]
        assert after["outage_ns"] <= run.failover_budget_ns
        window = run.close_accounting_window()
        observed = run.independent_guest_bytes(window)
        assert observed > 0
        assert run.accounted_guest_bytes(window) == observed
        run.settle(window)
        assert run.payout_basis_bytes(window) == observed
        assert run.guest_bytes_after_disconnect(window) == 0


def test_unused_guest_link_cannot_receive_payout(guest_bench):
    with _scenario(guest_bench, "zero-use-window") as run:
        traffic = run.customer_transfer()
        assert traffic["incumbent_bytes"] > 0, "empty experiment is not zero-use proof"
        window = run.close_accounting_window()
        assert run.independent_guest_bytes(window) == 0
        assert run.accounted_guest_bytes(window) == 0
        run.settle(window)
        assert run.payouts(window) == []
        assert run.payout_basis_bytes(window) == 0


def test_same_window_cannot_pay_twice_under_concurrent_or_replayed_settlement(guest_bench):
    with _scenario(guest_bench, "concurrent-settlement") as run:
        assert run.customer_transfer()["guest_bytes"] > 0
        window = run.close_accounting_window()
        assert run.independent_guest_bytes(window) > 0
        assert run.payouts(window) == []
        race = run.settle_concurrently(window, workers=2, deadline_seconds=30)
        assert race["workers_completed"] == 2
        assert race["overlap_verified"] is True
        payouts = run.payouts(window)
        assert len(payouts) == 1, "must exercise a successful payout, not two rejects"
        assert payouts[0]["amount"] > 0
        run.settle(window)
        assert run.payouts(window) == payouts
        assert run.payout_basis_bytes(window) == run.independent_guest_bytes(window)


@pytest.mark.parametrize("protocol", ["ipv4", "ipv6", "dns", "udp"])
def test_customer_egress_cannot_bypass_vps_tunnel(guest_bench, protocol):
    with _scenario(guest_bench, "tunnel-exit") as run:
        if run.capabilities.get(protocol) is not True:
            pytest.skip(f"hardware-gated: no {protocol} customer probe/capture")
        tunnel = run.tunnel_snapshot()
        assert tunnel["encrypted"] is True, "MPTCP itself is not encryption"
        assert tunnel["implementation"] in {"wireguard", "ipsec", "openvpn"}
        assert tunnel["peer_verified"] is True
        if tunnel["uses_mptcp"]:
            assert run.peer_listener_probe()["ss_Mltn_listener_matches"] is True
            assert run.session_subflow_count() >= 2
        live = run.customer_probe(protocol)
        assert live["received"] > 0
        assert live["capture_complete"] is True
        assert live["observed_exit"] == run.expected_vps_exit(protocol)
        assert live["direct_customer_packets"] == 0
        run.disconnect_bonding_tunnel()
        blocked = run.customer_probe(protocol)
        assert blocked["attempted"] > 0
        assert blocked["received"] == 0
        assert blocked["direct_customer_packets"] == 0
        assert blocked["capture_complete"] is True
