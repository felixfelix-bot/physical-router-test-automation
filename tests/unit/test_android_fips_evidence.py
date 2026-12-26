"""What a QEMU/emulator run is allowed to claim, and what it must refuse.

The card's central discipline: an emulator-only result must never be presented
as physical-radio evidence. That is not a doc convention — it is a property of
the evidence record, so it is testable offline.

A run is described by an EvidenceClaim: which venue produced it, whether the
guest was a QEMU emulator, and which facts were actually observed. The claim
object then answers, mechanically, what it proves and what it does not.
"""
import pytest

from lib.android_fips_evidence import (
    ClaimError,
    EvidenceClaim,
    FORBIDDEN_FORWARDING_PROOFS,
    claim_from_environment,
    describe_venue,
)


def test_emulator_claim_refuses_to_prove_radio_behavior():
    claim = EvidenceClaim(
        venue="qemu",
        guest="emulator-5554",
        emulator=True,
        observed=("app_installed", "request_sent", "exit_received"),
    )
    assert claim.proves_forwarding() is False
    assert claim.proves_physical_radio() is False
    with pytest.raises(ClaimError) as excinfo:
        claim.assert_may_prove("physical_radio")
    assert "emulator" in str(excinfo.value).lower()


def test_physical_venue_may_prove_radio_but_not_from_an_emulator_flag():
    """A physical claim needs both a physical venue AND a non-emulator guest."""
    physical = EvidenceClaim(
        venue="physical", guest="ZY326DPC7R", emulator=False,
        observed=("app_installed", "request_sent", "exit_received"),
    )
    assert physical.proves_physical_radio() is True

    lying = EvidenceClaim(
        venue="physical", guest="emulator-5554", emulator=True,
        observed=("request_sent", "exit_received"),
    )
    assert lying.proves_physical_radio() is False


def test_forwarding_needs_server_side_evidence_not_just_a_sent_request():
    """A request that was sent proves nothing about the exit forwarding it."""
    weak = EvidenceClaim(
        venue="qemu", guest="emulator-5554", emulator=True,
        observed=("app_installed", "request_sent"),
    )
    assert weak.proves_forwarding() is False

    strong = EvidenceClaim(
        venue="qemu", guest="emulator-5554", emulator=True,
        observed=("app_installed", "request_sent", "exit_received", "byte_count"),
    )
    assert strong.proves_forwarding() is True


def test_loopback_alias_is_never_accepted_as_a_forwarding_proof():
    """10.0.2.2 is the emulator's own NAT gateway, not the exit.

    A destination reached through it says the guest can reach itself. Accepting
    it is the exact false positive the card calls out, so the claim records the
    destination and refuses it.
    """
    assert "10.0.2.2" in FORBIDDEN_FORWARDING_PROOFS
    claim = EvidenceClaim(
        venue="qemu", guest="emulator-5554", emulator=True,
        observed=("request_sent", "exit_received", "byte_count"),
        destination="10.0.2.2",
    )
    assert claim.proves_forwarding() is False
    with pytest.raises(ClaimError) as excinfo:
        claim.assert_may_prove("forwarding")
    assert "10.0.2.2" in str(excinfo.value)


def test_public_destination_is_accepted():
    claim = EvidenceClaim(
        venue="qemu", guest="emulator-5554", emulator=True,
        observed=("request_sent", "exit_received", "byte_count"),
        destination="one.one.one.one",
    )
    assert claim.proves_forwarding() is True


def test_describe_venue_names_the_host_and_never_says_radio():
    text = describe_venue("qemu", host="t440", guest="emulator-5554")
    assert "t440" in text and "emulator-5554" in text
    assert "qemu" in text.lower()
    assert "physical radio" not in text.lower()
    assert "not physical" in text.lower()


def test_claim_from_environment_reads_the_lane_variables(monkeypatch):
    monkeypatch.setenv("FIPS_QEMU_VENUE", "qemu")
    monkeypatch.setenv("FIPS_QEMU_HOST", "t440")
    monkeypatch.setenv("PHONE_EXIT_SERIAL", "emulator-5554")
    monkeypatch.delenv("FIPS_PHYSICAL_DEVICE", raising=False)
    claim = claim_from_environment(observed=("app_installed",))
    assert claim.venue == "qemu"
    assert claim.emulator is True
    assert claim.guest == "emulator-5554"


def test_claim_from_environment_marks_a_named_physical_device(monkeypatch):
    monkeypatch.setenv("FIPS_QEMU_VENUE", "physical")
    monkeypatch.setenv("PHONE_EXIT_SERIAL", "ZY326DPC7R")
    monkeypatch.setenv("FIPS_PHYSICAL_DEVICE", "ZY326DPC7R")
    claim = claim_from_environment(observed=("app_installed",))
    assert claim.venue == "physical"
    assert claim.emulator is False
    assert claim.proves_physical_radio() is False  # nothing observed yet


def test_unknown_venue_is_rejected():
    with pytest.raises(ClaimError):
        EvidenceClaim(venue="somewhere", guest="x", emulator=False, observed=())
