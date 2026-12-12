# ROADMAP — two-client Wi-Fi isolation testing

Status: **plan; no isolation claim is verified** (2026-12-11). This record exists because a
research spike could not run its dataplane and, rather than leave that as a dead end, it
records precisely what is missing, what was measured, and the cheapest path to a valid test.

Supersedes nothing. Relates to `docs/guest-isolation-spike.md` (the inventory and evidence
checker) and `docs/engineering-policy.md` (the four-level verification hierarchy).

---

## 1. The finding that shapes this roadmap

An isolation test has exactly one meaningful assertion: **two clients that belong to different
security domains must not be able to reach each other.** To make that assertion mean anything,
the same rig must first prove those clients *can* reach each other when isolation is off. That
positive control is what separates a measurement from a rig that simply never connected.

Two measured facts force the design:

**1.1 Config evidence is necessary but not sufficient.** Measured on the bench NR7101
(Zyxel, OpenWrt 25.12.4, `ramips/mt7621`), with two APs created on its single radio:

| property | measured |
|---|---|
| AP interfaces | `phy0-ap0`, `phy0-ap1`, both `UP`, channel 1 (2412 MHz) |
| bridge membership | **both in `br-lan`** |
| `wireless.*.isolate` | **unset (= 0)** |

So the default two-SSID configuration on that box puts both SSIDs in one broadcast domain.
That is a real, reproducible finding — but it is a *configuration* claim. It does not show
what a frame actually does, and it cannot distinguish "no isolation configured" from
"isolation configured but ineffective". Only dataplane traffic settles that.

**1.2 A single client radio cannot supply both sides of the test.** The bench bastion's
`iwlwifi` adapter advertises `#{ managed } <= 1` — one client interface, maximum. No second
station interface can exist on it, and no USB Wi-Fi adapter is currently attached (every USB
netdev on the host is Ethernet: `r8152` or `cdc_*`).

**1.3 Remote fleet laptops do not help.** They are reachable and have passwordless sudo, but a
scan from two of them showed unrelated SSIDs — they are physically elsewhere, not in radio
range of the bench router. Enrolling them in labgrid does not put them in range.

**1.4 Using one card twice would produce a false PASS.** Even where a driver permits an AP and a
client vif on the same card, or two client vifs, both interfaces share one firmware instance
and one antenna path. Many drivers and firmwares apply peer isolation internally. A test that
"passes" that way may be measuring the *driver's* behaviour, not the router's forwarding
decision. It can therefore never detect a router-side leak, which is the only thing we want to
know. This is the single most important constraint in this document: **the two stations must be
independent hardware, ideally from different driver families.**

## 2. Decision: use a fleet router as client B — the dongle is the fallback

Three unblocks were considered. **The first was tried on hardware and works.**

**Chosen — a second OpenWrt router from the fleet as the second station.** Measured
2026-12-11 on the bench NR7101: a COMFAST CF-WR632AX joined an AP created on the bench
router (`TollGate-ISO-A`) as a station (`mode=sta`, `network=wwan`) and ARP to the bench
router's bridge address resolved `REACHABLE`. That is L2 forwarding across the wireless
link, observed, not assumed. Cost: zero.

The operational detail that made it work is worth recording, because the first attempt
failed: a station interface on OpenWrt must be attached to a network that is **not** the
AP's bridge (`network=wwan`, not `network=lan`), and the `device` must be the radio that
actually carries the band in use (`radio0` was 2.4 GHz here, `radio1` 5 GHz). With
`network=lan` the interface was created by netifd but never associated.

**The real exclusion rule, learned the hard way — one radio cannot both serve and scan.**
dq05 has a single `rtw89` radio already associated to `hermes-lan` on **channel 11**
(2462 MHz). It could *list* `TollGate-ISO-A` on channel 1 (2412 MHz) via a scan, but it
could never associate, because a single-radio station pinned to ch11 cannot operate on
ch1. NetworkManager reported this accurately as `The Wi-Fi network could not be found`
even while the SSID appeared in the scan list. A candidate client device therefore needs
**either two radios or a non-Wi-Fi uplink**, which is exactly why the two-radio COMFAST
qualified and the one-radio laptops did not. Note this is a *different* constraint from
§1.4: §1.4 forbids two clients on one radio because the driver may mask a router leak;
this is a pure feasibility limit on a device that is simultaneously using its radio
for its own uplink.

**Rejected for now — route to the labgrid coordinator (`192.168.13.0/24`).** Would enable
the existing reservation system and any future hardware lane, but it is blocked at the
network layer (no route from this host; traffic dies at the default gateway), it needs
someone with authority over that segment, and it still would not create a second client
radio unless a client device with its own radio was also enrolled and physically present.

**Fallback — one USB Wi-Fi adapter on the bench bastion.** Still the cheapest way to get
*different-driver-family* evidence if a fleet router with two radios and a wired uplink
is not available. It needs no network changes and gives family diversity the moment it
differs from the host's `iwlwifi`. Keep this as the fallback rather than the plan.

Selection criteria, in priority order:

1. **In-kernel driver** in the running kernel (`7.0.0-42-generic` here). All three candidates
   below report their modules as available on this host, verified with `modinfo -n`.
2. **Client (managed) mode**, which is what the test actually needs. Monitor mode and packet
   injection are *not* required and were deliberately not used as selection criteria.
3. **Single-state** adapter (no onboard Windows driver partition presenting a fake CD-ROM).
4. **Driver family different from `iwlwifi`**, so §1.4 does not apply.
5. Cheap and purchasable in Germany.

| candidate | chipset / driver | bands | approx. DE price |
|---|---|---|---|
| **TP-Link Archer T3U Plus** (recommended) | RTL8822BU / `rtw88_8822bu` | 2.4 + 5 GHz | **€13–16** |
| BrosTrend AX9L or similar `mt7921au` | MT7921AU / `mt7921u` | 2.4 + 5 + 6 GHz | €25–35 |
| ALFA AWUS036ACM | MT7612U / `mt76x2u` | 2.4 + 5 GHz | €45–55 |

The Archer T3U Plus is the fallback recommendation: cheapest that satisfies every criterion,
in-kernel `rtw88`, a different family from the host's Intel adapter, and available from German
retailers. The MediaTek option is next if the Realtek part is out of stock; it adds 6 GHz, which
is useful only if a future router under test has a 6 GHz radio.

Purchase is an operator action. Nothing in this repository may order hardware.

## 3. What the rig will look like once the second station exists

```
   bench bastion (x280, cabled to the router's LAN)
     └── wlp59s0   iwlwifi   → station on SSID-A     (driver family 1)
   fleet router (COMFAST CF-WR632AX, two radios, wired uplink)
     └── phy0-sta0 rtw88     → station on SSID-A     (driver family 2)
                  │
                  │  radio, 2.4 GHz channel 1
                  ▼
        bench router (NR7101, one radio)
          ├── phy0-ap0  SSID-A  ┐
          └── phy0-ap1  SSID-B  ┘ both in br-lan unless a test changes that
```

Both stations get addresses on the router's LAN, so the test is a plain L2/L3 reachability
question between two hosts — no macvlan, no namespaces, no simulated radios.

The two clients are deliberately **different driver families** (`iwlwifi` and `rtw88`) and,
just as importantly, **different boxes**. Separate boxes make the result stronger than two
interfaces on one host: there is no shared network stack that could deliver a packet locally
and make a router-side leak look like a success.

Client B needs **two radios or a non-Wi-Fi uplink**. It uses one radio to associate to the
test AP and keeps its management path over the wired uplink, so the rig stays controllable
while under test. A one-radio laptop that is already associated elsewhere cannot serve as
client B (see §7).

**Do not use macvlan.** A real station cannot present a second MAC through an AP association,
so a wired macvlan rig cannot walk the wireless path at all. That was measured previously and
is recorded in the testing skill; it is restated here because it is the most tempting wrong
shortcut.

## 4. Test matrix

Every cell is `PASS`, `FAIL` or `NOT_VERIFIED`. A cell may only be `PASS`/`FAIL` when the run
produced both a reachability result **and** its matching positive control.

### 4.1 Controls (must run first, every session)

| id | control | expected |
|---|---|---|
| C1 | both stations associate to the same AP and each has an address on its LAN (DHCP lease **or** an explicit static address — the bench AP has no DHCP server on a freshly created interface, so static is normal) | both up |
| C2 | with `isolate=0` on the APs, station A reaches a listener on station B (ARP, ICMP, TCP) | **reachable** |
| C3 | with `isolate=1`, C2 is repeated | **unreachable** |

C2 is the load-bearing control. If C2 fails, the rig is broken and every isolation result in
that session is void. C3 proves the test can detect isolation when it is genuinely configured.
Association alone is not C1: an AP's station dump can retain a **stale entry** for a device
that has since gone away. Always confirm the device's own `iw link` says it is connected.

### 4.2 Isolation cells

| id | dimension | variants |
|---|---|---|
| I1 | same BSS | A and B on the *same* SSID, `isolate` 0 → 1 |
| I2 | cross BSS, same radio | A on SSID-A, B on SSID-B, same `br-lan` |
| I3 | cross BSS, separated bridges | SSID-B moved to its own bridge, no forwarding between them |
| I4 | IPv6 | link-local and SLAAC reachability, plus multicast (mDNS/NDP) leakage |
| I5 | management path | station A → router admin ports; must be denied for guests |
| I6 | seller-private LAN | traffic from the guest AP must not reach the private/admin segment |

Each of I1–I6 carries an IPv4 row and an IPv6 row, and each row records whether the positive
control for that exact topology was observed in the same session.

### 4.3 What is explicitly out of scope

- Attacking the rig. Probes are to listeners the rig controls, not exploitation.
- Any third-party AP or any AP the operator does not own.
- Router firmware behaviour beyond what the deployed build actually does; a config finding is not
  a firmware guarantee.

## 5. Lane shape in this repository

Consistent with `docs/engineering-policy.md` and the existing simulator lane:

1. **`tests/api/test_guest_isolation_two_client.py`** — the real-hardware lane. Skips with a
   named reason (no second adapter, no lease) rather than failing, so it is merge-safe. It must
   assert the C1–C3 controls before recording any isolation cell, and it must refuse to emit a
   `PASS` when the positive control was not observed.
2. **Extend `scripts/hwsim-netns-poc.py`** for the emulated tier: two stations on two APs in
   namespaces. This is **lower-tier evidence only** and must be labelled as such — it cannot
   prove firmware or driver behaviour.
3. **`lib/guest_isolation_evidence.py`** (already added in the spike) stays the single
   evaluator that decides whether a result set is complete. It must reject any matrix missing a
   control, which is what prevents the "everything skipped, therefore safe" failure.
4. **Labgrid**: when a second client device is eventually enrolled, model it as a *client*
   place, not a router place. The registry schema currently describes routers; a client needs
   its radio, driver and supported SSID list. Enrolment is pointless until the device is
   physically in range (§1.3).

## 6. Order of work

The second station already exists — no purchase required to start.

| step | action | blocked on |
|---|---|---|
| 1 | Put a two-radio, wired-uplink fleet router (COMFAST CF-WR632AX) on the bench as client B — **done once, see §2** | nothing |
| 2 | Re-create the bench AP and bring client B up as a station on it; assert association **and** ARP (§7) | step 1 |
| 3 | Bring the bastion's `wlp59s0` up as client A. Note: netplan/`systemd-networkd` owns this radio, not NetworkManager — use exactly one manager | step 2 |
| 4 | Run controls C1–C3 | step 3 |
| 5 | Run I1–I3, IPv4 then IPv6 | step 4 |
| 6 | Run I4–I6 | step 5 |
| 7 | Update the evidence matrix with real results, publish | step 6 |
| 8 | *Fallback only* — if no suitable router exists, order the Archer T3U Plus and treat it as client B | step 1 failing |

Steps 4–7 are approximately an hour of work in total. Nothing before step 7 justifies any
statement that guest isolation works.

## 7. What is true today

- The default two-SSID configuration on the bench router is **not** isolated: both APs in one
  bridge, `isolate` unset. **Configuration-level finding.**
- **A fleet OpenWrt router works as the second station.** Measured 2026-12-11: COMFAST CF-WR632AX
  associated to an AP on the bench NR7101 and its ARP entry for the bench bridge address reached
  `REACHABLE`. That is observed L2 forwarding, and it means the hardware blocker this roadmap
  previously priced at €13–16 **no longer exists**.
- **ICMP and TCP to the bench router itself were refused, while ARP succeeded.** Those refusals
  come from the router's own firewall, not from client isolation, and must never be recorded as
  an isolation result. Client-to-client reachability is the only thing the matrix measures.
- **Client-to-client isolation has still not been measured.** All isolation cells remain
  `NOT_VERIFIED`. The blocker is no longer hardware; it is bringing both clients to association
  and a lease in the same session.
- **A one-radio device cannot be client B if it is already associated on another channel.** dq05
  (`rtw89`, single radio, on ch11 serving its own uplink) listed the ch1 test SSID in a scan but
  could never join it. Candidate clients need two radios or a wired uplink.
