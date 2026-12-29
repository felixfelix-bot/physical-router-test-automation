"""Live smoke test for setup-local-exit.sh start/stop cycle.

Opt-in: set PRTA_LIVE_EXIT_SMOKE=1 to run. Requires:
  - passwordless sudo
  - /dev/net/tun
  - nftables (nft)
  - iproute2
  - fips-exit release binaries
  - a running fips mesh (fips0 with a fips address)
  - /etc/fips/fips.pub

The test runs `start`, asserts the exit answers on :5170/v1/terms with HTTP
200, asserts `fips-exit status` reports the daemon running, then runs `stop`
and asserts :5170 is closed, the nft table is absent, and the data dir is
removed.

Without PRTA_LIVE_EXIT_SMOKE=1 every test skips with a reason.
"""
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "qemu-android" / "setup-local-exit.sh"

PRTA_LIVE = os.environ.get("PRTA_LIVE_EXIT_SMOKE", "") == "1"

# The fips-exit binary directory
EXIT_BIN_DIR = (
    Path.home() / "repos" / "fips-exit-bin" / "fips-exit-0.3.0-x86_64-unknown-linux-gnu"
)
FIPS_EXIT = EXIT_BIN_DIR / "fips-exit"

SMOKE_DATA_DIR = "/tmp/fips-exit-smoke-test"


def _skip_unless_live():
    if not PRTA_LIVE:
        pytest.skip("PRTA_LIVE_EXIT_SMOKE is not 1; set it to run the live smoke test")


def _has_sudo() -> bool:
    """Check passwordless sudo is available."""
    try:
        r = subprocess.run(
            ["sudo", "-n", "true"], capture_output=True, timeout=5,
        )
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _port_open(port: int, host: str = "127.0.0.1") -> bool:
    """Check if a TCP port is open."""
    import socket
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except (OSError, socket.timeout):
        return False


def _nft_table_present() -> bool:
    """Check if the fips-exit nftables table exists (inet family)."""
    try:
        r = subprocess.run(
            ["sudo", "nft", "list", "table", "inet", "fips_exit"],
            capture_output=True, timeout=5,
        )
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _http_status(url: str) -> int | None:
    """GET a URL and return the HTTP status code, or None on failure."""
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return None


@pytest.mark.skipif(not PRTA_LIVE, reason="PRTA_LIVE_EXIT_SMOKE not set")
class TestLiveExitSmoke:
    """Live start/stop cycle for the local fips-exit."""

    def test_prerequisites(self):
        """Verify the host can actually run the smoke test."""
        _skip_unless_live()
        assert _has_sudo(), "passwordless sudo required"
        assert Path("/dev/net/tun").exists(), "/dev/net/tun required"
        assert shutil.which("nft") is not None, "nft (nftables) required"
        assert shutil.which("ip") is not None, "iproute2 required"
        assert FIPS_EXIT.is_file(), f"fips-exit binary not found: {FIPS_EXIT}"
        assert Path("/etc/fips/fips.pub").exists(), "/etc/fips/fips.pub required"
        # Check fips0 exists
        r = subprocess.run(
            ["ip", "link", "show", "fips0"], capture_output=True, timeout=5,
        )
        assert r.returncode == 0, "fips0 interface required (is the mesh running?)"

    @pytest.mark.timeout(120)
    def test_start_makes_exit_reachable(self):
        """start must bring up fips-exitd + fips-exit-payd and serve /v1/terms."""
        _skip_unless_live()
        # Ensure clean state
        subprocess.run(
            ["bash", str(SCRIPT), "stop"],
            capture_output=True, timeout=30,
            env={**os.environ, "FIPS_EXIT_DATA_DIR": SMOKE_DATA_DIR},
        )

        # Start
        result = subprocess.run(
            ["bash", str(SCRIPT), "start"],
            capture_output=True, text=True, timeout=90,
            env={**os.environ, "FIPS_EXIT_DATA_DIR": SMOKE_DATA_DIR},
        )
        print(f"start stdout: {result.stdout}")
        print(f"start stderr: {result.stderr}")
        assert result.returncode == 0, f"start failed: {result.stderr}"

        # Assert HTTP terms endpoint answers with 200
        status = _http_status("http://127.0.0.1:5170/v1/terms")
        assert status == 200, f"expected 200 from /v1/terms, got {status}"

        # Assert fips-exit status shows daemon running
        status_result = subprocess.run(
            ["sudo", f"FIPS_EXIT_DIR={SMOKE_DATA_DIR}", str(FIPS_EXIT), "status"],
            capture_output=True, text=True, timeout=10,
        )
        print(f"fips-exit status: {status_result.stdout}")
        assert "running" in status_result.stdout.lower(), (
            f"fips-exit status does not show daemon running: {status_result.stdout}"
        )
        assert "present" in status_result.stdout.lower(), (
            f"fips-exit status does not show nft table present: {status_result.stdout}"
        )
        assert "answering" in status_result.stdout.lower(), (
            f"fips-exit status does not show payd answering: {status_result.stdout}"
        )

    def test_stop_fully_reverts(self):
        """stop must kill all scopes, close :5170, remove nft table and data dir."""
        _skip_unless_live()
        # Stop
        result = subprocess.run(
            ["bash", str(SCRIPT), "stop"],
            capture_output=True, text=True, timeout=30,
            env={**os.environ, "FIPS_EXIT_DATA_DIR": SMOKE_DATA_DIR},
        )
        print(f"stop stdout: {result.stdout}")
        print(f"stop stderr: {result.stderr}")

        # Assert :5170 is closed
        time.sleep(1)  # give the port a moment to release
        assert not _port_open(5170), ":5170 is still open after stop"

        # Assert nft table is gone (inet family, table name fips_exit)
        assert not _nft_table_present(), "nftables inet fips_exit table still present after stop"

        # Assert data dir is removed
        assert not Path(SMOKE_DATA_DIR).exists(), (
            f"data dir {SMOKE_DATA_DIR} still exists after stop"
        )

        # Assert all scopes/services are gone
        for unit in ("fips-exit-lab-daemon", "fips-exit-lab-payd", "fips-exit-lab-proxy"):
            r = subprocess.run(
                ["systemctl", "is-active", f"{unit}.scope"],
                capture_output=True, timeout=5,
            )
            r2 = subprocess.run(
                ["systemctl", "is-active", f"{unit}.service"],
                capture_output=True, timeout=5,
            )
            assert r.stdout.strip() != b"active" and r2.stdout.strip() != b"active", (
                f"{unit} is still active after stop"
            )
