"""The opt-in, hermetic QEMU/Android-VM rail for the phone-exit lane.

The physical-phone lanes in this repo assume a device on ADB and, usually, a
router on the other end. Neither exists on a host that is only a KVM box. This
module describes how the same acceptance lane is reached on such a host:

  * **opt-in** — nothing happens unless ``FIPS_QEMU_LANE`` is set, so adding
    this module cannot change how the existing lanes behave;
  * **hermetic** — the guest is booted with ``-no-snapshot -wipe-data``, so a
    run cannot inherit another run's installed app or granted consent. The AVD
    itself is a persistent one named ``$ANDROID_AVD_HOME/<name>`` (see
    ``scripts/qemu-android/start-guest.sh``); per-run cleanliness comes from
    wiping its userdata on every boot;
  * **non-destructive** — the router is not touched by default. The QEMU lane
    proves the *client* end (install, launch, request, exit-side receipt). Any
    scenario that mutates a router needs ``FIPS_QEMU_MUTATE_ROUTER=1`` and, for
    a deploy, ``FIPS_QEMU_DEPLOY=1`` as well.

The host is reached over ``ssh``. :class:`LanePlan` is a plain value object so
every property above is assertable without a network or a device.
"""
from __future__ import annotations

import os
import re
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
# The interpreter that runs pytest on the lane host. Provisioning installs the
# SDK, not a Python dev environment, so a bare ``python3`` there has no pytest
# and no way to get one (the host is typically offline to PyPI). Naming it lets
# provision-host.sh build it and lets run-lane.sh use it instead of guessing.
DEFAULT_REMOTE_PYTHON = "~/.prta-lane-venv/bin/python"
DEFAULT_REMOTE_VENV = "~/.prta-lane-venv"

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
    remote_python: str = ""

    def ssh_target(self) -> str:
        return self.host


def plan_lane(env: dict | None = None) -> LanePlan:
    """Resolve the rail's target host, SDK and AVD name from the environment.

    Raises :class:`LaneDisabled` when the rail is off or when no host is
    named. It does NOT probe ``/dev/kvm``: the lane host is remote, and there
    is no cheap way to read its capability from here — so "KVM-capable" is an
    operator assertion that the host must satisfy, not a check this function
    performs. ``FIPS_QEMU_ALLOW_NO_KVM=1`` is the explicit opt-out that says
    "I know there is no KVM and accept an unaccelerated emulator"; without it a
    nameless host is refused, because the host this repo usually runs from has
    no ``/dev/kvm`` and an Android x86_64 guest there boots for tens of minutes
    or never — a result worse than no result.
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
        # The AVD name, not a path. The guest that actually boots is the one
        # under $ANDROID_AVD_HOME (see start-guest.sh); an earlier revision
        # reported `results/<name>.avd` here while start-guest.sh booted
        # $HOME/.android/avd/<name> — a plan field describing a guest nobody
        # started. Per-run cleanliness comes from -wipe-data on every boot, not
        # from a directory that is never created.
        avd=avd_name,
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
        # Named, not assumed: see DEFAULT_REMOTE_PYTHON.
        remote_python=(
            source.get("FIPS_QEMU_PYTHON") or DEFAULT_REMOTE_PYTHON
        ).strip(),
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


# pytest's own summary line, e.g.
#   "======================= 8 passed, 1 skipped in 12.03s ======================="
# Only this line is trusted. Scanning the body for the words would count a test
# named ``test_passed_things_skipped`` or a docstring echoed into output.
_SUMMARY_LINE = re.compile(
    r"=+\s*(?P<body>[^=\n]*?\b(?:passed|failed|error|errors|skipped|xfailed|"
    r"xpassed|deselected|warning|warnings)[^=\n]*?)\s+in\s+\d"
)
_COUNT = re.compile(r"(?P<n>\d+)\s+(?P<word>passed|failed|error|errors|skipped)")


@dataclass(frozen=True)
class RunVerdict:
    """What a lane run actually did, read from pytest's summary line."""

    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    summary_found: bool = False

    @property
    def ran(self) -> bool:
        """True when at least one test executed rather than skipping.

        A skip is pytest's way of saying "this did not run here". A module whose
        every test skipped exercised nothing, however green the exit code.
        """
        return (self.passed + self.failed + self.errors) > 0

    def is_pass(self) -> bool:
        """A pass requires a real run AND no failures or errors."""
        return self.summary_found and self.ran and self.failed == 0 and self.errors == 0


def summarize_run(output: str) -> RunVerdict:
    """Read a pytest run's outcome from its summary line.

    Used by ``run-lane.sh`` to refuse to report success for a run that skipped
    everything — the failure mode where a missing env var made the whole rail
    inert while the script still exited 0.
    """
    match = None
    for candidate in _SUMMARY_LINE.finditer(output):
        match = candidate
    if match is None:
        return RunVerdict(summary_found=False)
    counts = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    for item in _COUNT.finditer(match.group("body")):
        word = item.group("word")
        key = "errors" if word == "error" else word
        if word == "errors":
            key = "errors"
        counts[key] += int(item.group("n"))
    return RunVerdict(summary_found=True, **counts)
