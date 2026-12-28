"""ABI gate for the phone-exit APK: check the archive, not the device.

The lane installs a pinned demo APK. The pin proves *which* artifact it is; it
says nothing about whether that artifact can run on the guest in front of it.
An x86_64 emulator needs ``lib/x86_64/libfips_android.so``; a physical arm64
phone needs ``lib/arm64-v8a/``. Side-loading the wrong one succeeds, then fails
at ``dlopen`` — which reads like an app defect and wastes a whole debug cycle.

So the ABI is read from the APK's own zip directory before installation, and a
mismatch is a refusal with both sides named.

Why the archive and not ``aapt``: this must work on a host that has the APK but
no Android SDK, and it must be assertable offline in the unit suite.
"""
from __future__ import annotations

import re
import zipfile
from pathlib import Path

# The jniLibs layout AGP produces: lib/<abi>/<name>.so
_LIB_ENTRY = re.compile(r"^lib/(?P<abi>[^/]+)/(?P<name>[^/]+\.so)$")


class AbiGateError(Exception):
    """The APK cannot serve the requested ABI; refuse before installing."""


def _entries(apk: Path | str) -> list[str]:
    path = Path(apk)
    try:
        with zipfile.ZipFile(path) as archive:
            return archive.namelist()
    except zipfile.BadZipFile as exc:
        raise AbiGateError(f"{path} is not a readable zip: {exc}") from exc
    except OSError as exc:
        raise AbiGateError(f"{path} is not a readable zip: {exc}") from exc


def native_lib_names(apk: Path | str) -> dict[str, list[str]]:
    """Map each ABI directory in the APK to the ``.so`` files inside it.

    Only ``lib/<abi>/*.so`` counts. A file under ``assets/`` or a non-``.so``
    under ``lib/`` is not a loadable native object and is ignored, so a stray
    path cannot make an ABI look present.
    """
    found: dict[str, list[str]] = {}
    for entry in _entries(apk):
        match = _LIB_ENTRY.match(entry)
        if match:
            found.setdefault(match.group("abi"), []).append(match.group("name"))
    return {abi: sorted(names) for abi, names in sorted(found.items())}


def abis_in_apk(apk: Path | str) -> set[str]:
    """The set of ABIs the APK carries a native library for."""
    return set(native_lib_names(apk))


def gate_abi(apk: Path | str, target_abi: str) -> set[str]:
    """Refuse unless ``apk`` carries a native library for ``target_abi``.

    Returns the ABIs the APK does carry, so a caller can log what it accepted.
    """
    if not target_abi or not target_abi.strip():
        raise AbiGateError("no target ABI given; refusing to install blindly")
    target = target_abi.strip()
    abis = abis_in_apk(apk)
    if not abis:
        raise AbiGateError(
            f"{apk} carries no native libraries; refusing to install it as the "
            f"fips2go client (needed {target})"
        )
    if target not in abis:
        raise AbiGateError(
            f"{apk} has no {target} native library — refusing to install it on a "
            f"{target} guest; it carries {sorted(abis)}"
        )
    return abis
