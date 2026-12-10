"""Offline guest-isolation evidence assessment; never opens sockets or changes a DUT.

PASS means the supplied observations satisfy this bounded matrix, not that this
module independently authenticated them or proved general network security.
"""

from itertools import product

_PEER = ("same_bss", "cross_bss", "wired_guest")
_ONE_WAY = ("router_management", "seller_private_lan", "router_lan")
REQUIRED = tuple(product(_PEER, ("ipv4", "ipv6"), ("a_to_b", "b_to_a"))) + tuple(
    product(_ONE_WAY, ("ipv4", "ipv6"), ("a_to_b",))
)
_CONTROLS = (
    "baseline_allowed", "restored_allowed", "listener_healthy", "path_verified",
    "clients_present", "dhcp_ok", "dns_ok", "portal_ok",
)


def classify(row: dict) -> str:
    """Classify one controlled allow/block/restore observation, fail-closed."""
    if any(not isinstance(row.get(key), str) or not row[key].strip()
           for key in ("identity", "lease", "trace")):
        return "NOT_VERIFIED"
    if row.get("boundary") in _PEER and row.get("medium") != "physical_wifi":
        return "NOT_VERIFIED"
    if row.get("medium") not in ("physical_wifi", "wired"):
        return "NOT_VERIFIED"
    if any(row.get(key) is not True for key in _CONTROLS):
        return "NOT_VERIFIED"
    reachable = row.get("blocked_reachable")
    if reachable is True:
        return "FAIL"
    if reachable is False:
        return "PASS"
    return "NOT_VERIFIED"


def evaluate(rows: list[dict]) -> dict:
    """Missing cells stay NOT_VERIFIED; duplicates/unknown scopes are invalid.

    References are opaque private artifact paths, not fetched or trusted here.
    Callers must inspect their provenance before treating PASS as measured fact.
    """
    cells = {"/".join(key): "NOT_VERIFIED" for key in REQUIRED}
    seen = set()
    for row in rows:
        key = (row.get("boundary", ""), row.get("family", ""), row.get("direction", ""))
        if key not in REQUIRED or key in seen:
            raise ValueError(f"unknown or duplicate isolation cell: {key!r}")
        seen.add(key)
        cells["/".join(key)] = classify(row)
    values = set(cells.values())
    status = "FAIL" if "FAIL" in values else "NOT_VERIFIED" if "NOT_VERIFIED" in values else "PASS"
    return {"status": status, "cells": cells}
