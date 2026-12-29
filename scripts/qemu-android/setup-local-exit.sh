#!/usr/bin/env bash
# LAB-1: Stand up an isolated, reversible fips-exit on the local network.
#
# This script creates a minimal fips-exit instance that a QEMU Android guest
# can reach on the 192.168.97.x network. It is:
#   * isolated  — runs under dedicated systemd scopes; does not modify the
#                 host's network config beyond what fips-exit itself does
#   * reversible — a single teardown command removes every artifact
#   * test-only  — uses a local test mint, never a production mint
#
# Usage:
#   scripts/qemu-android/setup-local-exit.sh start   # create + start
#   scripts/qemu-android/setup-local-exit.sh stop    # stop + remove
#   scripts/qemu-android/setup-local-exit.sh status  # show state
#
# Environment:
#   FIPS_EXIT_TEST_MINT   test mint URL (default: http://127.0.0.1:3338)
#   FIPS_EXIT_PORT        exit listen port (default: 5170)
#   FIPS_EXIT_HOST        bind address (default: 0.0.0.0 — must be reachable
#                         from the QEMU guest's NAT gateway)
#   FIPS_EXIT_DATA_DIR    state directory (default: ~/.local/share/fips-exit-lab)
#
# Requirements:
#   - passwordless sudo (fips-exitd needs root for TUN/nftables)
#   - /dev/net/tun
#   - nftables (nft)
#   - iproute2
#   - fips-exit release binaries (fips-exit, fips-exitd, fips-exit-payd)
#
# The script does NOT:
#   * modify any router config
#   * touch the v1 TollGate at 192.168.97.1
#   * install system packages
#   * create persistent systemd units (uses systemd-run --scope)
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"

# --- Configuration ----------------------------------------------------------

EXIT_PORT="${FIPS_EXIT_PORT:-5170}"
EXIT_HOST="${FIPS_EXIT_HOST:-0.0.0.0}"
TEST_MINT="${FIPS_EXIT_TEST_MINT:-http://127.0.0.1:3338}"
DATA_DIR="${FIPS_EXIT_DATA_DIR:-$HOME/.local/share/fips-exit-lab}"
SCOPE_EXITD="fips-exit-lab-daemon"
SCOPE_PAYD="fips-exit-lab-payd"

# --- Helpers ----------------------------------------------------------------

log() { echo "[setup-local-exit] $*"; }
die() { echo "[setup-local-exit] ERROR: $*" >&2; exit 1; }

# Find the release directory containing fips-exit, fips-exitd, fips-exit-payd.
find_release_dir() {
    local dir
    # 1. Explicit override
    if [ -n "${FIPS_EXIT_RELEASE_DIR:-}" ] && [ -d "$FIPS_EXIT_RELEASE_DIR" ]; then
        echo "$FIPS_EXIT_RELEASE_DIR"
        return 0
    fi
    # 2. Pre-built release next to the repo or in ~/repos
    for dir in \
        "$REPO_ROOT/../fips-exit-bin/fips-exit-0.3.0-x86_64-unknown-linux-gnu" \
        "$HOME/repos/fips-exit-bin/fips-exit-0.3.0-x86_64-unknown-linux-gnu"; do
        if [ -f "$dir/fips-exit" ] && [ -x "$dir/fips-exit" ]; then
            echo "$dir"
            return 0
        fi
    done
    # 3. Source build
    if [ -d "$HOME/repos/fips-exit-src" ]; then
        dir="$HOME/repos/fips-exit-src/target/release"
        if [ -x "$dir/fips-exit" ]; then
            echo "$dir"
            return 0
        fi
    fi
    return 1
}

# Check if a scope is active.
scope_active() {
    sudo systemctl is-active "$1" >/dev/null 2>&1
}

# Check if the exit is already running (daemon scope is the marker).
is_running() {
    scope_active "$SCOPE_EXITD"
}

# Wait for the exit to answer on its terms endpoint.
wait_ready() {
    local url="http://127.0.0.1:${EXIT_PORT}/v1/terms"
    local attempts=20
    while [ "$attempts" -gt 0 ]; do
        if curl -sf --max-time 2 "$url" >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
        attempts=$((attempts - 1))
    done
    return 1
}

# --- Commands ---------------------------------------------------------------

cmd_start() {
    if is_running; then
        log "already running (scope=$SCOPE_EXITD)"
        return 0
    fi

    local release_dir
    if ! release_dir="$(find_release_dir)"; then
        die "no fips-exit release found; set FIPS_EXIT_RELEASE_DIR or build from source"
    fi
    local fips_exit="$release_dir/fips-exit"
    local fips_exitd="$release_dir/fips-exitd"
    local fips_exit_payd="$release_dir/fips-exit-payd"

    # Verify all three binaries exist
    for bin in "$fips_exit" "$fips_exitd" "$fips_exit_payd"; do
        if [ ! -f "$bin" ] || [ ! -x "$bin" ]; then
            die "missing or non-executable: $bin"
        fi
    done
    log "using release: $release_dir"

    # Verify prerequisites
    if ! sudo -n true 2>/dev/null; then
        die "passwordless sudo required (fips-exitd needs root for TUN/nftables)"
    fi
    if [ ! -c /dev/net/tun ]; then
        die "/dev/net/tun not found; fips-exitd cannot create a TUN device"
    fi
    if ! command -v nft >/dev/null 2>&1; then
        die "nft (nftables) not found; fips-exit needs it for the firewall"
    fi
    if ! command -v ip >/dev/null 2>&1; then
        die "iproute2 not found; fips-exit needs it for routes"
    fi

    mkdir -p "$DATA_DIR"

    # Generate a throwaway Nostr key for this lab instance. The key is stored
    # in the data dir and deleted on teardown — it is not a real identity.
    if [ ! -f "$DATA_DIR/nsec" ]; then
        log "generating throwaway nsec"
        python3 -c "import secrets; print(secrets.token_hex(32))" > "$DATA_DIR/nsec"
        chmod 600 "$DATA_DIR/nsec"
    fi

    # Write the config that fips-exit and fips-exit-payd actually read.
    # FIPS_EXIT_DIR tells the admin script where to find it; the payd binary
    # reads /etc/fips-exit/config by default but respects the same env var
    # when run under systemd-run --setenv.
    log "writing config to $DATA_DIR/config"
    cat > "$DATA_DIR/config" <<EOF
# LAB-1 test-only fips-exit config. Deleted on teardown.
ACCESS=paid
PRICE_MSAT_PER_GB=2000000
PACKAGES="1gb:1GB:1500:30"
MINTS="$TEST_MINT"
PAY_PORT=$EXIT_PORT
TUN=fipsexit0
EOF

    # Create an empty client list (the QEMU guest will be added by E2E-1).
    touch "$DATA_DIR/clients"

    log "starting fips-exitd (daemon, needs root for TUN/nftables)"
    log "  test mint: $TEST_MINT"
    log "  data dir:  $DATA_DIR"
    log "  port:      $EXIT_PORT"
    log "  scope:     $SCOPE_EXITD"

    # Start fips-exitd as root in a transient scope. The daemon creates the
    # TUN device (fipsexit0) and waits for clients. It needs CAP_NET_ADMIN.
    sudo systemd-run --scope --unit="$SCOPE_EXITD" \
        --working-directory="$DATA_DIR" \
        --setenv=FIPS_EXIT_DIR="$DATA_DIR" \
        --setenv=RUST_LOG=info \
        "$fips_exitd" \
            --clients "$DATA_DIR/clients" \
            --tun fipsexit0 \
            --control "$DATA_DIR/control.sock" \
        &

    # Wait for the TUN device to appear (the daemon creates it).
    local attempts=10
    while [ "$attempts" -gt 0 ]; do
        if ip link show fipsexit0 >/dev/null 2>&1; then
            break
        fi
        sleep 0.5
        attempts=$((attempts - 1))
    done
    if ! ip link show fipsexit0 >/dev/null 2>&1; then
        log "WARNING: fipsexit0 TUN device did not appear within 5s"
        log "check: sudo journalctl -u $SCOPE_EXITD"
    fi

    log "starting fips-exit-payd (HTTP terms on :$EXIT_PORT)"
    # Start fips-exit-payd as root in a transient scope. It reads the config
    # for MINTS, PAY_PORT, ACCESS and serves /v1/terms.
    sudo systemd-run --scope --unit="$SCOPE_PAYD" \
        --working-directory="$DATA_DIR" \
        --setenv=FIPS_EXIT_DIR="$DATA_DIR" \
        --setenv=STATE_DIRECTORY="$DATA_DIR/payd-state" \
        --setenv=RUNTIME_DIRECTORY="$DATA_DIR/payd-run" \
        "$fips_exit_payd" \
        &

    # Give payd a moment to bind its port.
    sleep 1

    log "applying fips-exit up (routes, NAT, firewall)"
    # fips-exit up sets up the nftables table, routes, and NAT for clients.
    # It needs root and the daemon's TUN device to exist.
    sudo FIPS_EXIT_DIR="$DATA_DIR" "$fips_exit" up || {
        log "WARNING: fips-exit up failed; the exit may not forward traffic"
        log "check: sudo journalctl -u $SCOPE_EXITD -u $SCOPE_PAYD"
    }

    if wait_ready; then
        log "ready: http://${EXIT_HOST}:${EXIT_PORT}/v1/terms"
        log "to use with QEMU lane: export FIPS_QEMU_EXIT_URL=http://$(hostname -I | awk '{print $1}'):${EXIT_PORT}"
    else
        log "WARNING: exit did not become ready within 20s"
        log "check: sudo journalctl -u $SCOPE_EXITD -u $SCOPE_PAYD"
        return 1
    fi
}

cmd_stop() {
    local release_dir
    if ! release_dir="$(find_release_dir)"; then
        log "WARNING: no fips-exit release found; cannot run fips-exit down"
    fi

    if ! is_running && ! scope_active "$SCOPE_PAYD"; then
        log "not running"
        # Still clean up the data dir if it exists
        if [ -d "$DATA_DIR" ]; then
            log "cleaning up data dir: $DATA_DIR"
            rm -rf "$DATA_DIR"
        fi
        return 0
    fi

    log "tearing down fips-exit"

    # 1. fips-exit down: removes nftables table, routes, firewall rules.
    if [ -n "${release_dir:-}" ]; then
        local fips_exit="$release_dir/fips-exit"
        if [ -f "$fips_exit" ] && [ -x "$fips_exit" ]; then
            log "running fips-exit down"
            sudo FIPS_EXIT_DIR="$DATA_DIR" "$fips_exit" down 2>/dev/null || true
        fi
    fi

    # 2. Stop the payment service scope.
    if scope_active "$SCOPE_PAYD"; then
        log "stopping payd scope=$SCOPE_PAYD"
        sudo systemctl stop "$SCOPE_PAYD" 2>/dev/null || true
    fi

    # 3. Stop the daemon scope. This kills fips-exitd, which removes the TUN.
    if scope_active "$SCOPE_EXITD"; then
        log "stopping daemon scope=$SCOPE_EXITD"
        sudo systemctl stop "$SCOPE_EXITD" 2>/dev/null || true
    fi

    # Wait for the port to be released.
    local attempts=5
    while [ "$attempts" -gt 0 ]; do
        if ! curl -sf --max-time 1 "http://127.0.0.1:${EXIT_PORT}/v1/terms" >/dev/null 2>&1; then
            break
        fi
        sleep 1
        attempts=$((attempts - 1))
    done

    # 4. Remove the data dir (config, nsec, clients, sockets, state).
    log "cleaning up data dir: $DATA_DIR"
    rm -rf "$DATA_DIR"
    log "teardown complete"
}

cmd_status() {
    if is_running; then
        log "daemon: running (scope=$SCOPE_EXITD)"
    else
        log "daemon: not running"
    fi
    if scope_active "$SCOPE_PAYD"; then
        log "payd:   running (scope=$SCOPE_PAYD)"
    else
        log "payd:   not running"
    fi
    if [ -d "$DATA_DIR" ]; then
        log "data:   $DATA_DIR"
    fi
    local release_dir
    if release_dir="$(find_release_dir)" 2>/dev/null; then
        local fips_exit="$release_dir/fips-exit"
        if [ -f "$fips_exit" ] && [ -x "$fips_exit" ]; then
            log "--- fips-exit status ---"
            sudo FIPS_EXIT_DIR="$DATA_DIR" "$fips_exit" status 2>&1 || true
        fi
    fi
    if is_running; then
        curl -sf "http://127.0.0.1:${EXIT_PORT}/v1/terms" 2>/dev/null | python3 -m json.tool 2>/dev/null || true
    fi
}

# --- Main -------------------------------------------------------------------

case "${1:-}" in
    start)  cmd_start ;;
    stop)   cmd_stop ;;
    status) cmd_status ;;
    *)
        echo "usage: $0 {start|stop|status}"
        exit 2
        ;;
esac
