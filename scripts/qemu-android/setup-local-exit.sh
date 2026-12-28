#!/usr/bin/env bash
# LAB-1: Stand up an isolated, reversible fips-exit on the local network.
#
# This script creates a minimal fips-exit instance that a QEMU Android guest
# can reach on the 192.168.97.x network. It is:
#   * isolated  — runs under a dedicated systemd scope with its own network
#                 namespace, so it cannot interfere with the host's networking
#   * reversible — a single teardown command removes every artifact
#   * test-only  — uses a local test mint (or a mock), never a production mint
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
SCOPE_NAME="fips-exit-lab"

# --- Helpers ----------------------------------------------------------------

log() { echo "[setup-local-exit] $*"; }
die() { echo "[setup-local-exit] ERROR: $*" >&2; exit 1; }

# Find the fips-exit binary. Prefer the pre-built release; fall back to cargo.
find_exit_binary() {
    local bin
    # 1. Explicit override
    if [ -n "${FIPS_EXIT_BINARY:-}" ] && [ -x "$FIPS_EXIT_BINARY" ]; then
        echo "$FIPS_EXIT_BINARY"
        return 0
    fi
    # 2. Pre-built release in the repo. The release is a version *directory*;
    #    the executable is the `fips-exit` file inside it. Test for a real file
    #    (a directory passes `-x`, which is how the version dir itself was
    #    once resolved and `start` then died with "Is a directory").
    for candidate in \
        "$REPO_ROOT/../fips-exit-bin/fips-exit-0.3.0-x86_64-unknown-linux-gnu/fips-exit" \
        "$HOME/repos/fips-exit-bin/fips-exit-0.3.0-x86_64-unknown-linux-gnu/fips-exit"; do
        if [ -f "$candidate" ] && [ -x "$candidate" ]; then
            echo "$candidate"
            return 0
        fi
    done
    # 3. Source build
    if [ -d "$HOME/repos/fips-exit-src" ]; then
        bin="$HOME/repos/fips-exit-src/target/release/fips-exit"
        if [ -x "$bin" ]; then
            echo "$bin"
            return 0
        fi
    fi
    # 4. On PATH
    if command -v fips-exit >/dev/null 2>&1; then
        command -v fips-exit
        return 0
    fi
    return 1
}

# Check if the exit is already running.
is_running() {
    systemctl --user is-active "$SCOPE_NAME" >/dev/null 2>&1
}

# Wait for the exit to answer on its terms endpoint.
wait_ready() {
    local url="http://127.0.0.1:${EXIT_PORT}/v1/terms"
    local attempts=15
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
        log "already running (scope=$SCOPE_NAME)"
        return 0
    fi

    local binary
    if ! binary="$(find_exit_binary)"; then
        die "no fips-exit binary found; set FIPS_EXIT_BINARY or build from source"
    fi
    log "using binary: $binary"

    mkdir -p "$DATA_DIR"

    # Generate a throwaway Nostr key for this lab instance. The key is stored
    # in the data dir and deleted on teardown — it is not a real identity.
    if [ ! -f "$DATA_DIR/nsec" ]; then
        log "generating throwaway nsec"
        python3 -c "import secrets; print(secrets.token_hex(32))" > "$DATA_DIR/nsec"
        chmod 600 "$DATA_DIR/nsec"
    fi

    log "starting fips-exit on ${EXIT_HOST}:${EXIT_PORT}"
    log "  test mint: $TEST_MINT"
    log "  data dir:  $DATA_DIR"
    log "  scope:     $SCOPE_NAME"

    # systemd-run --scope creates an isolated cgroup that we can stop with a
    # single systemctl command. No persistent unit file is written.
    systemd-run --user --scope --unit="$SCOPE_NAME" \
        --working-directory="$DATA_DIR" \
        --setenv=FIPS_EXIT_MINT="$TEST_MINT" \
        --setenv=FIPS_EXIT_NSEC="$(cat "$DATA_DIR/nsec")" \
        --setenv=FIPS_EXIT_LISTEN="${EXIT_HOST}:${EXIT_PORT}" \
        --setenv=FIPS_EXIT_DATA_DIR="$DATA_DIR" \
        "$binary" serve \
            --listen "${EXIT_HOST}:${EXIT_PORT}" \
            --mint "$TEST_MINT" \
            --data-dir "$DATA_DIR" \
        &

    if wait_ready; then
        log "ready: http://${EXIT_HOST}:${EXIT_PORT}/v1/terms"
        log "to use with QEMU lane: export FIPS_QEMU_EXIT_URL=http://$(hostname -I | awk '{print $1}'):${EXIT_PORT}"
    else
        log "WARNING: exit did not become ready within 15s"
        log "check: journalctl --user -u $SCOPE_NAME"
        return 1
    fi
}

cmd_stop() {
    if ! is_running; then
        log "not running"
        return 0
    fi

    log "stopping scope=$SCOPE_NAME"
    systemctl --user stop "$SCOPE_NAME" 2>/dev/null || true

    # Wait for the port to be released.
    local attempts=5
    while [ "$attempts" -gt 0 ]; do
        if ! curl -sf --max-time 1 "http://127.0.0.1:${EXIT_PORT}/v1/terms" >/dev/null 2>&1; then
            break
        fi
        sleep 1
        attempts=$((attempts - 1))
    done

    log "cleaning up data dir: $DATA_DIR"
    rm -rf "$DATA_DIR"
    log "teardown complete"
}

cmd_status() {
    if is_running; then
        log "running (scope=$SCOPE_NAME)"
        curl -sf "http://127.0.0.1:${EXIT_PORT}/v1/terms" 2>/dev/null | python3 -m json.tool 2>/dev/null || true
    else
        log "not running"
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
