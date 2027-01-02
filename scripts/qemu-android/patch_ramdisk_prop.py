"""Rewrite one member of an Android newc ramdisk cpio in place.

Extracting the ramdisk with `cpio -idm` needs root for its device nodes
(/dev/null, /dev/console...) and fails as an unprivileged user. This patcher
walks the cpio archive and rewrites only the named member's bytes, leaving every
other member — device node, ownership, mode, order — byte-identical.
"""
from __future__ import annotations

import sys


def parse(buf: bytes):
    """Return the list of cpio members with offsets into ``buf``."""
    off = 0
    out = []
    while off + 110 <= len(buf):
        hdr = buf[off:off + 110]
        if hdr[:6] != b"070701":
            raise ValueError(f"not a newc archive at {off}: {hdr[:6]!r}")
        fields = [int(hdr[6 + 8 * i:6 + 8 * (i + 1)], 16) for i in range(13)]
        (ino, mode, uid, gid, nlink, mtime, filesize,
         devmajor, devminor, rdevmajor, rdevminor, namesize, check) = fields
        name_start = off + 110
        name_end = name_start + namesize
        name = buf[name_start:name_end - 1].decode("utf-8", "replace")
        data_start = name_end
        data_end = data_start + filesize
        pad = (-(data_end - off)) % 4
        out.append({
            "start": off, "hdr": hdr, "fields": fields, "name": name,
            "name_start": name_start, "name_end": name_end,
            "data_start": data_start, "data_end": data_end,
            "next": data_end + pad,
        })
        off = data_end + pad
        if name == "TRAILER!!!":
            break
    return out


def set_filesize(hdr: bytes, size: int) -> bytes:
    b = bytearray(hdr)
    b[6 + 8 * 6:6 + 8 * 6 + 8] = b"%08x" % size
    return bytes(b)


def pad4(data: bytes) -> bytes:
    return data + b"\x00" * ((-len(data)) % 4)


def patch_member(buf: bytes, suffix: str, transform):
    """Apply ``transform`` to the member whose name ends with ``suffix``."""
    out = bytearray()
    changed = []
    for e in parse(buf):
        if e["name"].endswith(suffix):
            data = buf[e["data_start"]:e["data_end"]]
            new = transform(data)
            hdr = e["hdr"] if len(new) == len(data) else set_filesize(e["hdr"], len(new))
            out += hdr
            out += e["name"].encode() + b"\x00"
            out += pad4(new)
            changed.append(e["name"])
            continue
        out += buf[e["start"]:e["next"]]
    if not changed:
        raise ValueError(f"member ending in {suffix!r} not found")
    return bytes(out), changed


def add_property(data: bytes, key: str, value: str) -> bytes:
    text = data.decode("utf-8", "replace")
    lines = text.split("\n")
    want = f"{key}={value}"
    for i, ln in enumerate(lines):
        if ln.startswith(f"{key}="):
            lines[i] = want
            break
    else:
        for i, ln in enumerate(lines):
            if ln.strip() == "# end of file":
                lines.insert(i, want)
                break
        else:
            if lines and lines[-1] == "":
                lines.insert(len(lines) - 1, want)
            else:
                lines.append(want)
    out = "\n".join(lines)
    if not out.endswith("\n"):
        out += "\n"
    return out.encode()


def main(argv):
    archive, key, value = argv[1], argv[2], argv[3]
    suffix = argv[4] if len(argv) > 4 else "system/etc/ramdisk/build.prop"
    with open(archive, "rb") as fh:
        buf = fh.read()
    newbuf, changed = patch_member(
        buf, suffix, lambda d: add_property(d, key, value))
    with open(archive, "wb") as fh:
        fh.write(newbuf)
    print("patched:", ", ".join(changed), f"{key}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
