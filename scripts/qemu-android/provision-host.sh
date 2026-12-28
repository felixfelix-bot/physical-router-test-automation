#!/usr/bin/env bash
# Provision the QEMU/Android host for the phone-exit lane.
#
# Idempotent, and it never touches a router. It verifies KVM first (an
# unaccelerated x86_64 Android boot is not a result worth having), then checks
# that each SDK component the lane needs is present, and creates the AVD.
#
# The SDK is normally rsynced in from a host that already has one, because the
# lab host has no route to dl.google.com. sdkmanager is only attempted when a
# component is missing AND the host can reach the repository.
#
# Usage:
#   scripts/qemu-android/provision-host.sh [ssh-host]
#
# Environment: FIPS_QEMU_SDK, FIPS_QEMU_AVD, FIPS_QEMU_SYSTEM_IMAGE,
#              FIPS_QEMU_ABI, FIPS_QEMU_DEVICE
set -euo pipefail

HOST="${1:-${FIPS_QEMU_HOST:-t440}}"
SDK="${FIPS_QEMU_SDK:-android-sdk}"
AVD="${FIPS_QEMU_AVD:-prta-fips-guest}"
IMAGE="${FIPS_QEMU_SYSTEM_IMAGE:-system-images;android-34;google_apis;x86_64}"
ABI="${FIPS_QEMU_ABI:-x86_64}"
DEVICE="${FIPS_QEMU_DEVICE:-pixel_5}"
REMOTE_VENV="${FIPS_QEMU_VENV:-$HOME/.prta-lane-venv}"
# The exact packages the lane's own test module and its conftest import. Kept
# here so provisioning and the run cannot disagree about what "ready" means.
LANE_PIP_PACKAGES="pytest pytest-timeout PyYAML requests cbor2 coincurve httpx pyserial Pillow websocket-client pytest-html pytest-json-report pytest-rerunfailures"

remote() { ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOST" -- "$@"; }

echo "== KVM capability on ${HOST} =="
if ! remote 'test -w /dev/kvm'; then
    cat >&2 <<EOF
FAIL: ${HOST} has no writable /dev/kvm.
      The Android x86_64 emulator would run unaccelerated and the boot would
      take tens of minutes or never finish. Refusing to provision this host.
      A KVM-capable host is required; this is not a soft warning.
EOF
    exit 3
fi
printf '  flags: '
remote 'grep -oE "vmx|svm" /proc/cpuinfo | sort -u | tr "\n" " "'; echo

echo "== remote interpreter (${REMOTE_VENV}) =="
# The lane host is a KVM box, not a Python dev box: it usually has no pytest and
# no route to PyPI. Without this the run boots a guest, then dies with
# "No module named pytest" — the failure the first real run hit.
if remote "test -x '${REMOTE_VENV}/bin/python'"; then
    echo "  present: $(remote "'${REMOTE_VENV}/bin/python' -V 2>&1")"
else
    # Build the venv on a host that can reach PyPI, then rsync it in. A venv is
    # not relocatable in general, but one made with the same absolute python and
    # the same major.minor on an identical distro works; verify rather than
    # assume, and say so if it does not.
    remote "python3 -m venv '${REMOTE_VENV}'" || {
        cat >&2 <<EOF
FAIL: could not create ${REMOTE_VENV} on ${HOST}.
      Build one on a host with PyPI access and rsync it in:
        python3 -m venv .prta-lane-venv
        .prta-lane-venv/bin/pip install -r requirements.txt
        rsync -a .prta-lane-venv/ ${HOST}:.prta-lane-venv/
EOF
        exit 5
    }
    if remote "timeout 120 '${REMOTE_VENV}/bin/pip' install --quiet --disable-pip-version-check ${LANE_PIP_PACKAGES}" 2>/dev/null; then
        echo "  created and populated from PyPI"
    else
        echo "  WARN: ${HOST} cannot reach PyPI; rsync a populated venv in:" >&2
        echo "        rsync -a .prta-lane-venv/ ${HOST}:.prta-lane-venv/" >&2
    fi
fi
if ! remote "'${REMOTE_VENV}/bin/python' -c 'import pytest' 2>/dev/null"; then
    cat >&2 <<EOF
FAIL: ${REMOTE_VENV} on ${HOST} has no pytest.
      rsync a populated venv from a host that has one (see above), then re-run.
EOF
    exit 6
fi
echo "  pytest: $(remote "'${REMOTE_VENV}/bin/python' -m pytest --version 2>&1 | head -1")"

echo "== SDK components (${SDK}) =="
missing=()
remote "test -d '${SDK}/platform-tools'" || missing+=("platform-tools")
remote "test -x '${SDK}/emulator/emulator'" || missing+=("emulator")
remote "test -d '${SDK}/platforms/android-34'" || missing+=("platforms;android-34")
remote "test -d '${SDK}/system-images/android-34/google_apis/${ABI}'" || missing+=("${IMAGE}")

if [ ${#missing[@]} -gt 0 ]; then
    echo "  missing: ${missing[*]}"
    if ! remote "timeout 8 curl -sI https://dl.google.com/android/repository/repository2-1.xml >/dev/null 2>&1"; then
        cat >&2 <<EOF
FAIL: ${HOST} cannot reach dl.google.com, so the missing components cannot be
      installed there. rsync the SDK tree from a host that has one:

        rsync -a android-sdk/{emulator,system-images,platforms,build-tools,cmdline-tools,licenses} \\
              ${HOST}:${SDK}/

      then re-run this script.
EOF
        exit 4
    fi
    remote "'${SDK}/cmdline-tools/latest/bin/sdkmanager' --sdk_root='${SDK}' \
        --install $(printf "'%s' " "${missing[@]}") >/dev/null"
    echo "  installed: ${missing[*]}"
else
    echo "  all present"
fi

echo "== AVD: ${AVD} =="
if remote "test -f \$HOME/.android/avd/${AVD}.ini"; then
    echo "  present"
else
    remote "yes | '${SDK}/cmdline-tools/latest/bin/avdmanager' create avd \
        --name '${AVD}' --package '${IMAGE}' --device '${DEVICE}' --force >/dev/null"
    echo "  created"
fi

echo "== emulator =="
remote "'${SDK}/emulator/emulator' -version 2>/dev/null | head -1"
echo "provision-host: OK (${HOST})"
