# PROGRESS — t_a4aa351d (Consolidate bench locking into ONE machine-global lease)

## PRTA-1 / t_137de3f5 — QEMU Android FIPS/fips-exit acceptance lane (2026-12-26)

Worktree: `/home/c08r4d0r/worktrees/prta-qemu-android-lane` — branch
`pr/qemu-android-fips-lane`, based on `02bb9a1` (the pinned phone-exit APK lane
that PR #16 / upstream #365 was to carry; it was never merged to `fork/main`, so
the QEMU rail stacks on it and adds only its own files).

### Attempt 3 (run 67) — docs corrected to match the preserved evidence

Two honesty defects the earlier runs left in `docs/qemu-android-fips-lane.md`,
found by reading the artifacts back:

- the restart block quoted `RESTART_BEFORE=5871 … 6024` while the
  restart-recovery section quoted a *different* set again (`4821 … 5203`);
  neither is the run's `restart.txt`, which says `3597 / 3921 / 6365`.
- `EXIT_BYTES=24` was quoted for the request counter, but the run's
  `exit-requests.log` is `ACCEPT 1 17` — 17 bytes. `EXIT_PROBE_WINDOW_MS` is
  wall-clock and is not in the preserved artifacts at all, so it is now a field.
- `emulator.log` was listed as a local artifact under `FIPS_QEMU_RESULTS`. It is
  not: `start-guest.sh` writes it under the **remote** results path and
  `run-lane.sh` never collects it. The measured results tree has no
  `emulator.log`. The table now says so and names collection as a follow-up.
- `REPORT.md`/`PROGRESS.md` had **no PRTA-1 content at all**. Both now do.

### Measured evidence

Real run on **t440** (`/dev/kvm`, AVD `prta-fips-guest`, guest `emulator-5554`,
Android 14, `ro.product.cpu.abi=x86_64`) through the documented entry point
`scripts/qemu-android/run-lane.sh`:

```
======================== 8 passed, 1 skipped in 29.73s =========================
== verdict ==
  passed=8 failed=0 errors=0 skipped=1
```

Artifacts preserved on x280 under `results/qemu-android/qemu-android/`
(gitignored): `claim.json` (`proves.forwarding=true`,
`proves.physical_radio=false`), `exit-requests.log` (`ACCEPT 1 17`),
`gate-presence.json` (v1 gate 200, `may_serve_as_exit=false`), `restart.txt`,
`launch.txt` (`Status: ok / LaunchState: COLD`).

Coverage of the four new `lib/` modules, measured on x280: **94%**
(`android_apk_gate` 94, `android_fips_evidence` 89, `android_qemu_lane` 98,
`tollgate_venue` 94). Unit + phone lane: 49 passed, 15 skipped (the skips are the
opt-in rail and the physical-device lane, inert by design).

### Venue caveats carried forward

- `t440`'s SSH key access was revoked mid-run by an external change; the green
  run's evidence was already collected to x280 before that.
- `t440` has no route to `dl.google.com`/PyPI, so the SDK and a relocatable
  `.prta-lane-venv` are rsynced in; `provision-host.sh` documents both.
- `AllowTcpForwarding no` in the fleet sshd config rules out driving the guest's
  adb server over an ssh tunnel — pytest runs **on** the lane host.
- Emulator-only: no radio, no modem, no hotspot. Never radio evidence.

### Not done

- Cross-family cold review published to the PR.
- Merge to `fork/main` (the card's terminal condition).
- `emulator.log` collection (named follow-up in the docs).

## Phone-exit APK lane (2026-12-04)

Added six real-device acceptance tests and ADBDevice-based UI helper; see
[docs/phone-exit-apk-lane.md](docs/phone-exit-apk-lane.md) for invocation and scope.
One full run: **6 passed, 1 warning in 174.11s (0:02:54)**, UI + run-as evidence,
updater reached after 11 scrolls. Final repeat: **3 passed, 1 warning, 3 errors
in 49.91s** (uiautomator returned `Killed` during setup for invalid-buyer,
persistence and updater). Do not call the final acceptance green.
Absent selected-device control: **6 skipped, 1 warning in 0.05s**, all with
`phone-exit: selected device not-attached not attached/authorized; available=['emulator-5554']`.
Raw run logs and screenshots are local under `results/phone-exit-*`.
No router operations or upstream app modifications; no forwarding claim.


Worktree: /home/c03rad0r/worktrees/prta-revive  branch pr/prta-revive-hw-dispatch
Head: 6ceb9fe (PUSHED to fork, ls-remote verified)

## Attempt 1 (run 21, timed out) — recovered
- 94f3315 lease + 435d72e dispatch lane already pushed.
- ~730 lines uncommitted work recovered, reviewed, verified, committed as 28cbbe3.

## Attempt 2 (run 26) — done
- 28cbbe3 finish consolidation: esp32 board leases, mint-health, bench.py,
  poll-queue CHECKOUT bug, legacy sweep + prune-legacy, idle-gate fail-closed
  fix (RED-first test), evidence logs. PUSHED.
- 6ceb9fe regression fix: pytest could take the PRODUCTION lease (3 scenario
  modules bypass conftest's gate) + force_release semantics test pinned.
  PUSHED.
- Verified: 82 lease unit tests, scenario lock tests, make check-workflows 24/24,
  make lock-status end to end, production lease still free after test runs.
- Evidence: evidence/prta-lease/{ACCEPTANCE.md,concurrent-run.log,
  stale-reclaim.log,board-concurrent-run.log}
- REPORT.md written.

## Remaining (for the sibling card t_30255dee, not this one)
1. Trigger the dispatch workflow and capture a run URL (needs runner/token; bench
   not reachable from this host — 192.168.1.1 not pingable).
2. Nothing else outstanding for this card's acceptance criteria.
