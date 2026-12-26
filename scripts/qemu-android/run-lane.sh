#!/usr/bin/env bash
# Run the phone-exit acceptance lane against a QEMU/Android guest on a remote
# KVM host, and leave the evidence in the results directory.
#
# This is the entry point the docs tell you to use. It is opt-in (FIPS_QEMU_LANE),
# hermetic (the AVD lives under the results directory), and non-destructive (the
# router is not touched unless you ask for it twice).
#
# Usage:
#   FIPS_QEMU_LANE=1 FIPS_QEMU_HOST=t440 scripts/qemu-android/run-lane.sh
#
# Environment:
#   FIPS_QEMU_LANE=1            required; the rail is inert without it
#   FIPS_QEMU_HOST              the KVM host (ssh alias or hostname)
#   FIPS_QEMU_SDK               SDK root on that host (default ~/android-sdk)
#   FIPS_QEMU_RESULTS           results dir (default results/qemu-android)
#   FIPS_QEMU_APK               APK path on the *local* host; rsynced to the guest
#   FIPS_QEMU_APK_SHA256        expected digest; a mismatch refuses to install
#   FIPS_QEMU_DESTINATION       where the client request is aimed (must not be
#                               10.0.2.2 — the rail rejects the NAT alias)
#   FIPS_QEMU_MUTATE_ROUTER=1   opt in to a mutating scenario
#   FIPS_QEMU_DEPLOY=1          opt in to deploying to the router
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$REPO_ROOT"

if [ "${FIPS_QEMU_LANE:-}" != "1" ]; then
    echo "run-lane: the QEMU/Android rail is opt-in; set FIPS_QEMU_LANE=1" >&2
    exit 2
fi

HOST="${FIPS_QEMU_HOST:?FIPS_QEMU_HOST must name a KVM-capable host}"
SDK="${FIPS_QEMU_SDK:-$HOME/android-sdk}"
RESULTS="${FIPS_QEMU_RESULTS:-results/qemu-android}"
AVD="${FIPS_QEMU_AVD:-prta-fips-guest}"
SERIAL="${PHONE_EXIT_SERIAL:-emulator-5554}"
DESTINATION="${FIPS_QEMU_DESTINATION:-}"
REMOTE_VENV="${FIPS_QEMU_VENV:-$HOME/.prta-lane-venv}"
REMOTE_PYTHON="${FIPS_QEMU_PYTHON:-${REMOTE_VENV}/bin/python}"

mkdir -p "$RESULTS"

echo "== venue =="
echo "  host:        ${HOST}"
echo "  guest:       ${SERIAL} (QEMU/Android VM)"
echo "  sdk:         ${SDK}"
echo "  results:     ${RESULTS}"
echo "  destination: ${DESTINATION:-<unset>}"
echo "  python:      ${REMOTE_PYTHON} on ${HOST}"
echo "  NOTE: this is an emulator venue. It can prove client behavior and"
echo "        exit-side receipt. It CANNOT prove physical radio behavior."
if [ "$DESTINATION" = "10.0.2.2" ]; then
    echo "run-lane: 10.0.2.2 is the emulator's own NAT alias, not the exit." >&2
    echo "          A reply from it proves the guest reached itself. Refusing." >&2
    exit 2
fi

# The lane runs on the remote host, where adb and the guest are. The tests are
# rsynced with the worktree so the remote run is the exact local tree.
#
# The remote paths are resolved to absolute values up front, not left as
# "$HOME/...": a literal $HOME in a remote path or in a single-quoted env
# assignment reaches Python unexpanded, which produced
# "pinned demo APK missing: $HOME/prta-lane-run/..." and an rsync into a
# directory literally named "$HOME".
REMOTE_HOME="$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" -- 'echo $HOME')"
if [ -z "$REMOTE_HOME" ]; then
    echo "run-lane: could not determine \$HOME on ${HOST}" >&2
    exit 4
fi
REMOTE_TREE="${REMOTE_HOME}/prta-lane-run"
# Every artifact — including the emulator's boot log — must land INSIDE the
# run tree, because that is the only remote path the evidence rsync collects
# and the cleanup removes. A relative RESULTS resolved against the ssh login
# dir ($HOME/results/...) and the boot log was silently never collected.
REMOTE_RESULTS="${REMOTE_TREE}/${RESULTS}"

echo "== guest state =="
if ! ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" -- \
        "test -f \$HOME/.android/avd/${AVD}.ini"; then
    echo "  AVD ${AVD} absent on ${HOST}; provisioning first"
    FIPS_QEMU_SDK="$SDK" FIPS_QEMU_AVD="$AVD" \
        scripts/qemu-android/provision-host.sh "$HOST"
fi

echo "== stage the run tree =="
ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" -- "mkdir -p '$REMOTE_TREE'"
rsync -a --exclude '.git' --exclude 'results' --exclude '.venv' \
      --exclude '__pycache__' \
      ./ "$HOST:$REMOTE_TREE/"
# The tree exists before the guest boots: the boot log is written under it.

echo "== start guest =="
scripts/qemu-android/start-guest.sh "$HOST" "$AVD" "$SERIAL" "$REMOTE_RESULTS"

echo "== pytest: phone-exit acceptance =="

# The APK lives on the host running this script; the tests run on the lane
# host. A path only valid locally makes the suite error with
# "pinned demo APK missing" on a host that never had the file.
REMOTE_APK="${FIPS_QEMU_APK:-$HOME/.cache/fips-phone-exit-demo-v0.17.0-demo.1.apk}"
if [ -f "$REMOTE_APK" ]; then
    APK_BASENAME="$(basename "$REMOTE_APK")"
    rsync -a "$REMOTE_APK" "$HOST:$REMOTE_TREE/$APK_BASENAME"
    REMOTE_APK_PATH="${REMOTE_TREE}/${APK_BASENAME}"
else
    echo "run-lane: no APK at ${REMOTE_APK}; the lane will report it missing" >&2
    REMOTE_APK_PATH="$REMOTE_APK"
fi

# FIPS_QEMU_LANE must cross into the remote environment. Without it every test
# in the module skips (the rail is inert by design) and the run still exits 0 —
# a green result for a run that exercised nothing.
set +e
RUN_LOG="$(mktemp)"
ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" -- "cd '$REMOTE_TREE' && \
    PATH='${SDK}/platform-tools:'\$PATH \
    ANDROID_SDK_ROOT='${SDK}' ANDROID_AVD_HOME='\$HOME/.android/avd' \
    FIPS_QEMU_LANE=1 \
    PHONE_EXIT_SERIAL='${SERIAL}' \
    FIPS_QEMU_VENUE=qemu FIPS_QEMU_HOST='${HOST}' \
    FIPS_QEMU_DESTINATION='${DESTINATION}' \
    FIPS_QEMU_CHECK_GATE='${FIPS_QEMU_CHECK_GATE:-}' \
    FIPS_QEMU_EXIT_PORT='${FIPS_QEMU_EXIT_PORT:-19284}' \
    FIPS_QEMU_EXIT_URL='${FIPS_QEMU_EXIT_URL:-}' \
    TOLLGATE_GATE_URL='${TOLLGATE_GATE_URL:-}' \
    ${FIPS_QEMU_APK:+PHONE_EXIT_APK='${REMOTE_APK_PATH}'} \
    ${FIPS_QEMU_APK_SHA256:+PHONE_EXIT_APK_SHA256='${FIPS_QEMU_APK_SHA256}'} \
    '${REMOTE_PYTHON}' -m pytest tests/phone/test_qemu_android_fips_lane.py -v \
      -p no:cacheprovider --results='${RESULTS}'" 2>&1 | tee "$RUN_LOG"
RC=${PIPESTATUS[0]}
set -e

echo "== verdict =="
python3 - "$RUN_LOG" <<'PY' || RC=1
import sys
sys.path.insert(0, ".")
from lib.android_qemu_lane import summarize_run

text = open(sys.argv[1], encoding="utf-8", errors="replace").read()
verdict = summarize_run(text)
print(f"  passed={verdict.passed} failed={verdict.failed} "
      f"errors={verdict.errors} skipped={verdict.skipped}")
if not verdict.summary_found:
    print("run-lane: no pytest summary line; treating as failure", file=sys.stderr)
    raise SystemExit(1)
if not verdict.ran:
    print(
        "run-lane: every test skipped, so this run exercised nothing. Refusing "
        "to report success — check FIPS_QEMU_LANE reached the host and the "
        "guest was attached.",
        file=sys.stderr,
    )
    raise SystemExit(1)
if not verdict.is_pass():
    print("run-lane: the lane reported failures", file=sys.stderr)
    raise SystemExit(1)
PY
rm -f "$RUN_LOG"

echo "== collect evidence =="
# Collection is fatal, not best-effort: the remote tree is deleted on the next
# line, so a silently failed rsync leaves a green run with no artifacts and no
# way to recover them.
if ! rsync -a "$HOST:$REMOTE_TREE/${RESULTS}/" "$RESULTS/"; then
    echo "run-lane: evidence collection failed; leaving ${REMOTE_TREE} on ${HOST}" >&2
    echo "run-lane: fetch it by hand before the next run overwrites it" >&2
    exit 6
fi
# Delete the run tree ONLY — never its parent. `$(dirname "$REMOTE_TREE")` is
# $REMOTE_HOME, which took ~/android-sdk, ~/.android, ~/.prta-lane-venv and
# ~/.ssh/authorized_keys with it on the first real run.
ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" -- "rm -rf -- '$REMOTE_TREE/'" 2>/dev/null || true

echo "== stop guest =="
scripts/qemu-android/stop-guest.sh "$HOST" "$SERIAL" || true

echo "run-lane: pytest exit ${RC}; evidence under ${RESULTS}"
exit "$RC"
