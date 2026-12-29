# LAB-1: Same-Network TollGate + fips-exit Integration Venue

## What this is

LAB-1 establishes the integration venue for E2E-1: a QEMU Android guest on a
KVM host (t440) that shares a network with a real TollGate and can reach a
local fips-exit. The venue is:

- **Isolated**: the fips-exit runs in dedicated systemd scopes with its own
  data directory; it does not modify any router or system config
- **Reversible**: one command tears it down and removes every artifact
- **Test-only**: uses a local test mint; never a production mint

## Network topology

```
QEMU Android guest (t440, /dev/kvm)
  │  NAT → 192.168.97.x
  ▼
Lab network (192.168.97.0/24)
  ├── 192.168.97.1   v1 TollGate (MAC/captive-portal bound) — presence check only
  ├── 192.168.97.152 t440 (KVM host, runs the QEMU guest)
  └── 192.168.97.199 x280 (Hermes fleet, runs the local fips-exit)
```

The v1 TollGate at 192.168.97.1:2121 is a **MAC/captive-portal bound** gate.
It is NOT a fips-exit. A fips-exit is **npub-bound paid forwarding**. These
are different services and must never be conflated.

## What exists today (recon 2026-12-26)

- **v1 TollGate**: live at `http://192.168.97.1:2121/`, answers read-only GET
  - kind 10021 advert, pubkey `067b25a2...`, step_size 60000ms, price 10 sat/step
  - `/whoami` → `mac=b4:69:21:80:21:04`
  - `/session-state` → `state: "none"`
  - Reachable from x280 and t440
  - SSH is root-only pubkey (no password auth) — treat as black-box HTTP
- **fips-exit**: **absent** on this network (until `setup-local-exit.sh start`)

## Standing up the local fips-exit

### Prerequisites

- **passwordless sudo** — `fips-exitd` needs root for TUN device creation and
  nftables rules
- **/dev/net/tun** — the daemon creates a TUN device (`fipsexit0`)
- **nftables** (`nft`) — firewall rules for client forwarding
- **iproute2** (`ip`) — route management
- **fips-exit release binaries** — `fips-exit`, `fips-exitd`, `fips-exit-payd`
- **A running fips mesh** — `fips0` interface with a fips address
- **`/etc/fips/fips.pub`** — this node's Nostr public key (payd validates it)

### Architecture

A fips-exit is three programs plus a LAN proxy for the lab:

| Program | Role | Privilege | Unit |
|---------|------|-----------|------|
| `fips-exitd` | Daemon: moves packets between the mesh and a TUN device | root (TUN, nftables) | `fips-exit-lab-daemon.scope` |
| `fips-exit` | Admin script: client list, routes, NAT, firewall | root (for `up`/`down`) | (runs on demand) |
| `fips-exit-payd` | HTTP payment service: serves `/v1/terms` on :5170 (mesh only) | root (reads daemon socket) | `fips-exit-lab-payd.scope` |
| LAN proxy | Python HTTP proxy: rewrites Host header, forwards to payd | root (binds 0.0.0.0:5170) | `fips-exit-lab-proxy.service` |

**Why the LAN proxy?** `fips-exit-payd` only listens on the fips mesh address
and validates the HTTP Host header against `<npub>.fips`. The QEMU guest
reaches the host over NAT (LAN), not the mesh, and sends `Host: <lan-ip>`.
The proxy listens on `0.0.0.0:5170`, rewrites the Host header to
`<npub>.fips:5170`, and forwards to the mesh address.

### Config propagation

The daemon (`fips-exitd`) reads `ACCESS` and `DNS_UPSTREAMS` from environment
variables (set via `systemd-run --setenv`). The admin front-end (`fips-exit`)
reads config from `$FIPS_EXIT_DIR/config`. The payment service
(`fips-exit-payd`) reads config from `--config` (defaults to
`/etc/fips-exit/config`). All three must agree on the control socket path
(`/run/fips-exit/control.sock`).

### Start

```bash
# From the PRTA repo root:
scripts/qemu-android/setup-local-exit.sh start

# Verify it's answering (HTTP 200 with a real terms body):
curl -sS http://127.0.0.1:5170/v1/terms

# Verify the daemon is running:
sudo FIPS_EXIT_DIR=~/.local/share/fips-exit-lab \
  ~/repos/fips-exit-bin/fips-exit-0.3.0-x86_64-unknown-linux-gnu/fips-exit status

# Use it with the QEMU lane:
export FIPS_QEMU_EXIT_URL=http://$(hostname -I | awk '{print $1}'):5170
```

### Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `FIPS_EXIT_TEST_MINT` | `http://127.0.0.1:3338` | Test mint URL |
| `FIPS_EXIT_PORT` | `5170` | Exit listen port (HTTP terms) |
| `FIPS_EXIT_HOST` | `0.0.0.0` | Bind address for the LAN proxy |
| `FIPS_EXIT_DATA_DIR` | `~/.local/share/fips-exit-lab` | State directory |
| `FIPS_EXIT_RELEASE_DIR` | auto-detected | Override release directory path |

### Binary resolution

The script looks for a release directory containing `fips-exit`, `fips-exitd`,
and `fips-exit-payd` in this order:
1. `FIPS_EXIT_RELEASE_DIR` env var (explicit override)
2. `~/repos/fips-exit-bin/fips-exit-0.3.0-x86_64-unknown-linux-gnu/`
3. `~/repos/fips-exit-src/target/release/` (source build)

### Config file

The script writes a config to `$FIPS_EXIT_DATA_DIR/config`:

```
ACCESS=paid
PRICE_MSAT_PER_GB=2000000
PACKAGES="1gb:1GB:1500:30"
MINTS="<test-mint-url>"
PAY_PORT=5170
TUN=fipsexit0
WAN=<auto-detected>
DNS_UPSTREAMS=off
```

The daemon reads `ACCESS` and `DNS_UPSTREAMS` from env vars (not the file).
The admin front-end reads the file via `FIPS_EXIT_DIR`. Payd reads it via
`--config`.

## Teardown (rollback)

```bash
scripts/qemu-android/setup-local-exit.sh stop
```

This, in order:
1. Runs `fips-exit down` — removes the nftables table (`inet fips_exit`),
   IP rules, routes, and firewall rules
2. Stops `fips-exit-lab-proxy` — the LAN HTTP proxy
3. Stops `fips-exit-lab-payd` scope — kills `fips-exit-payd`
4. Stops `fips-exit-lab-daemon` scope — kills `fips-exitd`, removing the
   `fipsexit0` TUN device
5. Removes `/run/fips-exit/` — the control socket
6. Removes `$FIPS_EXIT_DATA_DIR/` — config, nsec, clients, proxy script, state

After teardown:
- `curl http://127.0.0.1:5170/v1/terms` → connection refused
- `sudo nft list table inet fips_exit` → table absent
- `ip link show fipsexit0` → device not found
- No persistent systemd units remain (scopes and transient services are removed)

## Running the tests

```bash
# Unit tests (offline, no root needed)
pytest tests/unit/test_setup_local_exit_invocation.py -v
pytest tests/unit/test_setup_local_exit_binary.py -v

# Live smoke test (opt-in, needs root + mesh + release binaries)
PRTA_LIVE_EXIT_SMOKE=1 pytest tests/unit/test_setup_local_exit_smoke.py -v -s --timeout=120
```

## What LAB-1 proves vs. what it does not prove

| Proves | Does NOT prove |
|--------|----------------|
| Same-network v1 TollGate is live and reachable | Physical radio behaviour |
| Local fips-exit can be stood up reversibly | Real-phone hotspot/Doze behaviour |
| fips-exitd + fips-exit-payd start and answer on :5170 | Packet forwarding on a physical device |
| curl http://127.0.0.1:5170/v1/terms returns 200 with real terms | Full E2E with payment (needs test mint) |
| stop fully reverts (scopes, nft, TUN, data dir) | Mesh routing (no real mesh in lab) |
| v1 gate cannot be mislabelled as exit | QEMU Android guest (E2E-1's job) |

## E2E-1 dependency

E2E-1 (child card) will:
1. Start the QEMU guest on t440
2. Point it at the local fips-exit (this LAB-1 venue)
3. Run the full payment + forwarding + reconciliation flow

E2E-1 requires t440 to be reachable on the mesh. As of 2026-12-28, t440 is
**not reachable** (shut down cleanly at 01:07:50, no route back). The LAB-1
venue code is delivered and testable; the live E2E run is gated on t440
availability.

## Files

| File | Purpose |
|------|---------|
| `tests/api/test_lab_venue.py` | Venue detection tests (network-dependent) |
| `tests/unit/test_lab_venue.py` | Offline unit tests for probe helpers |
| `tests/unit/test_setup_local_exit_invocation.py` | Guards: every fips-exit subcommand the script invokes must exist |
| `tests/unit/test_setup_local_exit_binary.py` | Guards: release directory resolution |
| `tests/unit/test_setup_local_exit_smoke.py` | Live start/stop smoke test (opt-in PRTA_LIVE_EXIT_SMOKE=1) |
| `scripts/qemu-android/setup-local-exit.sh` | Local fips-exit setup/teardown |
| `lib/tollgate_venue.py` | Venue role system (gate vs exit) |
| `docs/lab1-venue.md` | This document |
