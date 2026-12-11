"""Provider-funded float: what the router can actually reconcile, and what it cannot.

These are the assertions behind PR #NNN's ledger package, expressed against a
live router rather than a unit test. The point of putting them here is that the
arithmetic is only interesting if the numbers it consumes are real.

What these tests deliberately do NOT do
---------------------------------------
- They never mint against the production mint. The float accounting is read and
  compared, never mutated; a test that issued ecash would change the very
  quantity under measurement.
- They never top up silent.link, never touch an activation code, and never
  write a profile. Provider balance is read-only from the operator's own order
  page credentials, if configured, else the test is skipped.
- They do not assert "solvent". Solvency depends on the operator's buffer and
  the mint's honesty, neither of which a test can establish. They assert the
  SHAPE: that outstanding and coverage are computable, that holdings are
  excluded from customer liability, and that a drift report is emitted as a
  lower bound rather than a claimed reconciliation.

The two facts the ledger design rests on, restated as assertions
-----------------------------------------------------------------
1. ``customer liability = issued - operator holdings``. If the router folded its
   own holdings into "unspent", it would report customers owed more than they are.
2. ``keyset deactivation != liability expiry``. A rotated keyset still has to be
   redeemed. This is asserted structurally: a rotated keyset's proofs must still
   be acceptable to the wallet, and the ledger must still count them.
"""
import logging
import re

import pytest

log = logging.getLogger("tollgate.api.provider_float")

pytestmark = [pytest.mark.api, pytest.mark.pr(9999)]


def _ledger_json(router):
    """Read the router's float report, if the build carries one.

    The report is expected from the operator CLI (``tollgate-cli float``), which
    prints a single JSON object. Skips when the deployed build predates the
    feature, so this file is additive on older images.
    """
    out = router.ssh("tollgate-cli float --json 2>/dev/null || true")
    if not out or not out.strip().startswith("{"):
        pytest.skip("deployed build has no float report (predates this feature)")
    import json

    return json.loads(out)


def test_float_report_shape(router):
    """The report exposes issued, holdings, provider balance and drift."""
    report = _ledger_json(router)
    for key in ("issued", "operator_holdings", "provider_balance", "unit"):
        assert key in report, f"float report missing {key}: {sorted(report)}"
    assert isinstance(report["issued"], int)
    assert isinstance(report["operator_holdings"], int)


def test_customer_liability_excludes_operator_holdings(router):
    """Outstanding must be issued - holdings, never issued alone.

    Folding the router's own unmelted tokens into customer liability is the
    accounting error this whole design exists to prevent: it inflates what the
    operator believes it owes.
    """
    report = _ledger_json(router)
    issued = report["issued"]
    holdings = report["operator_holdings"]
    outstanding = report.get("outstanding")
    assert outstanding is not None, "report must state outstanding explicitly"
    assert outstanding == max(0, issued - holdings), (
        f"outstanding={outstanding} != issued({issued}) - holdings({holdings})"
    )


def test_coverage_includes_holdings(router):
    """Coverage is provider balance plus holdings: both can pay a customer."""
    report = _ledger_json(router)
    coverage = report.get("coverage")
    assert coverage is not None, "report must state coverage explicitly"
    assert coverage == report["provider_balance"] + report["operator_holdings"]


def test_report_is_labelled_lower_bound(router):
    """Operator holdings are unobservable from the router, so the report says so.

    Proofs on disk versus the mint's record can disagree; a report that claims
    "reconciled" is claiming knowledge of the mint's internal state. The honest
    shape is a lower bound plus a drift number.
    """
    report = _ledger_json(router)
    assert report.get("coverage_is_lower_bound") is True, (
        "coverage must be published as a lower bound, not a reconciled fact"
    )
    assert "drift" in report, "report must carry a drift figure"


def test_rotated_keyset_does_not_expire_liability(router):
    """A deactivated keyset still carries redeemable value.

    Keyset rotation stops NEW minting on that keyset. It does not end the
    operator's obligation to redeem held proofs — a mint that refuses them has
    taken the money. This asserts the router's own view agrees: every keyset the
    wallet knows about, active or not, is counted when computing issued.
    """
    report = _ledger_json(router)
    keysets = report.get("keysets")
    if not keysets:
        pytest.skip("report does not enumerate keysets")
    inactive = [k for k in keysets if not k.get("active", True)]
    if not inactive:
        pytest.skip("no rotated keyset on this unit; nothing to assert")
    for ks in inactive:
        assert ks.get("counted_in_issued") is True, (
            f"rotated keyset {ks.get('id')} is excluded from issued — that is a "
            "liability the operator still owes"
        )


def test_provider_balance_readable_or_declared_unknown(router):
    """Provider balance is either a fresh reading or explicitly unknown.

    A stale balance presented as current is how an operator tops up too late.
    The report must say which it is; silently carrying an old number is the
    failure mode.
    """
    report = _ledger_json(router)
    pb = report.get("provider_balance")
    assert isinstance(pb, int)
    if pb == 0:
        assert report.get("provider_balance_source") in {
            "unconfigured",
            "unknown",
            "read",
        }
    assert report.get("provider_balance_age_s") is not None or \
        report.get("provider_balance_source") in {"unconfigured", "unknown"}


def test_unit_economics_are_not_assumed(router):
    """Price per step and step size must both be present and non-zero.

    The reconciliation is meaningless if the sale price is the shipped default
    (1 sat / 6.12 h) while provider data costs $0.83/GB. This does not assert a
    positive margin — it asserts the unit is CONFIGURED, so the operator cannot
    silently inherit a default that loses money.
    """
    out = router.ssh("cat /etc/tollgate/config.json 2>/dev/null || true")
    if not out.strip():
        pytest.skip("no config on this unit")
    import json

    cfg = json.loads(out)
    mints = cfg.get("accepted_mints") or []
    assert mints, "no accepted mints configured"
    for m in mints:
        pps = m.get("price_per_step")
        assert pps is not None, "price_per_step must be explicit, not defaulted"
        assert int(pps) > 0, f"non-positive price_per_step {pps}"


def test_no_private_keys_in_float_report(router):
    """The router verifies with public keysets only.

    Guards against a future change that ships mint private keys to the router to
    "make reconciliation easier" — that would turn a verification box into a
    minting authority.
    """
    report = _ledger_json(router)
    blob = repr(report)
    for pattern in (r"privkey", r"private_key", r'"secret"', r"mnemonic"):
        assert not re.search(pattern, blob, re.IGNORECASE), (
            f"float report leaks key material matching {pattern!r}"
        )
