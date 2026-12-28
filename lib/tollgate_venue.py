"""Two different things on one network, and a probe that keeps them apart.

Recon (2026-12-26) found a live v1 TollGate at 192.168.97.1 on the fleet
network, and no fips-exit anywhere on it. Those are not the same service, and
conflating them would produce the most misleading result this lane could
produce: a green "exit works" run that only ever touched a captive-portal gate.

The difference is not cosmetic:

  * a v1 TollGate gate is **MAC / captive-portal bound** — it admits a device by
    its link identity and gates HTTP;
  * a fips-exit is **npub-bound paid forwarding** — it admits a peer by its
    FIPS identity and forwards packets for pay.

So the gate is useful here for exactly one thing: proving the QEMU guest sits on
the same network as a real TollGate (a presence/regression check). It is never
the destination of a forwarding proof. This module makes that mechanical.
"""
from __future__ import annotations

from dataclasses import dataclass

# The roles a host on the lab network can play. Only one of them forwards.
EXIT_ROLE = "fips-exit"
GATE_ROLE = "tollgate-v1-gate"

DEFAULT_GATE_URL = "http://192.168.97.1:2121/"
GATE_ADVERT_KIND = 10021


class VenueError(Exception):
    """A venue is being used for a role it cannot fill."""


@dataclass(frozen=True)
class NetworkVenue:
    """A service on the lab network, with the role it is allowed to play."""

    role: str
    url: str
    host: str
    reachable: bool = False
    status: int | None = None
    detail: dict | None = None

    def __post_init__(self):
        if self.role not in (EXIT_ROLE, GATE_ROLE):
            raise VenueError(f"unknown venue role {self.role!r}")

    @property
    def is_exit(self) -> bool:
        return self.role == EXIT_ROLE

    def assert_role(self, role: str) -> None:
        """Refuse to let a venue stand in for a role it does not have."""
        if role == EXIT_ROLE and not self.is_exit:
            raise VenueError(
                f"{self.url} is a {self.role}: it is MAC/captive-portal bound, "
                "not npub-bound paid forwarding, and cannot serve as the exit"
            )
        if role == GATE_ROLE and self.is_exit:
            raise VenueError(f"{self.url} is an exit, not a v1 gate")

    def as_dict(self) -> dict:
        return {
            "role": self.role,
            "url": self.url,
            "host": self.host,
            "reachable": self.reachable,
            "status": self.status,
            "detail": dict(self.detail or {}),
            "may_serve_as_exit": self.is_exit,
        }


def probe_gate(url: str = DEFAULT_GATE_URL, timeout: float = 8.0,
               opener=None) -> NetworkVenue:
    """Read-only presence check for a v1 TollGate gate.

    GET only. It never posts, never pays, and never touches the gate's config:
    the fleet reaches this gate as a black box, and recon confirmed SSH is
    root-only. A non-200 is recorded, not raised — presence is the question, and
    "reachable but unhealthy" is a useful answer.

    ``urllib`` RAISES ``HTTPError`` for a non-2xx answer, so the status has to
    be read off the exception: a broad ``except`` alone recorded ``status=None``
    and made a 503 indistinguishable from a dead network.
    """
    import urllib.error
    from urllib.parse import urlparse

    host = urlparse(url).hostname or ""
    status = None
    reachable = False
    try:
        if opener is not None:
            status = opener(url, timeout)
        else:
            import urllib.request
            with urllib.request.urlopen(url, timeout=timeout) as response:
                status = response.status
        reachable = status is not None and 200 <= status < 400
    except urllib.error.HTTPError as exc:  # answered, but not 2xx
        status = exc.code
        reachable = False
    except Exception:  # noqa: BLE001 — unreachable is a result, not a crash
        reachable = False
    return NetworkVenue(
        role=GATE_ROLE, url=url, host=host, reachable=reachable, status=status,
        detail={"probe": "read-only GET", "advert_kind": GATE_ADVERT_KIND},
    )


def venue_from_environment(env: dict) -> NetworkVenue:
    """The venue the lane was pointed at, with its role read from the env.

    ``FIPS_QEMU_EXIT_URL`` names the exit (a local fips-exit, per LAB-1).
    ``TOLLGATE_GATE_URL`` names the v1 gate used only for the presence check.
    They are separate variables on purpose: one env var cannot mean both.

    Both are read with ``or`` rather than ``dict.get(k, default)``: an exported
    but empty value means "not set", which is what a caller forwarding optional
    variables as ``NAME=''`` intends.
    """
    gate_url = (env.get("TOLLGATE_GATE_URL") or DEFAULT_GATE_URL).strip() \
        or DEFAULT_GATE_URL
    exit_url = (env.get("FIPS_QEMU_EXIT_URL") or "").strip()
    if exit_url:
        return NetworkVenue(role=EXIT_ROLE, url=exit_url,
                            host=urlparse_host(exit_url))
    return NetworkVenue(role=GATE_ROLE, url=gate_url,
                        host=urlparse_host(gate_url))


def urlparse_host(url: str) -> str:
    from urllib.parse import urlparse
    return urlparse(url).hostname or ""
