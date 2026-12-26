"""What a phone-exit run is allowed to claim — enforced, not documented.

The card's hardest requirement: an emulator-only result must never be presented
as physical-radio evidence, and a request that was merely *sent* must never be
presented as forwarding. Both are easy to get wrong in prose, so they are
properties of the evidence record here.

An :class:`EvidenceClaim` says which venue produced the run, which guest it ran
against, whether that guest was a QEMU emulator, what was observed, and where
the request was aimed. From those it answers — mechanically — what the run
proves and what it does not.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

VENUES = ("qemu", "physical", "cloud", "mock")

# Destinations that prove nothing about an exit forwarding traffic. 10.0.2.2 is
# the Android emulator's alias for the host side of its own user-mode NAT: a
# reply from it means the guest reached itself. The card names this explicitly.
FORBIDDEN_FORWARDING_PROOFS = frozenset({
    "10.0.2.2", "10.0.2.3", "10.0.2.15", "127.0.0.1", "localhost", "::1",
})

# Observations that together constitute a forwarding proof: the request left,
# the far side recorded receiving it, and a byte count came back.
_FORWARDING_OBSERVATIONS = frozenset({"request_sent", "exit_received", "byte_count"})

# What the emulator cannot stand in for, however good the run looks.
_RADIO_ONLY = "physical_radio"

# Observations that only a running client can produce. A physical venue with
# none of these is a device that was plugged in, not a radio that was exercised.
# A *client-side* observation is required: `byte_count` alone is the exit's
# view of traffic and says nothing about the device's own link, so it does not
# certify radio behaviour on its own.
_CLIENT_OBSERVATIONS = frozenset({
    "request_sent", "radio_link_up",
})
_RUNTIME_OBSERVATIONS = _CLIENT_OBSERVATIONS | {"exit_received", "byte_count"}


class ClaimError(Exception):
    """The run is being asked to prove something it did not observe."""


@dataclass(frozen=True)
class EvidenceClaim:
    venue: str
    guest: str
    emulator: bool
    observed: tuple[str, ...] = ()
    destination: str | None = None
    host: str | None = None
    notes: dict = field(default_factory=dict)

    def __post_init__(self):
        if self.venue not in VENUES:
            raise ClaimError(
                f"unknown venue {self.venue!r}; expected one of {list(VENUES)}"
            )

    # -- what it proves ---------------------------------------------------

    def proves_forwarding(self) -> bool:
        """Forwarding is proven only by server-side receipt at a real address.

        A sent request is not enough (the app can send into a black hole), and a
        reply from the emulator's own NAT alias is not enough (the guest reached
        itself).
        """
        if self.destination in FORBIDDEN_FORWARDING_PROOFS:
            return False
        return _FORWARDING_OBSERVATIONS <= set(self.observed)

    def proves_physical_radio(self) -> bool:
        """Radio behavior needs a physical venue, a non-emulator guest, and a
        client that actually ran.

        A physical device that was merely present proves nothing about its
        radio; a run logged under a physical venue but executed on an emulator
        is still an emulator run. The observation must come from the client
        side — an exit-side byte count alone says nothing about the device's
        link, so it does not satisfy this on its own.
        """
        if self.venue != "physical" or self.emulator:
            return False
        return bool(_CLIENT_OBSERVATIONS & set(self.observed))

    # -- asking it to prove something -------------------------------------

    def assert_may_prove(self, claim: str) -> None:
        """Raise :class:`ClaimError` unless this run can support ``claim``."""
        if claim == "forwarding":
            if self.proves_forwarding():
                return
            if self.destination in FORBIDDEN_FORWARDING_PROOFS:
                raise ClaimError(
                    f"destination {self.destination} is the emulator's own NAT "
                    "alias, not the exit; it cannot prove forwarding"
                )
            missing = sorted(_FORWARDING_OBSERVATIONS - set(self.observed))
            raise ClaimError(
                f"forwarding needs server-side receipt; missing {missing}"
            )
        if claim == _RADIO_ONLY:
            if self.proves_physical_radio():
                return
            if self.emulator:
                raise ClaimError(
                    f"guest {self.guest} is an emulator; an emulator-only run "
                    "cannot prove physical radio behavior"
                )
            raise ClaimError(
                f"venue {self.venue!r} cannot prove physical radio behavior"
            )
        raise ClaimError(f"unknown claim {claim!r}")

    # -- reporting --------------------------------------------------------

    def as_dict(self) -> dict:
        return {
            "venue": self.venue,
            "guest": self.guest,
            "emulator": self.emulator,
            "host": self.host,
            "observed": list(self.observed),
            "destination": self.destination,
            "proves": {
                "forwarding": self.proves_forwarding(),
                "physical_radio": self.proves_physical_radio(),
            },
            "notes": dict(self.notes),
        }


def describe_venue(venue: str, host: str | None = None,
                   guest: str | None = None) -> str:
    """One honest line naming the host and guest, for a PR body or a log.

    Deliberately contains "not physical" for the emulator case so a reader
    skimming the line cannot mistake it for a radio result.
    """
    parts = [f"venue={venue}"]
    if host:
        parts.append(f"host={host}")
    if guest:
        parts.append(f"guest={guest}")
    if venue == "qemu":
        parts.append("qemu/android-vm run: not physical hardware, no radio evidence")
    return " ".join(parts)


def forwarding_observations(sent: bool, connections: int, bytes_seen: int,
                            ) -> tuple[str, ...]:
    """The observations a forwarded-request leg actually produced.

    A forwarding proof needs all three of ``request_sent``, ``exit_received``
    and ``byte_count``; recording only the exit side's view leaves a set that
    can never satisfy :meth:`EvidenceClaim.proves_forwarding`, so a run that
    genuinely forwarded would report as unproven.

    ``sent`` is the guest's own report that the probe left — the lane treats a
    zero exit status from the probe command as that witness. ``connections``
    and ``bytes_seen`` are the listener's independent count. Neither is inferred
    from the other: a connection the listener accepted while our probe failed
    is not attributed to us, and a send that produced no bytes is not a byte
    count.
    """
    observed: list[str] = []
    if sent:
        observed.append("request_sent")
    if connections > 0:
        observed.append("exit_received")
    if bytes_seen > 0:
        observed.append("byte_count")
    return tuple(observed)


def claim_from_environment(observed: tuple[str, ...] = (),
                           destination: str | None = None,
                           **notes) -> EvidenceClaim:
    """Build a claim from the lane's environment variables.

    ``FIPS_QEMU_VENUE`` names the venue; ``PHONE_EXIT_SERIAL`` names the guest.
    A guest is an emulator when it looks like one (``emulator-*``) or when a
    physical device was not declared — the conservative direction, because
    wrongly claiming a physical device is the failure that matters.
    """
    venue = (os.environ.get("FIPS_QEMU_VENUE") or "qemu").strip() or "qemu"
    guest = (os.environ.get("PHONE_EXIT_SERIAL")
             or os.environ.get("FIPS_QEMU_GUEST") or "emulator-5554").strip() \
        or "emulator-5554"
    declared_physical = (os.environ.get("FIPS_PHYSICAL_DEVICE") or "").strip()
    emulator = guest.startswith("emulator-") or declared_physical != guest
    if venue == "physical" and not declared_physical:
        emulator = True
    return EvidenceClaim(
        venue=venue,
        guest=guest,
        emulator=emulator,
        observed=tuple(observed),
        destination=destination,
        host=(os.environ.get("FIPS_QEMU_HOST") or "").strip() or None,
        notes=notes,
    )
