# Guest isolation: bounded research spike

Status: **proposal; physical dataplane NOT VERIFIED** (2026-12-10).
Unblock plan, dongle decision and test matrix: `docs/ROADMAP-two-client-isolation-testing.md`.
Independent of guest-uplink work; no product settings, CI gates, deployment,
wallets or hardware changed. Operational identifiers and raw local logs are
intentionally excluded from this public document.

## Inventory at fork main `8c9dee1b28fdf81a1420abcd472cbb7709e07719`

- `tests/scenarios/test_rfc1918_isolation.py` checks rule text and router-side
  reachability. Its optional NDS check skips when absent. A router-originated
  internet ping does **not** prove a guest can reach an allowed service, and
  RFC1918 filtering does not cover IPv6 or same-link peer forwarding.
- `tests/api/test_virtual_wifi_hwsim_netns.py` and
  `scripts/hwsim-netns-poc.py` cover one simulated station associating with two
  APs, DHCP and HTTP. They do not measure simultaneous guest peers. The runner
  loads/unloads a shared kernel module and deletes fixed namespaces: do not run
  it on a shared host without exclusive ownership.
- `lib/labgrid_venue.py` provides place lifecycle; use it rather than inventing
  another hardware transport. `AGENTS.md` requires the private lab registry and
  explicitly forbids using fleet management Wi-Fi as a client.
- No `ap_isolate` or client-isolation test hits in this revision. Historical
  module [PR #576](https://github.com/OpenTollGate/tollgate-module-basic-go/pull/576)
  is relevant prior work, **not evidence of today's deployed firmware**.

## What ran / what did not

- Read-only coordinator `places`, `who`, and `reservations` queries all failed
  at hostname resolution (`DNS server returned general failure`). Thus no
  reservation, device identity, client inventory or firmware could be verified;
  no DUT was contacted. This does not establish that hardware is absent or busy.
  Registry path environment variables were unset; no registry was found in the
  bounded local repositories search. No guessed IP/serial fallback was used.
- Existing `python3 scripts/hwsim-netns-poc.py check` returned `ok: false`,
  `root: false`, missing `dhclient-or-udhcpc`. No simulated packet run occurred;
  privilege escalation or installing a DHCP client would not establish exclusive
  ownership and would not turn its single-client topology into a peer test.
- New offline evidence evaluator: observed RED **10 failed / 20 passed** against
  behavior-neutral stubs; GREEN **30 passed**, **96% statement+branch coverage**.
  These are synthetic data tests, not network observations.
- Existing labgrid venue and hwsim PHY-selection units: **18 passed**, one
  pre-existing unknown `story` marker warning under isolated unit collection.
- Full unit collection attempted: **blocked** by Python 3.11 parsing the existing
  nested f-string in `lib/cloud_lab/worker/conwrt_deploy.py:57`; no full-suite
  success claimed. No assertions, hooks or CI configuration were weakened.

| Boundary | Directions | IPv4 | IPv6 |
|---|---|---|---|
| Two stations, same BSS | A↔B | NOT RUN | NOT RUN |
| Cross-BSS / cross-band guests | A↔B | NOT RUN | NOT RUN |
| Wi-Fi guest ↔ dedicated wired guest bridge client | A↔B | NOT RUN | NOT RUN |
| Guest → router management | guest→router | NOT RUN | NOT RUN |
| Guest → seller-hotspot private LAN | guest→owned private listener | NOT RUN | NOT RUN |
| Guest → router LAN | guest→owned LAN listener | NOT RUN | NOT RUN |

DHCP/DNS/portal positive controls, identity binding, restore verification and
allow/block/restore packet controls are also **NOT RUN** on hardware.
Hardware model, driver, client OS/radio and firmware/artifact digest are
**unavailable**, not inferred from historical bench notes.

## Minimal runnable extension

`lib/guest_isolation_evidence.py` classifies supplied observations for the 18
cells above. It deliberately performs **no networking**. An empty observation
set yields 18 `NOT_VERIFIED` cells, never all-skipped success. Unknown/duplicate
cells are rejected; real Wi-Fi boundaries cannot be credited from wired,
macvlan, netns or hwsim observations. A failed connection without the positive
controls cannot become PASS. Reachable peers with valid controls are FAIL.

```sh
python3 -m coverage run --branch --source=lib.guest_isolation_evidence \
  -m pytest --confcutdir=tests/unit tests/unit/test_guest_isolation_evidence.py -q
python3 -m coverage report --fail-under=80
python3 -c 'from lib.guest_isolation_evidence import evaluate; print(evaluate([]))'
```

Unit collection excludes the hardware/deploy parent fixtures intentionally; it
is not an alternate router runner. The module is not yet wired into hardware
acceptance or release CI. Its PASS is a **consistency verdict on supplied data**:
opaque `identity`, `lease`, `trace` references must be reviewed independently,
not authenticated by this helper. It cannot establish authenticity or replace
raw measurements. Synthetic unit fixtures must never populate a real run report.

For a future collector, each row carries `boundary`, `family`, `direction`,
`medium`, private artifact references (`identity`, `lease`, `trace`), and strict
booleans `baseline_allowed`, `blocked_reachable`, `restored_allowed`,
`listener_healthy`, `path_verified`, `clients_present`, `dhcp_ok`, `dns_ok`,
`portal_ok`. `blocked_reachable` means a **completed controlled connection**, not
an exit code: an execution error is unknown, not false. Family-specific service
controls must be recorded; unsupported IPv6 remains NOT_VERIFIED.

## Proposed next reserved experiment (not a deployment recipe)

1. Resolve registry and coordinator; reserve the complete dedicated topology:
   router, two real Wi-Fi stations, wired guest client, seller-private and
   router-LAN listeners. Check other leases/mutators first. Never acquire a
   sibling worker's devices or reuse a management radio. Use existing kit
   transport/identity guards. Keep identifiers and raw outputs under ignored
   `results/guest-isolation-spike/`, not public Git.
2. Record router model, OpenWrt/kernel, radio/driver, package and artifact hashes,
   test-framework SHA, client OS/radio, BSSID/band/bridge-port attachment,
   source interface/routes, IPv4/IPv6 addresses, exemption/session state and
   per-BSS runtime hostapd settings. Check association and address in every phase;
   a station falling off after reload invalidates the run.
3. With owned listeners only, establish allow→block→restore connections in each
   direction/family. Confirm listener health independently, bind the intended
   source path, and record a bounded packet/connection trace of only these test
   flows. No scans, spoofing, exploitation or third-party targets. Test IPv6
   link-local as well as configured routed IPv6; don't equate no IPv6 address
   with an enforced isolation policy.
4. A temporary allow control is permitted only on that isolated reserved lab,
   with an off-device config backup, known rollback and separately protected
   management path. Verify restored state in `finally` and retain lease until
   rollback is confirmed. Never open production management for a control.
5. For management denial prove the service is alive from its authorized side;
   for guest functionality test fresh DHCP, DNS answer and expected portal
   content from the guest in every phase (not just HTTP status). No purchase is
   required and no payment/session state may be changed by this spike.
6. Repeat across same-BSS, cross-band/BSS, wired guest, seller-private and router
   LAN boundaries separately. The evaluator's cross-BSS cell is only a minimum:
   preserve separate per-band-pair, destination-service and IPv6-scope traces;
   do not combine successes to hide a failing subcase.

## Control proposal and limits

- Hostapd `ap_isolate` is a same-BSS control. Confirm the setting in the **guest
  BSS runtime stanza** and measure both real stations; a UCI flag is not proof.
  It is not encryption, device authentication or a guarantee against every
  attack. No capture/spoofing demonstration is needed for this spike.
- A dedicated guest bridge/VLAN and explicit input/forward policy are candidates
  for cross-BSS, wired and private-network separation. Merely moving all guests
  onto one bridge does not isolate those guests from each other. Linux bridge
  isolation is bilateral; switch/driver offload and wireless hairpin behavior
  must be measured on each target, not inferred from a sysfs flag.
- L3 firewall policy does not automatically govern same-link bridging. Evaluate
  bridge-family policy or per-port/VLAN separation for that path independently;
  also test IPv6, required DHCP/DNS/ND and portal exceptions. Do not blanket-drop
  IPv6 control traffic then call broken clients isolated.
- Seller-hotspot private LAN is an upstream trust boundary, distinct from the
  router's LAN and its own management input. Avoid relying only on RFC1918:
  seller networks can use IPv6 and other routed prefixes. Match intended zones
  and paths rather than promising protection from one address-range list.
- Any later bridge move must audit NDS gateway binding and existing management
  rules that key on the old bridge. Preserve owner/private connectivity. Expected
  guest-peer discovery/casting/printer breakage should be documented.

Recommendation: retain same-BSS isolation as one layer, qualify bridge/VLAN and
firewall layers with the reserved matrix before shipping cross-boundary claims.
This PR does not claim that AP customers cannot attack each other; it makes the
unverified boundaries explicit without depending on the guest-uplink feature.
