# LAB-1: Same-Network TollGate + fips-exit Integration Venue

## What this is

LAB-1 establishes the integration venue for E2E-1: a QEMU Android guest on a
KVM host (t440) that shares a network with a real TollGate and can reach a
local fips-exit. The venue is:

- **Isolated**: the fips-exit runs in a systemd user scope with its own data
  directory; it does not modify any router or system config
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
  └── 192.168.97.199 x280 (Hermes fleet, can probe the gate)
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
- **fips-exit**: **absent** on this network
  - `curl 192.168.97.1:5170/v1/terms` → connection refused
  - No fips-exitd/payd process found locally
  - No fips-exit binary on PATH

## Standing up the local fips-exit

### Prerequisites

- **passwordless sudo** — `fips-exitd` needs root for TUN device creation and
  nftables rules
- **/dev/net/tun** — the daemon creates a TUN device (`fipsexit0`)
- **nftables** (`nft`) — firewall rules for client forwarding
- **iproute2** (`ip`) — route management
- **fips-exit release binaries** — `fips-exit`, `fips-exitd`, `fips-exit-payd`

### Architecture

A fips-exit is three programs working together:

| Program | Role | Privilege |
|---------|------|-----------|
| `fips-exitd` | Daemon: moves packets between the mesh and a TUN device | root (TUN, nftables) |
| `fips-exit` | Admin script: client list, routes, NAT, firewall | root (for `up`/`down`) |
| `fips-exit-payd` | HTTP payment service: serves `/v1/terms` on :5170 | root (reads daemon socket) |

The setup script starts `fips-exitd` and `fips-exit-payd` as root via
`sudo systemd-run --scope`, writes a config file, then calls `fips-exit up`
to apply routes and firewall rules.

### Start

```bash
# From the PRTA repo root:
scripts/qemu-android/setup-local-exit.sh start

# Verify it's answering:
curl http://127.0.0.1:5170/v1/terms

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
| `FIPS_EXIT_HOST` | `0.0.0.0` | Bind address (must be reachable from QEMU guest) |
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
```

The `FIPS_EXIT_DIR` env var tells both `fips-exit` and `fips-exit-payd` where
to find this config.

## Teardown (rollback)

```bash
scripts/qemu-android/setup-local-exit.sh stop
```

This, in order:
1. Runs `fips-exit down` — removes the nftables table (`inet fips_exit`),
   IP rules, routes, and firewall rules
2. Stops the `fips-exit-lab-payd` scope — kills `fips-exit-payd`, releasing :5170
3. Stops the `fips-exit-lab-daemon` scope — kills `fips-exitd`, removing the
   `fipsexit0` TUN device
4. Removes `$FIPS_EXIT_DATA_DIR/` — config, nsec, clients, sockets, state

After teardown:
- `curl http://127.0.0.1:5170/v1/terms` → connection refused
- `sudo nft list table inet fips_exit` → table absent
- `ip link show fipsexit0` → device not found
- No persistent systemd units remain (scopes are transient)

## Running the venue detection tests

```bash
# API-level venue tests (requires network access to 192.168.97.0/24)
pytest tests/api/test_lab_venue.py -v

# Unit tests (offline, no network needed)
pytest tests/unit/test_lab_venue.py -v
```

## What LAB-1 proves vs. what it does not prove

| Proves | Does NOT prove |
|--------|----------------|
| Same-network v1 TollGate is live and reachable | Physical radio behaviour |
| No fips-exit exists on the network (before setup) | Real-phone hotspot/Doze behaviour |
| Local fips-exit can be stood up reversibly | Packet forwarding on a physical device |
| fips-exitd + fips-exit-payd start and answer on :5170 | Full E2E with payment |
| v1 gate cannot be mislabelled as exit | Mesh routing (no real mesh in lab) |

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
