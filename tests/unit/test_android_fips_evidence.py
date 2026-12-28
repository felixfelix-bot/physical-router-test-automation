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
    forwarding_observations,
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


def test_forwarding_observations_keep_request_sent_alongside_receipt():
    """Accumulating receipt must not drop the sent observation.

    A forwarding proof needs all three of request_sent, exit_received and
    byte_count. Recording only what the exit side saw — as an earlier revision
    did — leaves a set that can never satisfy ``proves_forwarding()``, so a run
    that genuinely forwarded reports as unproven.
    """
    observed = forwarding_observations(sent=True, connections=1, bytes_seen=17)
    assert "request_sent" in observed
    assert "exit_received" in observed
    assert "byte_count" in observed
    claim = EvidenceClaim(
        venue="qemu", guest="emulator-5554", emulator=True,
        observed=observed, destination="192.168.97.152",
    )
    assert claim.proves_forwarding() is True


def test_forwarding_observations_never_invent_a_send_that_failed():
    """The guest reports whether the probe left; a failed probe is not a send."""
    failed = forwarding_observations(sent=False, connections=0, bytes_seen=0)
    assert "request_sent" not in failed

    # A connection with no send on our side is not ours to claim: something
    # else reached the listener, and attributing it to this request would be a
    # fabricated observation.
    unclaimed = forwarding_observations(sent=False, connections=1, bytes_seen=17)
    assert "request_sent" not in unclaimed
    assert "exit_received" in unclaimed

    no_bytes = forwarding_observations(sent=True, connections=1, bytes_seen=0)
    assert "byte_count" not in no_bytes
    assert "request_sent" in no_bytes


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


def test_empty_environment_value_does_not_defeat_the_default(monkeypatch):
    """An exported-but-empty variable must read as unset.

    ``run-lane.sh`` forwards optional variables as ``NAME=''`` when they are
    unset locally. ``os.environ.get(name, default)`` then returns the empty
    string rather than the default, so the lane lost its gate URL and failed
    with "the same-network v1 gate at  did not answer" — a failure that points
    at the network when the bug is in the plumbing.
    """
    monkeypatch.setenv("TOLLGATE_GATE_URL", "")
    monkeypatch.setenv("FIPS_QEMU_EXIT_URL", "")
    monkeypatch.setenv("FIPS_QEMU_VENUE", "")
    monkeypatch.setenv("PHONE_EXIT_SERIAL", "")
    claim = claim_from_environment(observed=("app_installed",))
    # An empty venue falls back to the lane's own venue, not to an invalid one.
    assert claim.venue == "qemu"
    # An empty serial falls back to the documented default guest.
    assert claim.guest == "emulator-5554"
    assert claim.emulator is True


def test_empty_exit_url_is_treated_as_no_exit(monkeypatch):
    """``FIPS_QEMU_EXIT_URL=''`` means "no exit named", not "an exit at ''"."""
    from lib.tollgate_venue import DEFAULT_GATE_URL, GATE_ROLE, venue_from_environment

    venue = venue_from_environment({"FIPS_QEMU_EXIT_URL": "",
                                    "TOLLGATE_GATE_URL": ""})
    assert venue.role == GATE_ROLE
    assert venue.url == DEFAULT_GATE_URL
