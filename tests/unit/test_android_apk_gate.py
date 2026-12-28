"""The ABI gate: an APK may only be installed where its native libs can load.

The phone-exit lane installs a pinned demo APK. The pin protects the artifact
identity, not its usefulness: the same APK can be side-loaded onto an x86_64
emulator (which needs lib/x86_64/libfips_android.so) and onto a physical
arm64 phone (which needs lib/arm64-v8a/). Installing the wrong one produces a
dlopen failure at runtime that reads like an app defect. So the ABI is checked
BEFORE installation, from the archive itself, and a mismatch is a loud refusal.

These are offline tests over the zip central directory: no device, no APK.
"""
import zipfile

import pytest

from lib.android_apk_gate import (
    AbiGateError,
    abis_in_apk,
    gate_abi,
    native_lib_names,
)


def make_apk(tmp_path, abis, libname="libfips_android.so", extra=()):
    """A zip with the jniLibs layout an AGP-built APK really has."""
    path = tmp_path / "demo.apk"
    with zipfile.ZipFile(path, "w") as z:
        for abi in abis:
            z.writestr(f"lib/{abi}/{libname}", b"\x7fELF" + b"\x00" * 32)
        z.writestr("AndroidManifest.xml", b"binary-xml")
        z.writestr("classes.dex", b"dex\n035\x00")
        for name, payload in extra:
            z.writestr(name, payload)
    return path


def test_abis_in_apk_reads_only_jnilibs_native_objects(tmp_path):
    apk = make_apk(
        tmp_path,
        ["arm64-v8a", "x86_64"],
        extra=[("assets/lib/notanabi/libfips_android.so", b"x"),
               ("lib/x86_64/notes.txt", b"x")],
    )
    assert abis_in_apk(apk) == {"arm64-v8a", "x86_64"}


def test_native_lib_names_reports_every_abi_directory(tmp_path):
    apk = make_apk(tmp_path, ["arm64-v8a", "armeabi-v7a", "x86_64"])
    assert native_lib_names(apk) == {
        "arm64-v8a": ["libfips_android.so"],
        "armeabi-v7a": ["libfips_android.so"],
        "x86_64": ["libfips_android.so"],
    }


def test_gate_abi_accepts_a_superset(tmp_path):
    """The universal release APK carries every ABI; any one target is fine."""
    apk = make_apk(tmp_path, ["arm64-v8a", "armeabi-v7a", "x86_64"])
    assert gate_abi(apk, "x86_64") == {"arm64-v8a", "armeabi-v7a", "x86_64"}


def test_gate_abi_refuses_a_missing_abi(tmp_path):
    """The failure this exists for: an arm64-only APK on an x86_64 emulator."""
    apk = make_apk(tmp_path, ["arm64-v8a"])
    with pytest.raises(AbiGateError) as excinfo:
        gate_abi(apk, "x86_64")
    message = str(excinfo.value)
    assert "x86_64" in message and "arm64-v8a" in message
    assert "refusing" in message.lower()


def test_gate_abi_refuses_an_apk_with_no_native_libs(tmp_path):
    """A pure-Java APK is not a smaller answer; it is the wrong artifact."""
    apk = make_apk(tmp_path, [])
    with pytest.raises(AbiGateError) as excinfo:
        gate_abi(apk, "x86_64")
    assert "no native libraries" in str(excinfo.value)


def test_gate_abi_refuses_a_non_zip(tmp_path):
    path = tmp_path / "broken.apk"
    path.write_bytes(b"not a zip at all")
    with pytest.raises(AbiGateError) as excinfo:
        gate_abi(path, "x86_64")
    assert "not a readable zip" in str(excinfo.value)


def test_gate_abi_requires_a_named_target_abi(tmp_path):
    apk = make_apk(tmp_path, ["x86_64"])
    with pytest.raises(AbiGateError):
        gate_abi(apk, "")
