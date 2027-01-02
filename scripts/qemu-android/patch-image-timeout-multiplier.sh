#!/usr/bin/env bash
# Put ro.hw_timeout_multiplier into the guest RAMDISK's build.prop.
#
# Why the ramdisk and not /system/build.prop: this android-34 google_apis
# system.img is a GPT disk whose partition 2 is a liblp `super` (dynamic
# partitions) — there is no ext4 at LBA 2048 to mount. The LZ4-legacy cpio
# ramdisk carries /system/etc/ramdisk/build.prop, which Android-14 init reads
# early ("Copied ramdisk prop to ..."); ro.* properties are first-write-wins, so
# the value lands before /system/build.prop is consulted.
#
# Why the property at all: under TCG (-accel off) the framework is 10-50x
# slower, Android's Watchdog keeps its native 60s deadline and SIGKILLs
# system_server mid-lane (runs #5-#7: "WATCHDOG KILLING SYSTEM PROCESS ...
# Blocked in handler on main thread for 110s" every ~6 min). The property is
# read-only at runtime; -prop / -append-userspace-opt do not land, so it has to
# be in the image.
#
# The cpio is patched in-stream by patch_ramdisk_prop.py (an unprivileged
# `cpio -idm` cannot mknod the ramdisk's /dev nodes). Idempotent, and verifies
# the result by decompressing and reading the property back.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
IMG="${1:-$HOME/android-sdk/system-images/android-34/google_apis/x86_64/ramdisk.img}"
MULT="${2:-20}"
WORK="$(mktemp -d)"
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

[ -f "$IMG" ] || { echo "no such image: $IMG" >&2; exit 1; }
command -v lz4 >/dev/null || { echo "lz4 not installed" >&2; exit 1; }

cpio_bin="$(lz4 -dc "$IMG" > "$WORK/ramdisk.cpio" && echo ok)"
[ "$cpio_bin" = ok ] || { echo "could not decompress $IMG" >&2; exit 1; }

python3 "$HERE/patch_ramdisk_prop.py" "$WORK/ramdisk.cpio" \
    ro.hw_timeout_multiplier "$MULT" system/etc/ramdisk/build.prop

# Same LZ4 legacy framing the stock ramdisk uses (magic 0x184C2102).
lz4 -l -9 -f "$WORK/ramdisk.cpio" "$WORK/ramdisk.new.img" >/dev/null

# Verify the rebuilt image round-trips and carries the property.
lz4 -dc "$WORK/ramdisk.new.img" \
    | python3 -c '
import sys
sys.path.insert(0, sys.argv[1])
from patch_ramdisk_prop import parse
buf = sys.stdin.buffer.read()
prop = [e for e in parse(buf) if e["name"].endswith("system/etc/ramdisk/build.prop")]
assert prop, "rebuilt ramdisk lost system/etc/ramdisk/build.prop"
data = buf[prop[0]["data_start"]:prop[0]["data_end"]].decode()
want = "%s=%s" % (sys.argv[2], sys.argv[3])
assert want in data, "rebuilt ramdisk lacks " + want
print("verified:", want)
' "$HERE" ro.hw_timeout_multiplier "$MULT"

# Keep the stock image once; never overwrite the backup of the original.
[ -f "${IMG}.orig" ] || cp -a "$IMG" "${IMG}.orig"
cp -f "$WORK/ramdisk.new.img" "$IMG"
chmod 644 "$IMG"
ls -la "$IMG" "${IMG}.orig"
echo "patched: ro.hw_timeout_multiplier=${MULT} in $IMG"
