"""The opt-in, hermetic QEMU/Android-VM rail for the phone-exit lane.

The physical-phone lanes in this repo assume a device on ADB and, usually, a
router on the other end. Neither exists on a host that is only a KVM box. This
module describes how the same acceptance lane is reached on such a host:

  * **opt-in** — nothing happens unless ``FIPS_QEMU_LANE`` is set, so adding
    this module cannot change how the existing lanes behave;
  * **hermetic** — the guest is a per-run AVD created under the results
    directory, driven through a host-local SDK, so a run cannot inherit another
    run's guest state and two runs cannot collide;
  * **non-destructive** — the router is not touched by default. The QEMU lane
    proves the *client* end (install, launch, request, exit-side receipt). Any
    scenario that mutates a router needs ``FIPS_QEMU_MUTATE_ROUTER=1`` and, for
    a deploy, ``FIPS_QEMU_DEPLOY=1`` as well.

The host is reached over ``ssh``. :class:`LanePlan` is a plain value object so
every property above is assertable without a network or a device.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# What the remote host needs before a run. Kept here so provisioning and the
# plan cannot drift: the rail installs exactly this list.
REQUIRED_SDK_COMPONENTS = (
    "platform-tools",
    "emulator",
    "platforms;android-34",
    "system-images;android-34;google_apis;x86_64",
)

DEFAULT_SYSTEM_IMAGE = "system-images;android-34;google_apis;x86_64"
DEFAULT_ABI = "x86_64"
DEFAULT_HOST = "t440"
DEFAULT_SDK = "~/android-sdk"

_TRUTHY = {"1", "true", "yes", "on"}


class LaneDisabled(Exception):
    """The rail was asked to do something while switched off or unconfigured."""


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in _TRUTHY


def lane_enabled() -> bool:
    """The rail is inert unless explicitly switched on."""
    return _truthy(os.environ.get("FIPS_QEMU_LANE"))


@dataclass(frozen=True)
class LanePlan:
    host: str
    sdk: str
    avd: str
    results: str
    abi: str
    system_image: str
    accelerated: bool = True
    mutates_router: bool = False
    deploy: bool = False
    guest_serial: str = "emulator-5554"
    restart_hook: str = ""
    request_count_probe: str = ""
    reachable_check_enabled: bool = False

    def ssh_target(self) -> str:
        return self.host


def plan_lane(env: dict | None = None) -> LanePlan:
    """Resolve the rail's target host, SDK and per-run AVD from the environment.

    Raises :class:`LaneDisabled` when the rail is off, when no host is named, or
    when the named host is not declared as KVM-capable. The last one matters:
    the host this repo is usually run from has no ``/dev/kvm``, and silently
    aiming an Android x86_64 emulator at it produces a boot that takes tens of
    minutes or never completes — a result that is worse than no result.
    """
    source: dict = dict(os.environ) if env is None else env
    if not _truthy(source.get("FIPS_QEMU_LANE")):
        raise LaneDisabled(
            "the QEMU/Android rail is opt-in; set FIPS_QEMU_LANE=1 to use it"
        )

    allow_no_kvm = _truthy(source.get("FIPS_QEMU_ALLOW_NO_KVM"))
    host = (source.get("FIPS_QEMU_HOST") or "").strip()
    if not host:
        if not allow_no_kvm:
            raise LaneDisabled(
                "FIPS_QEMU_HOST must name a KVM-capable host for this rail "
                "(the local host has no /dev/kvm). Set FIPS_QEMU_ALLOW_NO_KVM=1 "
                "only if you accept an unaccelerated emulator."
            )
        host = DEFAULT_HOST

    sdk = (source.get("FIPS_QEMU_SDK") or DEFAULT_SDK).strip()
    results = Path(source.get("FIPS_QEMU_RESULTS") or "results/qemu-android").expanduser()
    avd_name = (source.get("FIPS_QEMU_AVD") or "prta-fips-guest").strip()
    system_image = (source.get("FIPS_QEMU_SYSTEM_IMAGE") or DEFAULT_SYSTEM_IMAGE).strip()
    abi = (source.get("FIPS_QEMU_ABI") or DEFAULT_ABI).strip()

    return LanePlan(
        host=host,
        sdk=sdk,
        # Per-run guest state: the AVD lives under the results tree, so a run
        # never reuses another run's installed app or granted consent.
        avd=str(results / f"{avd_name}.avd"),
        results=str(results),
        abi=abi,
        system_image=system_image,
        accelerated=not allow_no_kvm,
        mutates_router=_truthy(source.get("FIPS_QEMU_MUTATE_ROUTER")),
        deploy=_truthy(source.get("FIPS_QEMU_DEPLOY")),
        guest_serial=(source.get("PHONE_EXIT_SERIAL") or "emulator-5554").strip(),
        # Both are named in the card's scope. The hook restarts the guest and
        # re-asserts reconciliation; the probe counts requests at the exit so a
        # "the app said it worked" claim is never the only witness.
        restart_hook=(
            source.get("FIPS_QEMU_RESTART_HOOK")
            or "scripts/qemu-android/restart-guest.sh"
        ),
        request_count_probe=(
            source.get("FIPS_QEMU_REQUEST_COUNT_PROBE")
            or "scripts/qemu-android/exit-request-count.sh"
        ),
        # The same-network v1 gate check is read-only and opt-in, so a lane run
        # on a network without the gate does not fail for the wrong reason.
        reachable_check_enabled=_truthy(source.get("FIPS_QEMU_CHECK_GATE")),
    )


def remote_command(plan: LanePlan, command: str) -> list[str]:
    """An ``ssh`` argv that runs ``command`` on the plan's host.

    ``bash -lc`` so the remote login profile (PATH to the SDK, ANDROID_HOME) is
    in effect; ``--`` so a command beginning with a dash is not read as an ssh
    option.
    """
    return [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
        plan.ssh_target(),
        "--",
        "bash", "-lc", command,
    ]
