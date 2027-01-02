"""The ramdisk property patcher: rewrite one member, keep the rest byte-identical."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "qemu-android"
sys.path.insert(0, str(SCRIPTS))

from patch_ramdisk_prop import add_property, parse, patch_member  # noqa: E402


def _member(name: str, data: bytes) -> bytes:
    hdr = ("070701" + "%08x" * 13) % (
        1, 0o100644, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(name) + 1, 0,
    )
    body = hdr.encode() + name.encode() + b"\x00" + data
    body += b"\x00" * ((-len(body)) % 4)
    return body


def _archive(members):
    out = b"".join(members)
    out += _member("TRAILER!!!", b"")
    return out


def test_add_property_inserts_before_end_of_file_marker():
    prop = b"ro.a=1\n# end of file\n"
    out = add_property(prop, "ro.hw_timeout_multiplier", "20").decode()
    assert out == "ro.a=1\nro.hw_timeout_multiplier=20\n# end of file\n"


def test_add_property_replaces_an_existing_value():
    prop = b"ro.hw_timeout_multiplier=4\nro.a=1\n# end of file\n"
    out = add_property(prop, "ro.hw_timeout_multiplier", "20").decode()
    assert out.count("ro.hw_timeout_multiplier=20") == 1
    assert "=4\n" not in out


def test_add_property_appends_without_a_marker():
    out = add_property(b"ro.a=1\n", "ro.hw_timeout_multiplier", "20").decode()
    assert out.endswith("ro.hw_timeout_multiplier=20\n")


def test_patch_member_keeps_other_members_byte_identical():
    other = _member("system/bin/foo", b"binary-data\x00\x01")
    before = _archive([other])
    prop = _member("system/etc/ramdisk/build.prop", b"ro.a=1\n")
    buf = _archive([other, prop])
    newbuf, changed = patch_member(buf, "system/etc/ramdisk/build.prop",
                                   lambda d: add_property(d, "ro.hw_timeout_multiplier", "20"))
    assert len(changed) == 1
    # The first member's bytes are untouched.
    assert newbuf.startswith(other)
    entries = {e["name"]: e for e in parse(newbuf)}
    data = newbuf[entries["system/etc/ramdisk/build.prop"]["data_start"]:
                  entries["system/etc/ramdisk/build.prop"]["data_end"]]
    assert b"ro.hw_timeout_multiplier=20" in data
    assert entries["system/bin/foo"]["data_end"] - entries["system/bin/foo"]["data_start"] == len(b"binary-data\x00\x01")
    # Repacking produced a valid archive that ends with TRAILER.
    assert parse(newbuf)[-1]["name"] == "TRAILER!!!"


def test_patch_member_missing_suffix_raises():
    buf = _archive([_member("system/bin/foo", b"x")])
    try:
        patch_member(buf, "does/not/exist", lambda d: d)
    except ValueError as exc:
        assert "not found" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_patch_ramdisk_prop_cli_is_invocable(tmp_path):
    buf = _archive([_member("system/etc/ramdisk/build.prop", b"ro.a=1\n")])
    archive = tmp_path / "ramdisk.cpio"
    archive.write_bytes(buf)
    result = subprocess.run(
        [sys.executable, str(SCRIPTS / "patch_ramdisk_prop.py"), str(archive),
         "ro.hw_timeout_multiplier", "20"],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    entries = {e["name"]: e for e in parse(archive.read_bytes())}
    e = entries["system/etc/ramdisk/build.prop"]
    data = archive.read_bytes()[e["data_start"]:e["data_end"]]
    assert b"ro.hw_timeout_multiplier=20" in data
