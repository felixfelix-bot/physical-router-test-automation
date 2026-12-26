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
