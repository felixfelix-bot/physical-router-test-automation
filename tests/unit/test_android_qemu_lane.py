"""The opt-in QEMU/Android-VM rail: how it is reached, and what it may touch.

Three properties are pinned here, offline, before any device exists:

  * opt-in — the rail does nothing unless FIPS_QEMU_LANE is set, so the
    existing physical-device lanes are unaffected by its presence;
  * hermetic — the emulator runs against a host SDK and a per-run AVD under the
    results directory, so a run cannot inherit another run's guest state;
  * non-destructive — the rail never mutates the router by default, and the
    only route to a mutating scenario is an explicit opt-in flag.

The remote host is reached over ssh; the plan is a value object, so the whole
thing is asserted without a network.
"""
import pytest

from lib.android_qemu_lane import (
    LaneDisabled,
    LanePlan,
    REQUIRED_SDK_COMPONENTS,
    lane_enabled,
    plan_lane,
    remote_command,
)


def test_lane_is_off_unless_explicitly_enabled(monkeypatch):
    monkeypatch.delenv("FIPS_QEMU_LANE", raising=False)
    assert lane_enabled() is False
    with pytest.raises(LaneDisabled):
        plan_lane()


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "TRUE"])
def test_lane_enable_values(monkeypatch, value):
    monkeypatch.setenv("FIPS_QEMU_LANE", value)
    assert lane_enabled() is True


def test_lane_stays_off_for_a_zero(monkeypatch):
    monkeypatch.setenv("FIPS_QEMU_LANE", "0")
    assert lane_enabled() is False


def test_plan_names_the_kvm_host_and_the_sdk_it_needs(monkeypatch):
    monkeypatch.setenv("FIPS_QEMU_LANE", "1")
    monkeypatch.setenv("FIPS_QEMU_HOST", "t440")
    monkeypatch.setenv("FIPS_QEMU_SDK", "/home/c08r4d0r/android-sdk")
    plan = plan_lane()
    assert plan.host == "t440"
    assert plan.sdk == "/home/c08r4d0r/android-sdk"
    # The AVD is created per run under the results dir: no shared guest state.
    assert plan.avd.startswith(plan.results.rstrip("/"))
    assert plan.abi == "x86_64"
    assert plan.system_image == "system-images;android-34;google_apis;x86_64"


def test_plan_refuses_a_host_without_kvm_capability_by_default(monkeypatch):
    """The local host has no /dev/kvm; a plan must not silently target it."""
    monkeypatch.setenv("FIPS_QEMU_LANE", "1")
    monkeypatch.delenv("FIPS_QEMU_HOST", raising=False)
    monkeypatch.delenv("FIPS_QEMU_ALLOW_NO_KVM", raising=False)
    with pytest.raises(LaneDisabled) as excinfo:
        plan_lane()
    assert "FIPS_QEMU_HOST" in str(excinfo.value)


def test_plan_may_target_a_host_without_kvm_only_with_an_explicit_flag(monkeypatch):
    monkeypatch.setenv("FIPS_QEMU_LANE", "1")
    monkeypatch.setenv("FIPS_QEMU_ALLOW_NO_KVM", "1")
    plan = plan_lane()
    assert plan.accelerated is False


def test_required_sdk_components_cover_platform_tools_and_the_image():
    joined = " ".join(REQUIRED_SDK_COMPONENTS)
    assert "platform-tools" in joined
    assert "emulator" in joined
    assert "google_apis" in joined
    assert "x86_64" in joined


def test_remote_command_is_a_single_ssh_invocation():
    plan = LanePlan(host="t440", sdk="/sdk", avd="/r/avd", results="/r",
                    abi="x86_64",
                    system_image="system-images;android-34;google_apis;x86_64",
                    accelerated=True)
    argv = remote_command(plan, "adb devices")
    assert argv[0] == "ssh"
    assert "t440" in argv
    assert argv[-1] == "adb devices"
    assert "--" in argv or "bash" in " ".join(argv)


def test_plan_defaults_are_read_only_against_the_router(monkeypatch):
    monkeypatch.setenv("FIPS_QEMU_LANE", "1")
    monkeypatch.setenv("FIPS_QEMU_HOST", "t440")
    plan = plan_lane()
    assert plan.mutates_router is False
    assert plan.deploy is False


def test_a_mutating_plan_needs_the_explicit_flag(monkeypatch):
    monkeypatch.setenv("FIPS_QEMU_LANE", "1")
    monkeypatch.setenv("FIPS_QEMU_HOST", "t440")
    monkeypatch.setenv("FIPS_QEMU_MUTATE_ROUTER", "1")
    monkeypatch.setenv("FIPS_QEMU_DEPLOY", "1")
    plan = plan_lane()
    assert plan.mutates_router is True
    assert plan.deploy is True


def test_plan_carries_a_restart_hook_and_a_request_count_probe(monkeypatch):
    """Restart recovery and request counting are named in the card; a plan
    that does not say how to do them is not a plan."""
    monkeypatch.setenv("FIPS_QEMU_LANE", "1")
    monkeypatch.setenv("FIPS_QEMU_HOST", "t440")
    plan = plan_lane()
    assert plan.restart_hook, "plan must name the restart-recovery hook"
    assert plan.request_count_probe, "plan must name the request-count probe"
