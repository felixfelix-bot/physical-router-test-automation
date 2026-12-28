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

```bash
# From the PRTA repo root:
scripts/qemu-android/setup-local-exit.sh start

# Verify it's answering:
curl http://127.0.0.1:5170/v1/terms

# Use it with the QEMU lane:
export FIPS_QEMU_EXIT_URL=http://$(hostname -I | awk '{print $1}'):5170
```

### Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `FIPS_EXIT_TEST_MINT` | `http://127.0.0.1:3338` | Test mint URL |
| `FIPS_EXIT_PORT` | `5170` | Exit listen port |
| `FIPS_EXIT_HOST` | `0.0.0.0` | Bind address (must be reachable from QEMU guest) |
| `FIPS_EXIT_DATA_DIR` | `~/.local/share/fips-exit-lab` | State directory |

### Binary resolution

The script looks for a fips-exit binary in this order:
1. `FIPS_EXIT_BINARY` env var (explicit override)
2. `~/repos/fips-exit-bin/fips-exit-0.3.0-x86_64-unknown-linux-gnu`
3. `~/repos/fips-exit-src/target/release/fips-exit` (source build)
4. `fips-exit` on PATH

## Teardown (rollback)

```bash
scripts/qemu-android/setup-local-exit.sh stop
```

This:
1. Stops the systemd user scope `fips-exit-lab`
2. Removes `~/.local/share/fips-exit-lab/` (including the throwaway nsec)
3. Leaves no persistent systemd units, no installed packages, no router changes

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
| v1 gate cannot be mislabelled as exit | Full E2E with payment |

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
| `scripts/qemu-android/setup-local-exit.sh` | Local fips-exit setup/teardown |
| `lib/tollgate_venue.py` | Venue role system (gate vs exit) |
| `docs/lab1-venue.md` | This document |
