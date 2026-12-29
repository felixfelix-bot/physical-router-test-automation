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
#   - a running fips mesh (fips0 interface with a fips address)
#   - /etc/fips/fips.pub (this node's Nostr public key)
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
SCOPE_PROXY="fips-exit-lab-proxy"

# The daemon's control socket. The admin front-end (fips-exit) defaults to
# /run/fips-exit/control.sock; we use that path so `fips-exit up` and
# `fips-exit status` work without env overrides. The directory is root-owned.
CONTROL_SOCK="/run/fips-exit/control.sock"
CONTROL_DIR="/run/fips-exit"

# Payd state directories (under the data dir so stop removes them).
PAYD_STATE="$DATA_DIR/payd-state"
PAYD_RUN="$DATA_DIR/payd-run"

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

# Check if a scope/service is active. systemd-run --scope --unit=X creates
# X.scope; systemd-run --unit=X (no --scope) creates X.service.
scope_active() {
    sudo systemctl is-active "${1}.scope" >/dev/null 2>&1 \
        || sudo systemctl is-active "${1}.service" >/dev/null 2>&1
}

# Check if the exit is already running (daemon scope is the marker).
is_running() {
    scope_active "$SCOPE_EXITD"
}

# Wait for the exit to answer on its terms endpoint.
wait_ready() {
    local url="http://127.0.0.1:${EXIT_PORT}/v1/terms"
    local attempts=30
    while [ "$attempts" -gt 0 ]; do
        if curl -sf --max-time 2 "$url" >/dev/null 2>&1; then
            return 0
        fi
        sleep 1
        attempts=$((attempts - 1))
    done
    return 1
}

# Ensure the fips-exit group exists (the daemon opens its control socket to
# this group so payd can talk to it).
ensure_fips_exit_group() {
    if ! getent group fips-exit >/dev/null 2>&1; then
        log "creating fips-exit group"
        sudo groupadd --system fips-exit
    fi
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

    # fips-exit up needs a mesh interface and the node's Nostr public key.
    if ! ip link show fips0 >/dev/null 2>&1; then
        die "no fips0 interface; fips-exit needs a running fips mesh (MESH_IF in config)"
    fi
    if [ ! -f /etc/fips/fips.pub ]; then
        die "/etc/fips/fips.pub not found; fips-exit-payd needs this node's Nostr public key"
    fi

    ensure_fips_exit_group

    mkdir -p "$DATA_DIR"

    # Generate a throwaway Nostr key for this lab instance. The key is stored
    # in the data dir and deleted on teardown — it is not a real identity.
    if [ ! -f "$DATA_DIR/nsec" ]; then
        log "generating throwaway nsec"
        python3 -c "import secrets; print(secrets.token_hex(32))" > "$DATA_DIR/nsec"
        chmod 600 "$DATA_DIR/nsec"
    fi

    # Write the config. The admin front-end (fips-exit) reads this via
    # FIPS_EXIT_DIR; we also pass it to payd via --config. The daemon
    # (fips-exitd) reads ACCESS and CLIENT_COUNTS from environment variables,
    # which we set explicitly via systemd-run --setenv.
    log "writing config to $DATA_DIR/config"

    # Auto-detect WAN interface (the one with the default route).
    local wan_if
    wan_if="$(ip route show default | head -1 | awk '{print $5}')"
    if [ -z "$wan_if" ]; then
        die "no default route found; set WAN=<interface> in FIPS_EXIT_WAN"
    fi
    log "  WAN interface: $wan_if"

    cat > "$DATA_DIR/config" <<EOF
# LAB-1 test-only fips-exit config. Deleted on teardown.
ACCESS=paid
PRICE_MSAT_PER_GB=2000000
PACKAGES="1gb:1GB:1500:30"
MINTS="$TEST_MINT"
PAY_PORT=$EXIT_PORT
TUN=fipsexit0
WAN=$wan_if
DNS_UPSTREAMS=off
EOF

    # Create an empty client list (the QEMU guest will be added by E2E-1).
    touch "$DATA_DIR/clients"

    # Create the control socket directory. The daemon creates the socket
    # itself; the directory must exist and be root-owned with group fips-exit
    # so payd (running as root in the scope) can reach it.
    log "creating control socket directory: $CONTROL_DIR"
    sudo mkdir -p "$CONTROL_DIR"
    sudo chown root:fips-exit "$CONTROL_DIR"
    sudo chmod 0711 "$CONTROL_DIR"

    # Create payd state/runtime dirs
    mkdir -p "$PAYD_STATE" "$PAYD_RUN"

    log "starting fips-exitd (daemon, needs root for TUN/nftables)"
    log "  test mint: $TEST_MINT"
    log "  data dir:  $DATA_DIR"
    log "  port:      $EXIT_PORT"
    log "  scope:     $SCOPE_EXITD"
    log "  control:   $CONTROL_SOCK"

    # Start fips-exitd as root in a transient scope. The daemon creates the
    # TUN device (fipsexit0) and the control socket. It reads ACCESS and
    # CLIENT_COUNTS from environment variables (set via --setenv). The
    # --clients, --tun, and --control flags tell it where to find things.
    # Redirect stdout/stderr to the journal so the background process doesn't
    # hold the script's pipe open (which would hang subprocess.communicate).
    sudo systemd-run --scope --unit="$SCOPE_EXITD" \
        --working-directory="$DATA_DIR" \
        --setenv=ACCESS=paid \
        --setenv=DNS_UPSTREAMS=off \
        --setenv=RUST_LOG=info \
        "$fips_exitd" \
            --clients "$DATA_DIR/clients" \
            --tun fipsexit0 \
            --control "$CONTROL_SOCK" \
        >/dev/null 2>&1 &
    disown

    # Wait for the TUN device to appear (the daemon creates it).
    local attempts=20
    while [ "$attempts" -gt 0 ]; do
        if ip link show fipsexit0 >/dev/null 2>&1; then
            break
        fi
        sleep 0.5
        attempts=$((attempts - 1))
    done
    if ! ip link show fipsexit0 >/dev/null 2>&1; then
        log "ERROR: fipsexit0 TUN device did not appear within 10s"
        log "check: sudo journalctl -u $SCOPE_EXITD"
        # Clean up the partially-started daemon
        sudo systemctl stop "${SCOPE_EXITD}.scope" 2>/dev/null || true
        return 1
    fi
    log "  TUN device fipsexit0 is up"

    # Wait for the control socket to appear (the daemon creates it after TUN).
    attempts=10
    while [ "$attempts" -gt 0 ]; do
        if [ -S "$CONTROL_SOCK" ]; then
            break
        fi
        sleep 0.5
        attempts=$((attempts - 1))
    done
    if [ ! -S "$CONTROL_SOCK" ]; then
        log "WARNING: control socket $CONTROL_SOCK did not appear"
        log "  fips-exit up may fail; check: sudo journalctl -u $SCOPE_EXITD"
    else
        log "  control socket: $CONTROL_SOCK"
    fi

    log "starting fips-exit-payd (HTTP terms on :$EXIT_PORT)"
    # Get this node's fips address from the mesh interface. payd validates
    # that the npub in /etc/fips/fips.pub matches the address it binds to,
    # so it must listen on the fips address, not a wildcard.
    local fips_addr
    fips_addr="$(ip -6 addr show fips0 | grep 'inet6 fd' | awk '{print $2}' | cut -d/ -f1)"
    if [ -z "$fips_addr" ]; then
        die "no fips address on fips0; is the mesh running?"
    fi
    log "  fips address: $fips_addr"

    # Start fips-exit-payd as root in a transient scope. Pass --config,
    # --control, --state, and --admin explicitly so it doesn't try to read
    # /etc/fips-exit/config or write to /var/lib/fips-exit-payd.
    # --listen takes the fips IPv6 address (payd validates the npub against it).
    sudo systemd-run --scope --unit="$SCOPE_PAYD" \
        --working-directory="$DATA_DIR" \
        "$fips_exit_payd" \
            --config "$DATA_DIR/config" \
            --control "$CONTROL_SOCK" \
            --state "$PAYD_STATE" \
            --admin "$PAYD_RUN/admin.sock" \
            --listen "[$fips_addr]:$EXIT_PORT" \
        >/dev/null 2>&1 &
    disown

    # Give payd a moment to bind its port.
    sleep 2

    # payd only listens on the fips mesh address and validates the HTTP Host
    # header against <npub>.fips. The QEMU guest reaches the host over NAT
    # (LAN), not the mesh, and sends Host: <lan-ip>. I need a small HTTP
    # proxy that rewrites the Host header and forwards to the fips address.
    # socat cannot rewrite HTTP headers, so I use a Python proxy script.
    local npub
    npub="$(cat /etc/fips/fips.pub)"
    local proxy_script="$DATA_DIR/lan-proxy.py"
    cat > "$proxy_script" <<PYEOF
#!/usr/bin/env python3
"""Minimal HTTP proxy that rewrites Host and forwards to the fips address."""
import http.server
import urllib.request
import sys

FIPS_ADDR = "$fips_addr"
FIPS_PORT = $EXIT_PORT
NPUB = "$npub"
LISTEN_PORT = $EXIT_PORT

class ProxyHandler(http.server.BaseHTTPRequestHandler):
    def _proxy(self):
        url = f"http://[{FIPS_ADDR}]:{FIPS_PORT}{self.path}"
        headers = {k: v for k, v in self.headers.items()
                   if k.lower() not in ("host", "content-length")}
        headers["Host"] = f"{NPUB}.fips:{FIPS_PORT}"
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))) \
            if self.headers.get("Content-Length") else None
        req = urllib.request.Request(url, data=body, headers=headers,
                                     method=self.command)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() not in ("transfer-encoding",):
                        self.send_header(k, v)
                self.end_headers()
                self.wfile.write(resp.read())
        except urllib.error.HTTPError as exc:
            self.send_response(exc.code)
            for k, v in exc.headers.items():
                if k.lower() not in ("transfer-encoding",):
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(exc.read())
        except Exception as exc:
            self.send_response(502)
            self.end_headers()
            self.wfile.write(str(exc).encode())

    do_GET = _proxy
    do_POST = _proxy
    do_HEAD = _proxy

    def log_message(self, fmt, *args):
        sys.stderr.write("[lan-proxy] %s\n" % (fmt % args))

if __name__ == "__main__":
    server = http.server.HTTPServer(("0.0.0.0", LISTEN_PORT), ProxyHandler)
    print(f"[lan-proxy] listening on 0.0.0.0:{LISTEN_PORT}, "
          f"forwarding to [{FIPS_ADDR}]:{FIPS_PORT}", flush=True)
    server.serve_forever()
PYEOF
    chmod +x "$proxy_script"

    log "starting LAN HTTP proxy: 0.0.0.0:$EXIT_PORT -> [$fips_addr]:$EXIT_PORT (Host rewrite)"
    # Use a transient service (not --scope) so the proxy survives the script's exit.
    sudo systemd-run --unit="$SCOPE_PROXY" \
        --description="LAB-1 LAN HTTP proxy for fips-exit" \
        python3 "$proxy_script"
    # Give the proxy a moment to bind.
    sleep 1

    log "applying fips-exit up (routes, NAT, firewall)"
    # fips-exit up sets up the nftables table, routes, and NAT for clients.
    # It needs root, the daemon's TUN device, and the control socket.
    sudo FIPS_EXIT_DIR="$DATA_DIR" "$fips_exit" up || {
        log "WARNING: fips-exit up failed; the exit may not forward traffic"
        log "check: sudo journalctl -u $SCOPE_EXITD -u $SCOPE_PAYD"
    }

    if wait_ready; then
        log "ready: http://${EXIT_HOST}:${EXIT_PORT}/v1/terms"
        log "to use with QEMU lane: export FIPS_QEMU_EXIT_URL=http://$(hostname -I | awk '{print $1}'):${EXIT_PORT}"
    else
        log "ERROR: exit did not become ready within 30s"
        log "check: sudo journalctl -u $SCOPE_EXITD -u $SCOPE_PAYD"
        return 1
    fi
}

cmd_stop() {
    local release_dir
    if ! release_dir="$(find_release_dir)"; then
        log "WARNING: no fips-exit release found; cannot run fips-exit down"
    fi

    if ! is_running && ! scope_active "$SCOPE_PAYD" && ! scope_active "$SCOPE_PROXY"; then
        log "not running"
        # Still clean up artifacts if they exist
        _cleanup_artifacts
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

    # 2. Stop the LAN proxy (service, not scope).
    if scope_active "$SCOPE_PROXY"; then
        log "stopping LAN proxy=$SCOPE_PROXY"
        sudo systemctl stop "${SCOPE_PROXY}.service" 2>/dev/null || true
        sudo systemctl stop "${SCOPE_PROXY}.scope" 2>/dev/null || true
    fi

    # 3. Stop the payment service scope.
    if scope_active "$SCOPE_PAYD"; then
        log "stopping payd scope=$SCOPE_PAYD"
        sudo systemctl stop "${SCOPE_PAYD}.scope" 2>/dev/null || true
    fi

    # 4. Stop the daemon scope. This kills fips-exitd, which removes the TUN.
    if scope_active "$SCOPE_EXITD"; then
        log "stopping daemon scope=$SCOPE_EXITD"
        sudo systemctl stop "${SCOPE_EXITD}.scope" 2>/dev/null || true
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

    _cleanup_artifacts
    log "teardown complete"
}

_cleanup_artifacts() {
    # Remove the control socket and its directory.
    if [ -S "$CONTROL_SOCK" ]; then
        log "removing control socket: $CONTROL_SOCK"
        sudo rm -f "$CONTROL_SOCK"
    fi
    if [ -d "$CONTROL_DIR" ]; then
        sudo rmdir "$CONTROL_DIR" 2>/dev/null || true
    fi

    # Remove the data dir (config, nsec, clients, payd state).
    if [ -d "$DATA_DIR" ]; then
        log "cleaning up data dir: $DATA_DIR"
        rm -rf "$DATA_DIR"
    fi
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
    if scope_active "$SCOPE_PROXY"; then
        log "proxy:  running (scope=$SCOPE_PROXY, 0.0.0.0:$EXIT_PORT)"
    else
        log "proxy:  not running"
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
