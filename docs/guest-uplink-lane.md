# Guest-supplied uplink acceptance lane

`tests/mptcp/test_guest_uplink.py` is a hardware-gated acceptance contract,
**not completed hardware validation**. A third party supplies their own AP and
credentials and earns usage-based compensation. This is distinct from captive
portal guests and TollGate upstream-peer bonding.

## Current execution blocker

PRTA has no `guest_uplink_bench` fixture implementing real guest offer ingestion,
selector measurement telemetry, per-link accounting-window closure, atomic
settlement, AP power control and an isolated payout recorder. No reserved
AP/incumbent/VPS topology was supplied for this change. Consequently all nine
cases skip; no throughput, billing, failover or isolation result is claimed.
The fixture vocabulary in the test is a **proposed test adapter contract**, not
an existing router CLI/API. Implement it against the deployed runtime via the
existing Bench/venue infrastructure, not a second selector or ledger in PRTA.

Run through the normal pytest rail:

```sh
pytest tests/mptcp/test_guest_uplink.py --no-deploy -v -rs
# Only after venue reservation and the real adapter are installed:
TOLLGATE_GUEST_UPLINK_LAB=1 pytest tests/mptcp/test_guest_uplink.py --no-deploy -v -rs
```

Missing opt-in, adapter, runtime capability or protocol instrumentation means
SKIP, never PASS. Malformed results after capability detection fail. No adapter
is loaded by this module from an arbitrary path or environment command.

## Adapter obligations (before enabling)

- Own exclusive reservations for the router, third-party AP, incumbent and VPS;
  use the shared hardware/venue mutex. `reservation_held` must reflect live leases.
- `payout_network_isolated` requires external payout access disabled at the
  network boundary, not a claimed dry-run flag. Exercise the real settlement
  transaction with a recording sink. Never mint, melt or send real money.
- `capabilities` uses exact booleans. Missing/unknown guest capability must
  never enable customer steering. Scenario capabilities are separate from
  product capability; do not infer guest selling from generic bonding or tips.
- `scenario(name)` is a context manager restoring all state on every exit.
  Keep supplied WiFi credentials out of assertions, command lines and logs.
  Report only opaque link/session/window IDs. Never publish physical evidence.
- Measurements are receiver byte counts and elapsed monotonic nanoseconds on
  separately verified paths, with unique measurement IDs. No supplied bandwidth
  estimate counts as measured evidence. Keep measurement probes outside customer
  windows and explicitly mark them as noncustomer exceptions in capture/accounting.
- The dominated-link case provisions equal constraints, no redundancy requirement,
  and a guest price no cheaper than the incumbent. It must actually measure a
  slower guest. A slower but cheaper or required redundant link is NOT an automatic
  rejection. Failure to establish the scenario is a failed setup, not evidence
  that the policy works. No hardcoded throughput samples belong in the adapter.
- `select()` must invoke the actual selector, exposing measurement IDs and selected
  and bonded link sets. Invalidating samples must not accidentally trigger fresh
  samples before the unmeasured-selection assertion. Claim-only mutation must
  hold policy and measured samples fixed.
- Stream counters are session-specific; failover must preserve payload and session.
  `failover_budget_ns` is an explicit bench acceptance bound, not a measured result.
- Accounting uses a closed, immutable window and the same byte unit at both
  observation and ledger boundaries; the independent counter is NOT copied from
  the billing ledger. Drain in-flight packets before the disconnect boundary.
  Zero use is a nonempty interval with incumbent traffic, not absent telemetry.
- `settle_concurrently()` must launch two independently killable workers behind
  a barrier, enforce transport deadlines, kill/join them on timeout before
  scenario cleanup, and attest overlapping transaction attempts. Do not use
  Python threads with an unbounded executor shutdown. `settle()` is bounded
  and calls the real atomic settlement path;
  the recorder exposes durable side effects (not just HTTP response IDs).
  `payouts(window)` filters by guest and immutable window; retries do not reset
  state. Concurrency plus replay tests observed idempotency, not a formal proof
  against every crash or distributed race. Crash/restart remains future work.
- Inspect the actual encrypted tunnel and its peer identity. MPTCP alone provides
  no encryption. If used, check the exact peer listener using `ss -Mltn` and
  session-specific subflows, never lifetime counters or the router's listener.
- IPv4/IPv6/DNS/UDP probes originate from the customer network; independent VPS
  receivers attest the exit. Capture the guest and incumbent physical links.
  After tunnel removal, show attempted traffic, complete captures and zero
  direct customer packets. DNS must include default resolver traffic, not just
  application DNS sent manually to the VPS. A disabled IPv6 stack is not IPv6
  leak proof: skip it. Direct link measurement exceptions must be distinguishable
  from customer traffic. A metered chain with an accept fallthrough is not a gate.

## Scope and evidence

The five policy/accounting cases plus four protocol cases are pending physical
acceptance tests. They do not prove secret deletion, password rotation UX, LAN
isolation design or an arbitrary tunnel implementation. Isolation research stays
in a separate PR; password-rotation encouragement after stop-selling belongs in
the UI proposal. Adding these tests does not fulfill the request for real fleet
experiments: reservation, deployed runtime seams and independent instrumentation
are still required. Capture framework SHA, runtime SHA and artifact SHA256 when
those experiments become executable.
