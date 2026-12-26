PRTA-REVIVE / t_a4aa351d — REPORT

## PRTA-1 / t_137de3f5 — QEMU Android FIPS/fips-exit acceptance lane (2026-12-26)

Branch `pr/qemu-android-fips-lane` (worktree
`/home/c08r4d0r/worktrees/prta-qemu-android-lane`), based on `02bb9a1`. That base
is the pinned phone-exit APK lane PR #16 / upstream #365 was to carry; it was
never merged to `fork/main`, so this rail stacks on it rather than duplicating it.
The diff adds 16 files / 2435 lines and touches none of the base's.

### What it adds

An opt-in, hermetic QEMU/Android-VM acceptance rail for the phone-exit lane, so a
KVM host with no attached phone can still run it, plus the machinery that keeps
an emulator run from being presented as radio evidence.

- `lib/android_qemu_lane.py` — the plan (host, SDK, per-run AVD, interpreter),
  `summarize_run()`/`RunVerdict` reading pytest's own summary line.
- `lib/android_apk_gate.py` — offline ABI gate over the APK's zip directory.
- `lib/android_fips_evidence.py` — `EvidenceClaim`: `assert_may_prove()` raises
  when the observations do not support the claim; `10.0.2.2` is refused as a
  forwarding proof.
- `lib/tollgate_venue.py` — keeps the live same-network v1 gate apart from a
  fips-exit (MAC/captive-portal vs npub-bound paid forwarding).
- `scripts/qemu-android/{provision-host,start-guest,stop-guest,run-lane,restart-guest,exit-request-count}.sh`
- `tests/unit/test_android_{apk_gate,fips_evidence,qemu_lane}.py`,
  `tests/unit/test_tollgate_venue.py`, `tests/phone/test_qemu_android_fips_lane.py`
- `docs/qemu-android-fips-lane.md`

### Measured run

On **t440** (`/dev/kvm`, AVD `prta-fips-guest`, guest `emulator-5554`, Android 14,
`ro.product.cpu.abi=x86_64`), through the documented entry point
`scripts/qemu-android/run-lane.sh`:

```
======================== 8 passed, 1 skipped in 29.73s =========================
== verdict ==
  passed=8 failed=0 errors=0 skipped=1
```

The skip is `test_exit_venue_is_only_the_exit_when_one_is_named`: no
`FIPS_QEMU_EXIT_URL` was set, because standing up a local fips-exit is LAB-1's
scope. It skips rather than passes for exactly that reason.

Preserved artifacts on x280 under `results/qemu-android/qemu-android/`:
`claim.json` (`observed [request_sent, exit_received, byte_count]`,
`proves.forwarding=true`, `proves.physical_radio=false`), `exit-requests.log`
(`ACCEPT 1 17`), `gate-presence.json` (v1 gate 200, `may_serve_as_exit=false`),
`restart.txt` (`RESTART_BEFORE=3597 RESTART_AFTER=3921 RESTART_SAME_PID=false`),
`launch.txt` (`Status: ok / LaunchState: COLD`).

### Tests and coverage (measured on x280)

`tests/unit/test_{android_apk_gate,android_fips_evidence,android_qemu_lane,tollgate_venue}.py`
plus `tests/phone/test_qemu_android_fips_lane.py` and
`tests/phone/test_phone_exit_apk.py`: **49 passed, 15 skipped** — the skips are the
opt-in rail and the physical-device lane, inert by design.

Coverage of the four new `lib/` modules: **94%** — `android_apk_gate` 94,
`android_fips_evidence` 89, `android_qemu_lane` 98, `tollgate_venue` 94.

### Docs corrected this attempt

Reading the artifacts back found three places where the docs quoted numbers the
run did not produce: the restart block (`5871/6024` — the artifact says
`3597/3921/6365`), the request counter (`EXIT_BYTES=24` — the artifact says 17),
and the artifact table (it listed `emulator.log` as a local file, but
`start-guest.sh` writes that on the **remote** host and `run-lane.sh` never
collects it). All three are fixed, and `emulator.log` collection is named as a
follow-up rather than claimed.

### What this is not

Not physical-radio evidence: an emulator has no radio, no modem and no hotspot.
The run proves the client end and exit-side receipt, and `claim.json` says
`physical_radio: false` on its face. No router was mutated (the default plan is
read-only; mutation needs `FIPS_QEMU_MUTATE_ROUTER=1`). No credentials are
committed.

### Not done

- Cross-family cold review published to the PR.
- Merge to `fork/main` — the card's terminal condition.
- `emulator.log` collection (named follow-up).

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

Consolidate bench locking into ONE machine-global lease
================================================================

Branch : pr/prta-revive-hw-dispatch
Fork   : felixfelix-bot/physical-router-test-automation
Head   : 6ceb9fe  (pushed, verified with ls-remote == local rev-parse)
Worktree: /home/c03rad0r/worktrees/prta-revive

Commits in this attempt
-----------------------
6ceb9fe  fix(test): keep pytest off the production bench lease; pin
         force_release semantics
28cbbe3  feat(bench): finish the lease consolidation — board/bench wrappers +
         legacy sweep
(two earlier commits from attempt 1, already on the fork: 94f3315 the lease
 itself, 435d72e the dispatch lane)

WHAT WAS DONE
-------------
There is now ONE lock mechanism: the flock + holder line on
~/.hermes/state/bench-mt3000.lock, implemented once in lib/bench_lock.py
(BenchLock) and exposed by scripts/hw-bench-lease and
scripts/mt3000-bench/bench-lock.sh. Everything that used to make its own lock
file delegates to it:

  Makefile:53  `hardware.lock` presence check  -> hw-bench-lease require
  lib/hardware_lock.py  /tmp/tollgate_hardware.lock -> BenchLock
  lib/router_lock.py  `routers.lock`           -> BenchLock
  esp32/  board-a/b/c.lock (per-worktree!)     -> BenchLock, board-scoped file
  mint-health/  `routers.lock`                 -> hw-bench-lease
  scripts/bench/bench.py  ~/upgrade-test/bench.lock -> BenchLock

The two mechanisms the card did not name were found by grepping for lock
creation sites; they were the same bug class in different directories.

The idle-gate primitive (lib/session_verify.check_balance_api) is wired in, not
duplicated: `hw-bench-lease exec --check-idle` runs it through an HTTP-only
router shim, refuses while a paying session is live, and fails closed when
/balance cannot be probed.

Stale handling: the flock is the authority, so a dead holder's lock is dropped
by the kernel and can never wedge the bench. A leftover holder line with no
flock refuses by default (rc 3) and needs an explicit --reclaim-stale. The
retired files (routers.lock/hardware.lock/tollgate_hardware.lock) are surfaced
by `status`/`exec` with their age — including ones in sibling worktrees — and
removable with `prune-legacy`; nothing reads them any more, so they cannot
block, and the sweep exists so an operator can see and clear them.

ACCEPTANCE EVIDENCE  -> evidence/prta-lease/ACCEPTANCE.md
--------------------------------------------------------
AC1 one mechanism: `git grep fcntl.flock` over shipped code returns four sites,
    all in lib/bench_lock.py. Every lock file created anywhere is a
    BenchLock/bench-lock file. 17 files reference the lease; none creates a
    competing one. Honest scope note included for the ONE remaining flock: the
    poller's $SPOOL/.poll.lock, which serialises cron ticks and grants no
    authority over the router.
AC2 second agent blocked: evidence/prta-lease/concurrent-run.log and
    board-concurrent-run.log — rc 2, "BENCH BUSY: ... locked by profile=<p>
    pid=<pid> purpose=<what> since=<when> task=<id> host=<host>", with the
    path and a how-to-proceed hint; guard agrees while held (rc 0) and after
    release (rc 1).
AC3 stale reclaimed: evidence/prta-lease/stale-reclaim.log — 93-day
    routers.lock/hardware.lock ignored (run proceeds), prune-legacy removes
    them dry-run-then-real without touching the lease, and a dead holder line
    refuses then reclaims with --reclaim-stale.

Release on failure (approach step 5) verified live: a child exiting 7
propagated rc 7 and the lease read `free` immediately after; the idle-gate
refusal path also releases (pinned by a unit test asserting status is free).

TESTS (all run with TMPDIR off /tmp)
------------------------------------
  tests/unit/test_bench_lease.py       31 passed  (was 30; +1 new)
  tests/unit/test_router_lock.py       22 passed  (with test_hardware_lock.py)
  tests/unit/test_bench_lock.py        } 82 passed total across the four
  tests/unit/test_hardware_lock.py     } lease suites
  tests/scenarios/test_two_router.py::TestRouterLockCoordination  2 passed
  make check-workflows                 PASS 24/24
  make lock-status                     wired end to end (root, mint-health, esp32)

REGRESSION FOUND AND FIXED (worth flagging to the reviewer)
-----------------------------------------------------------
`pytest tests/scenarios/test_two_router.py` failed, and the cause was not the
assertion that failed:

  * That test class runs with NO router, but called RouterLock() — which after
    the delegation is the PRODUCTION lease. Three scenario modules do this and
    conftest's hardware gate does not cover them, so a plain offline `pytest`
    run could seize the real bench lock and contend with a live window or a CI
    dispatch. That is the exact bug class this card exists to kill, reintroduced
    through the test suite.
    FIXED with a session-scoped autouse fixture in tests/conftest.py that points
    TOLLGATE_BENCH_LOCK at a temp file unless the caller opted into hardware
    work or set the variable itself. Verified both ways: 82 tests leave the
    production lease `free`; an explicit TOLLGATE_BENCH_LOCK control run uses
    that path instead.
  * It also asserted retired semantics ("force_release always wins"). flock
    forbids stealing a live lock by design, so the test now seeds a dead
    window's holder line, asserts BENCH STALE on acquire, then asserts
    force_release clears it and the next acquire succeeds.

Also fixed while verifying: the idle gate could fault OPEN if
check_balance_api ever raised (it would abort with a traceback rather than
refuse). Test written RED first — confirmed failing without the fix — then
green.

CAVEATS / NOT DONE
------------------
  * No CI run URL: triggering the fork workflow needs the token/runner this
    card's sibling t_30255dee owns, and the bench at 192.168.1.1 is not
    pingable from this host right now, so a dispatch would have nothing to test
    against. Nothing here claims a dispatch succeeded.
  * test_poe_power_cycle.py cannot be collected on this host at all:
    `ModuleNotFoundError: tollgate_lab`. Pre-existing (I did not touch that
    file); its RouterLock usage is covered by the conftest fixture regardless.
  * The allowlist entries I added to ~/.git-hooks/secret-allowlist.txt are
    OUTSIDE the repo and not committed. They suppress false positives where the
    markdown-table scan arms file-wide on a pre-existing "password" table row
    and then flags unrelated prose about the lease. A fresh clone on another
    machine will hit the same false positives when those docs change.
