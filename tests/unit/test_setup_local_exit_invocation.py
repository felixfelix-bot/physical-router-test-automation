"""Guards on setup-local-exit.sh's fips-exit CLI invocation.

The script invokes ``fips-exit <subcommand>`` for several operations. The
binary's own ``--help`` output is the authoritative list of valid subcommands.
If the script ever invokes a subcommand that does not exist (e.g. ``serve``,
which fips-exit 0.3.0 does not have), this test fails without needing root,
systemd, or a running daemon.

The test extracts the subcommand names from the script's text and checks them
against the set parsed from the binary's ``--help`` output. A real binary is
used when available; otherwise a representative ``--help`` text is embedded so
the test still runs in CI.
"""
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "qemu-android"
SCRIPT = SCRIPTS / "setup-local-exit.sh"

# Representative --help output from fips-exit 0.3.0 (x86_64-unknown-linux-gnu).
# Kept inline so the test works even when the release binary is not present.
FIPS_EXIT_HELP = """\
fips-exit: turn a Linux fips node into an exit node.

  fips-exit add <npub|fd-address> [name]   allow a client (and apply)
  fips-exit remove <npub|fd-address|name>  remove a client (and apply)
  fips-exit list                           the clients and their addresses
  fips-exit up                             apply the client list (needs fips-exitd running)
  fips-exit down                           remove everything this script made
  fips-exit status                         what is in place right now
  fips-exit accounts                       who else is carried, and for how much (ACCESS=paid)
  fips-exit advert [show]                  say on Nostr that this exit exists; or show what would be said

With ACCESS=paid and the payment service running (fips-exit-payd), packages
are sold for Cashu tokens of the mints in MINTS, and for Lightning invoices
and bitcoin on the chain where one of those mints takes them. What is paid
arrives in a wallet of the service's own:

  fips-exit wallet                                       what the wallet holds at each mint, and what was sold
  fips-exit orders                                       what was paid, by whom, for what
  fips-exit channels                                     the payment channels, where the service takes them

What the wallet holds is taken out of it by these, and by nothing a buyer
does. SWEEP_TO in the config (a Lightning address, a BOLT12 offer or a
BIP-353 name) sends it on by itself, above SWEEP_ABOVE sat at a mint; at
WALLET_CAP sat a mint sells nothing more:

  fips-exit wallet token <sat> [mint]                    a Cashu token of that much: its text is the money
  fips-exit wallet tokens                                the tokens handed out that nobody has redeemed
  fips-exit wallet take-back <name>                      one of those, back into the wallet
  fips-exit wallet pay <invoice> [mint] [--yes]          pay a Lightning invoice out of the wallet (asks first);
                                                         ends with 0 when it is paid, 1 when not, 3 when the
                                                         mint has not said yet
  fips-exit wallet pay <offer> [mint] [--sat <n>] [--yes]
                                                         the same for a BOLT12 offer (lno1…), at a mint that
                                                         pays them (NUT-25): --sat for one that names no amount
  fips-exit wallet sweep [mint]                          send on to SWEEP_TO now, whatever is held; ends alike
  fips-exit wallet out                                   what left the wallet, and what it cost

And packages the operator gives away, without payment:

  fips-exit grant <size> <days> <who>[,<who>…] [label]   a package: size like 1GB, days 0 for no end,
                                                         who an npub or an fd address; prints its key
  fips-exit packages                                     the packages, what each has left, and who is in it
  fips-exit top-up <id> <size> [days]                    more bytes, and more days
  fips-exit members <id> <who>[,<who>…]                  who shares it, in place of who did
  fips-exit revoke <id>                                  take it back

Needs root, iproute2, nftables, and fips-exitd (systemctl start fips-exit).
"""


def _parse_subcommands_from_help(help_text: str) -> set[str]:
    """Extract the set of valid subcommand names from fips-exit --help output.

    The help lists lines like ``  fips-exit <subcommand> ...``. We match the
    word immediately after ``fips-exit`` on each such line.
    """
    subcommands: set[str] = set()
    for line in help_text.splitlines():
        m = re.match(r"\s+fips-exit\s+(\S+)", line)
        if m:
            subcommands.add(m.group(1))
    return subcommands


def _extract_script_subcommands(script_text: str) -> set[str]:
    """Find every ``fips-exit <subcommand>`` invocation in the script text.

    The script calls the binary via ``"$binary" <subcommand>`` or
    ``sudo ... fips-exit <subcommand>``. We match those patterns, skipping
    comments, log messages, and variable assignments.
    """
    subcommands: set[str] = set()
    for line in script_text.splitlines():
        stripped = line.strip()
        # Skip comments
        if stripped.startswith("#"):
            continue
        # Skip log/echo lines — they mention fips-exit but don't invoke it
        if stripped.startswith("log ") or stripped.startswith("echo "):
            continue
        # Pattern 1: "$binary" <subcommand>
        m = re.search(r'"\$binary"\s+([a-z]\S*)', line)
        if m:
            subcommands.add(m.group(1))
        # Pattern 2: direct fips-exit invocation as a command
        # Matches: sudo ... fips-exit up, sudo FIPS_EXIT_DIR=... fips-exit down
        # The subcommand is the last word on the line (or before ||, 2>, etc.)
        m = re.search(r'\bfips-exit\s+(up|down|status|add|remove|list)\b', line)
        if m:
            subcommands.add(m.group(1))
    return subcommands


def _get_real_help() -> str | None:
    """Try to get --help from the real binary; return None if unavailable."""
    candidates = [
        Path.home() / "repos" / "fips-exit-bin" / "fips-exit-0.3.0-x86_64-unknown-linux-gnu" / "fips-exit",
    ]
    for binary in candidates:
        if binary.is_file() and binary.stat().st_mode & 0o111:
            try:
                result = subprocess.run(
                    [str(binary), "--help"],
                    capture_output=True, text=True, timeout=10,
                )
                if result.returncode == 0 and result.stdout.strip():
                    return result.stdout
            except (OSError, subprocess.TimeoutExpired):
                pass
    return None


class TestSubcommandParsing:
    """Verify the parsing logic itself against known help text."""

    def test_parse_subcommands_from_help(self):
        subs = _parse_subcommands_from_help(FIPS_EXIT_HELP)
        # These are the top-level subcommands (not wallet/grant sub-subcommands)
        assert "add" in subs
        assert "remove" in subs
        assert "list" in subs
        assert "up" in subs
        assert "down" in subs
        assert "status" in subs
        assert "accounts" in subs
        assert "advert" in subs
        assert "wallet" in subs
        assert "orders" in subs
        assert "channels" in subs
        assert "grant" in subs
        assert "packages" in subs
        assert "top-up" in subs
        assert "members" in subs
        assert "revoke" in subs
        # 'serve' must NOT be in the set — it does not exist
        assert "serve" not in subs


class TestScriptSubcommands:
    """Verify that every subcommand the script invokes is valid."""

    def test_script_invocations_are_valid_subcommands(self):
        """The core guard: every fips-exit subcommand in the script must exist.

        This test would have caught the 'serve' bug: the script called
        ``"$binary" serve`` but fips-exit 0.3.0 has no 'serve' subcommand.
        """
        script_text = SCRIPT.read_text(encoding="utf-8")
        invoked = _extract_script_subcommands(script_text)

        # Use real binary help if available, otherwise fall back to embedded
        help_text = _get_real_help() or FIPS_EXIT_HELP
        valid = _parse_subcommands_from_help(help_text)

        unknown = invoked - valid
        assert not unknown, (
            f"setup-local-exit.sh invokes subcommand(s) not in fips-exit --help: "
            f"{sorted(unknown)}. Valid subcommands: {sorted(valid)}. "
            f"This would fail at bring-up time."
        )

    def test_script_does_not_invoke_serve(self):
        """Explicit regression guard: 'serve' was the bug."""
        script_text = SCRIPT.read_text(encoding="utf-8")
        invoked = _extract_script_subcommands(script_text)
        assert "serve" not in invoked, (
            "setup-local-exit.sh still invokes 'serve', which fips-exit 0.3.0 "
            "does not have. The daemon is fips-exitd; the admin front-end "
            "uses add/remove/list/up/down/status."
        )

    def test_real_binary_help_matches_embedded(self):
        """If the real binary is present, its help must contain our subcommands."""
        real_help = _get_real_help()
        if real_help is None:
            pytest.skip("fips-exit binary not available; using embedded help")
        real_subs = _parse_subcommands_from_help(real_help)
        embedded_subs = _parse_subcommands_from_help(FIPS_EXIT_HELP)
        # The embedded help is a subset of the real help (the real binary may
        # have more subcommands in newer versions)
        missing = embedded_subs - real_subs
        assert not missing, (
            f"Embedded help lists subcommands not in the real binary: {missing}. "
            f"Update the embedded FIPS_EXIT_HELP."
        )
