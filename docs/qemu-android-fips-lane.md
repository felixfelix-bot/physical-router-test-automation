# QEMU/Android FIPS acceptance lane

An **opt-in, hermetic** rail that runs the phone-exit acceptance lane against a
QEMU/Android VM on a KVM host, instead of against a physical phone. It builds on
the pinned-APK lane in [`phone-exit-apk-lane.md`](phone-exit-apk-lane.md) rather
than replacing it: same artifact pin, same package, same ADB device driver.

The rail exists because the physical-phone lane needs a phone plugged into the
machine running the suite. On a host that is only a KVM box there is no phone,
and the useful thing that host *can* do is run the guest.

## What this lane proves, and what it does not

This distinction is enforced in code, not in prose. Every run builds an
`EvidenceClaim` (`lib/android_fips_evidence.py`) from what it actually observed,
and `assert_may_prove()` raises when the observations do not support the claim.
`tests/unit/test_android_fips_evidence.py` pins that behaviour.

| Claim | Emulator venue | Physical venue |
|---|---|---|
| the app installs, launches, and shows no `AndroidRuntime` fatal | yes | yes |
| the APK carries a loadable native library for the guest's ABI | yes | yes |
| a client request reached an independently listening endpoint | yes | yes |
| **physical radio / hotspot / Doze behaviour** | **never** | only with a real device |
| forwarding on a physical phone | **never** | needs a physical run |

Two rules fall out of that table and are the reason the module is shaped this
way:

- **`10.0.2.2` is never a forwarding proof.** It is the Android emulator's alias
  for the host side of its *own* user-mode NAT. A reply from it means the guest
  reached itself. The rail refuses the address in `run-lane.sh` and in the
  test, and `FORBIDDEN_FORWARDING_PROOFS` lists it with `127.0.0.1` and friends.
- **A sent request is not a received one.** Forwarding needs `request_sent`,
  `exit_received` *and* `byte_count` — the last two from a listener the test
  owns, so the app's own log is never the only witness. The listener records the
  peer address on every `ACCEPT` line too, so a connection on the lab network
  is attributable to the guest's egress rather than merely timed near it.
- **A radio claim needs a client-side observation.** `proves_physical_radio()`
  requires `request_sent` or `radio_link_up` (not an exit-side `byte_count`
  alone), plus a physical venue and a non-emulator guest.

### Hermetic

The guest boots with `-no-snapshot` **and** `-wipe-data`, so the installed app
and any granted VPN consent from a previous run cannot survive into this one. A
shared AVD with `-no-snapshot` alone still carries the previous run's userdata
image (see `tests/unit/test_qemu_lane_scripts.py`). The AVD is a *persistent*
AVD by name (`$ANDROID_AVD_HOME/<name>`); hermeticity comes from wiping its
userdata on every boot, not from a per-run directory.

### Cleanup deletes only the run tree

`run-lane.sh` stages the worktree at `$HOME/prta-lane-run` on the lane host and
deletes **that directory only** when it is done (after a fatal-on-failure
evidence rsync). It must never delete its parent — `$(dirname "$REMOTE_TREE")`
is `$HOME`, which took `~/.ssh/authorized_keys`, `~/android-sdk` and
`~/.prta-lane-venv` with it on the first real run. `tests/unit/test_qemu_lane_scripts.py`
pins that the only path removed is `$REMOTE_TREE` itself.

## The host

The lane needs a host with **writable `/dev/kvm`**. This matters more than it
looks: an x86_64 Android guest without KVM runs on TCG, where the boot takes
tens of minutes or does not finish. `plan_lane()` therefore refuses to run
without an explicit `FIPS_QEMU_HOST`, and `provision-host.sh` exits 3 if the
host has no KVM rather than producing a slow non-result.

A host is suitable when all of these hold:

```sh
ssh <host> 'test -w /dev/kvm && echo kvm-ok'
ssh <host> 'grep -oE "vmx|svm" /proc/cpuinfo | sort -u'   # vmx or svm
ssh <host> 'df -h /'                                       # ~8 GB for the SDK + AVD
```

The SDK is normally **rsynced in** from a host that already has one, because the
lab host is not guaranteed a route to `dl.google.com`:

```sh
rsync -a android-sdk/{emulator,system-images,platforms,build-tools,cmdline-tools,licenses} \
      <host>:android-sdk/
```

Then:

```sh
scripts/qemu-android/provision-host.sh <host>
```

which is idempotent: it verifies KVM, provisions the remote interpreter (below),
reports any missing SDK component (and only calls `sdkmanager` when the host can
reach the repository), and creates the AVD.

### Running on a host with no KVM (TCG)

KVM is the supported configuration and the one the lane is designed around. A
host **without** `/dev/kvm` can still run the lane under TCG (`-accel off`) with
`FIPS_QEMU_ALLOW_NO_KVM=1`, but it is materially less reliable and needs one
extra accommodation.

#### Why TCG breaks the framework

Under TCG the guest is **10-50x slower than native**. Android's framework
Watchdog does not know it is running emulated: it keeps a **fixed 60 s
deadline** and SIGKILLs `system_server` whenever its main thread blocks on work
that would be instant on real hardware. Measured on x280 (2027-01-02):

```
W Watchdog: *** WATCHDOG KILLING SYSTEM PROCESS: Blocked in handler on main
            thread (main) for 110s
W Watchdog: *** GOODBYE!
I Process : Sending signal. PID: <system_server> SIG: 9
D Zygote  : begin preload          <- framework restarts; the loop repeats
```

The guest can therefore look ready for a moment — `dumpsys window` resolves,
`pm list packages` = 223 — and lose its framework services seconds later. In the
lane that surfaces as:

```
adb: failed to install app-debug.apk: cmd: Can't find service: package
restart-guest.sh: cmd: Can't find service: activity
```

which reads like a lane bug but is the framework restarting under it. Three runs
on x280 burned ~1 h each (a full TCG cold boot) to rediscover this.

#### The fix: `ro.hw_timeout_multiplier`

`android.os.Build.HW_TIMEOUT_MULTIPLIER` reads `ro.hw_timeout_multiplier` and
scales those framework deadlines. It is a **read-only `ro.` property**, so it
cannot be set at runtime — both of these were probed on x280 and **neither
lands** (`getprop` stays empty):

```sh
emulator -prop ro.hw_timeout_multiplier=20 ...                 # does not land
emulator -append-userspace-opt ro.hw_timeout_multiplier=20 ... # does not land
```

It must be present in the system image's `/build.prop`. Patch the image once:

```sh
# system.img is a GPT disk image; the ext4 system partition starts at LBA 2048.
OFFSET=$((2048 * 512))
MNT=$(mktemp -d)
sudo mount -o loop,rw,offset=$OFFSET \
    "$ANDROID_SDK_ROOT/system-images/android-34/google_apis/x86_64/system.img" "$MNT"
if grep -q '^ro\.hw_timeout_multiplier=' "$MNT/build.prop"; then
    sudo sed -i 's/^ro\.hw_timeout_multiplier=.*/ro.hw_timeout_multiplier=20/' "$MNT/build.prop"
else
    echo 'ro.hw_timeout_multiplier=20' | sudo tee -a "$MNT/build.prop" >/dev/null
fi
sudo umount "$MNT"
```

A multiplier of **20** is the value used in the field for TCG Android-14 guests;
anything `>= 2` is accepted. The image's `build.prop` is **not** covered by
AVB/dm-verity for the emulator's `google_apis` images, so no vbmeta re-signing is
needed.

#### The lane fails fast instead of misleading you

`start-guest.sh` reads the multiplier as soon as the guest reports ready and
**before** the lane drives it. On a TCG guest whose multiplier is unset (or `1`)
it exits **7** with the diagnosis and the fix, rather than booting for an hour
and then failing with `Can't find service: package`. To run anyway — e.g. to
reproduce the failure, or on an image that sets the multiplier through a channel
the probe cannot see — set:

```sh
FIPS_QEMU_ALLOW_LOW_TIMEOUT_MULTIPLIER=1
```

Accelerated (KVM) guests skip the check entirely: the multiplier is irrelevant
when the guest is native-speed.

#### Swap is not the cause

Do not chase host swap first. Run #7 failed **identically with 8 GB of free
swap**; the failure tracks the framework's fixed deadline, not memory pressure.
Swap headroom helps a TCG boot finish, but it does not stop the Watchdog.

### The remote interpreter

The lane host is a KVM box, not a Python dev box. It typically has **no pytest**
and **no route to PyPI**, so `python3 -m pytest` there dies with
`No module named pytest` *after* the guest has booted. `provision-host.sh`
therefore provisions a venv at `~/.prta-lane-venv` and refuses to call the host
ready until `import pytest` succeeds.

A venv is not relocatable in general. The one used here was built with
`/usr/bin/python3.12` (the same interpreter the host has) and rsynced in:

```sh
/usr/bin/python3.12 -m venv .prta-lane-venv
.prta-lane-venv/bin/pip install pytest pytest-timeout PyYAML requests cbor2 \
    coincurve httpx pyserial Pillow websocket-client \
    pytest-html pytest-json-report pytest-rerunfailures
rsync -a .prta-lane-venv/ <host>:~/.prta-lane-venv/
```

### Reaching the guest

Do **not** plan on driving the guest's adb server from another machine over an
ssh tunnel. The fleet's managed sshd config
(`/etc/ssh/sshd_config.d/00-hermes-keys-only.conf`) sets `AllowTcpForwarding no`
on these hosts, so `ssh -L` fails with
`channel 1: open failed: administratively prohibited`. The lane runs pytest **on
the lane host**, which is why the interpreter has to exist there.

## Running the lane

```sh
FIPS_QEMU_LANE=1 \
FIPS_QEMU_HOST=<kvm-host> \
FIPS_QEMU_DESTINATION=<a-real-hostname> \
FIPS_QEMU_APK_SHA256=61b4ea3a0097ac2d740d99f8b451b829e2aa6815d3f3a06c262088f50ddd7aa0 \
scripts/qemu-android/run-lane.sh
```

`run-lane.sh` starts the guest, rsyncs the worktree **and the pinned APK** to the
host, runs `tests/phone/test_qemu_android_fips_lane.py` there with the guest's
adb on `PATH`, copies the evidence back under `FIPS_QEMU_RESULTS`
(default `results/qemu-android`), and stops the guest. It always stops the guest,
including on failure.

The APK is copied because it lives on the machine running the script while the
tests run on the lane host; a locally-valid path alone makes the suite error with
`pinned demo APK missing` on a host that never had the file.

### The run must be able to tell a pass from a silent skip

With the rail off — no `FIPS_QEMU_LANE`, or no configured host — every test in
the module **skips with a reason**. That is correct for the module, but it made
`run-lane.sh` dangerous: a run where `FIPS_QEMU_LANE` never reached the remote
environment reported `9 skipped in 0.30s` and **exited 0**. A green exit code for
a run that exercised nothing is the worst result this rail can produce, because
it looks like evidence.

So `run-lane.sh` reads pytest's own summary line back through
`lib.android_qemu_lane.summarize_run()` and fails the run when:

* there is no summary line at all, or
* nothing executed (every test skipped), or
* anything failed or errored.

```
== verdict ==
  passed=8 failed=0 errors=0 skipped=1
```

Only the summary line is parsed, never the body: a test named
`test_passed_things_skipped` or a docstring echoed into output would otherwise be
counted as a pass. `tests/unit/test_android_qemu_lane.py` pins that.

### Environment

| Variable | Meaning |
|---|---|
| `FIPS_QEMU_LANE=1` | required; the rail is inert without it |
| `FIPS_QEMU_HOST` | the KVM host (ssh alias or hostname) |
| `FIPS_QEMU_SDK` | SDK root on that host (default `~/android-sdk`) |
| `FIPS_QEMU_RESULTS` | results dir (default `results/qemu-android`) |
| `FIPS_QEMU_AVD` | AVD name (default `prta-fips-guest`) |
| `FIPS_QEMU_ABI` | guest ABI (default `x86_64`) |
| `FIPS_QEMU_PYTHON` | interpreter on the host that runs pytest (default `~/.prta-lane-venv/bin/python`) |
| `FIPS_QEMU_VENV` | venv the interpreter lives in, used by `provision-host.sh` (default `~/.prta-lane-venv`) |
| `FIPS_QEMU_DESTINATION` | where the client request is aimed; `10.0.2.2` is refused |
| `FIPS_QEMU_APK` | pinned APK path (default the v0.17.0 demo) |
| `FIPS_QEMU_APK_SHA256` | expected digest; a mismatch refuses installation |
| `FIPS_QEMU_MUTATE_ROUTER=1` | opt in to a scenario that mutates a router |
| `FIPS_QEMU_DEPLOY=1` | opt in to deploying to the router |
| `FIPS_QEMU_CHECK_GATE=1` | run the read-only same-network v1 gate presence check |
| `TOLLGATE_GATE_URL` | the v1 gate to probe (default `http://192.168.97.1:2121/`) |
| `FIPS_QEMU_EXIT_URL` | a local fips-exit, when one exists (LAB-1's scope) |
| `FIPS_QEMU_EXIT_PORT` | exit-side listener port the probe aims at (default `19284`); forwarded to the remote env |
| `FIPS_QEMU_BOOT_TIMEOUT` | seconds to wait for boot (default 900) |
| `FIPS_QEMU_ALLOW_NO_KVM=1` | allow an unaccelerated guest — expect a very slow boot |

## The same-network v1 TollGate is not the exit

Recon on 2026-12-26 found a live **v1 TollGate gate** at `192.168.97.1`
(mDNS `tollgate.lan`) on the fleet network, reachable at
`http://192.168.97.1:2121/` with HTTP 200 from both x280 and t440 — so a QEMU
guest on t440 shares a network with a real TollGate. The same recon found **no
fips-exit anywhere on that network**: nothing serves `:5170`, no `fips-exitd` /
`payd` process is running locally, and no `fips-exit` binary is on `PATH`.

Those are two different services and the rail keeps them apart in code
(`lib/tollgate_venue.py`), because conflating them would produce the most
misleading result this lane could produce — a green "exit works" run that only
ever touched a captive-portal gate:

| | v1 TollGate gate | fips-exit |
|---|---|---|
| admits by | MAC / captive-portal | npub (FIPS identity) |
| gates | HTTP | packet forwarding |
| may serve as the lane's exit | **no** | yes |

`NetworkVenue.assert_role("fips-exit")` raises on a gate with that reasoning in
the message, and `tests/unit/test_tollgate_venue.py` pins it (mutation-checked:
disabling the guard fails the test).

What the gate *is* used for is a read-only presence/regression check:

```sh
FIPS_QEMU_CHECK_GATE=1 TOLLGATE_GATE_URL=http://192.168.97.1:2121/ \
FIPS_QEMU_LANE=1 FIPS_QEMU_HOST=<kvm-host> scripts/qemu-android/run-lane.sh
```

It GETs, records `reachable`/`status` into `gate-presence.json`, and asserts the
gate still cannot be the exit. It never posts, pays, or touches the gate's
config — recon confirmed SSH is root-only, so the fleet treats it as a black box.
Reachability is host-dependent; the check is opt-in so a run elsewhere does not
fail for the wrong reason.

Standing up a local fips-exit is **LAB-1's scope**, not this rail's. When one
exists, point the lane at it with `FIPS_QEMU_EXIT_URL`; the test refuses a value
that points back at the v1 gate.

## The ABI gate

The artifact pin proves *which* APK it is, not that it can run on the guest in
front of it. An x86_64 emulator needs `lib/x86_64/libfips_android.so`; a
physical arm64 phone needs `lib/arm64-v8a/`. Side-loading the wrong one succeeds
and then fails at `dlopen`, which reads like an app defect.

So `lib/android_apk_gate.py` reads the zip directory *before* installing, and
refuses on a mismatch with both sides named:

```
QEMU_ANDROID_ABI target=x86_64 apk_carries=['arm64-v8a', 'armeabi-v7a', 'x86_64']
```

It is deliberately offline: no `aapt`, no device, so it is asserted in the unit
suite and works on a host with the APK but no SDK.

## A real run

One measured run on the fleet's KVM host (t440, `/dev/kvm`, AVD
`prta-fips-guest`, guest `emulator-5554`, Android 14, `ro.product.cpu.abi=x86_64`),
driven through `scripts/qemu-android/run-lane.sh`:

```
======================== 8 passed, 1 skipped in 29.73s =========================
== verdict ==
  passed=8 failed=0 errors=0 skipped=1
```

The one skip is `test_exit_venue_is_only_the_exit_when_one_is_named`: no
`FIPS_QEMU_EXIT_URL` was set because standing up a local fips-exit is LAB-1's
scope. It skips rather than passes for exactly that reason.

Artifacts under `results/qemu-android/qemu-android/` (quoted verbatim from that
run; `results/` is gitignored, so these are the run's own files, not retyped):

```json
// claim.json
{"venue": "qemu", "guest": "emulator-5554", "emulator": true, "host": "t440",
 "observed": ["request_sent", "exit_received", "byte_count"],
 "destination": "192.168.97.152",
 "proves": {"forwarding": true, "physical_radio": false}}
```

```
// exit-requests.log      (one ACCEPT line per connection the exit side saw)
ACCEPT 1 17
// launch.txt
Status: ok / LaunchState: COLD
// restart.txt
RESTART_BEFORE=3597  RESTART_AFTER=3921  RESTART_SAME_PID=false
// gate-presence.json
role=tollgate-v1-gate url=http://192.168.97.1:2121/ reachable=true status=200
may_serve_as_exit=false
```

`proves.forwarding=true` with `proves.physical_radio=false` is the whole point:
the same run is evidence of the client end and of exit-side receipt, and is not
evidence about a radio.

## Request-count evidence

`scripts/qemu-android/exit-request-count.sh start|stop` brackets a window and
reports what the exit side accepted. The lane drives it around the probe (start
before the request, stop after) and writes `request-count.txt` beside the claim:

```
EXIT_PROBE_WINDOW_START=<ms>
EXIT_PROBE_PORT=19284
EXIT_REQUESTS=1
EXIT_BYTES=17
EXIT_PROBE_WINDOW_MS=<window, ms>
```

`EXIT_REQUESTS`/`EXIT_BYTES` are what the script derives from the same
`exit-requests.log` line the test writes (`ACCEPT 1 17 peer=<addr>` → one
request, 17 bytes; the peer is field 4 and is not summed). The window figure is
wall-clock and is **not** part of the preserved artifacts from the measured run,
so it is shown as a field, not a number: quoting one here would be inventing a
measurement.

`start` truncates the log, which is why the lane calls it *before* the probe is
driven (calling it afterwards would erase the accepts it is meant to count).
`grep -c` prints `0` and exits 1 on no match, so the counter uses
`|| true` + a `${requests:-0}` default rather than `|| echo 0` (which produced a
two-line `0\n0`).

It is a counter, not a tracer: it does not read payloads and does not attribute a
request to a buyer — attribution is the exit's job. Its purpose is narrow and
worth stating: it makes "the app said it worked" insufficient on its own.

## Restart-recovery hook

`scripts/qemu-android/restart-guest.sh` force-stops the client, waits for the
process to actually go, relaunches it, and reports what came back. From the same
run's `restart.txt`:

```
RESTART_BEFORE=3597
RESTART_AFTER=3921
RESTART_SAME_PID=false
RESTART_ELAPSED_MS=6365
```

The rail asserts it produced a parseable observation and that the process was
not the same live PID. Whether the recovered state is *correct* is the E2E
card's judgement, not this rail's.

It restarts the **guest**, never a router. Client-side recovery is what this
venue can honestly exercise.

## No destructive router mutation by default

`plan_lane()` reports `mutates_router=False` and `deploy=False` unless
`FIPS_QEMU_MUTATE_ROUTER=1` (and `FIPS_QEMU_DEPLOY=1` for a deploy). The
default run touches no router at all — the QEMU venue proves the client end.

## Artifacts

Under `FIPS_QEMU_RESULTS` (measured run; `results/` is gitignored, so the tree is
not in the diff — the file list is what the run actually left on disk):

| File | Contents |
|---|---|
| `launch.txt`, `launch-logcat.txt` | install/launch result and the runtime fatal scan |
| `exit-requests.log` | one `ACCEPT <n> <bytes> peer=<addr>` line per connection the exit side saw |
| `claim.json` | the `EvidenceClaim` the run produced, including what it does not prove |
| `gate-presence.json` | the same-network v1 gate probe (only with `FIPS_QEMU_CHECK_GATE=1`) |
| `request-count.txt` | the bracketed window from `exit-request-count.sh` (added after the measured run) |
| `restart.txt` | the restart hook's raw output |
| `emulator.log` | the emulator's own stdout, now written under the collected run tree |

`emulator.log` is written by `start-guest.sh` into the **remote run tree**
(`$REMOTE_TREE/<results>/emulator.log`), because `run-lane.sh` now passes an
absolute remote results path. Before that fix the relative `RESULTS` resolved
against the ssh login directory (`$HOME/results/...`) and the evidence rsync —
which pulls from `$REMOTE_TREE` — never collected it. The measured run above
predates the fix, so its results tree still has no `emulator.log`.

Greppable stdout markers: `QEMU_ANDROID_ARTIFACT`, `QEMU_ANDROID_ABI`,
`QEMU_ANDROID_VENUE`, `QEMU_ANDROID_EXIT_SIDE`, `QEMU_ANDROID_RESTART`,
`QEMU_ANDROID_REQUEST_COUNT`.

## Carried forward: the uiautomator reliability blocker

The pinned-APK lane this builds on measured a real reliability limit on the
emulator: `uiautomator` intermittently returns `Killed`, which fails the
settings-driven tests' setup (`3 passed, 3 errors` on its final repeat; see
`phone-exit-apk-lane.md`). That is **not** fixed here and is not papered over.

The consequence for this rail is a scoping decision: it asserts the parts that
do not depend on `uiautomator` — artifact identity, the ABI gate, install and
launch, exit-side receipt, restart — and it does not re-run the UI-driving
settings assertions that the pinned lane already showed to be unreliable on this
guest. Re-discovering that blocker here would add a flaky test, not coverage.
