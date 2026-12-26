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
    summarize_run,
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
    # The AVD is named, not a path under the results tree: the guest that
    # boots is $ANDROID_AVD_HOME/<name>, and per-run cleanliness comes from
    # `-wipe-data` in start-guest.sh rather than a never-created directory.
    assert plan.avd == "prta-fips-guest"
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


def test_plan_names_the_remote_interpreter_not_a_bare_python3(monkeypatch):
    """The lane host is a KVM box, not a Python dev box.

    Provisioning installs the SDK; nothing installs pytest. A plan that runs
    ``python3 -m pytest`` on the host therefore fails with
    ``No module named pytest`` after the guest has already booted — which is
    what happened on the first real run. The interpreter is named explicitly so
    it is provisioned rather than assumed.
    """
    monkeypatch.setenv("FIPS_QEMU_LANE", "1")
    monkeypatch.setenv("FIPS_QEMU_HOST", "t440")
    monkeypatch.delenv("FIPS_QEMU_PYTHON", raising=False)
    plan = plan_lane()
    assert plan.remote_python, "plan must name the interpreter that runs pytest"
    assert plan.remote_python.endswith("/bin/python"), plan.remote_python
    assert plan.remote_python != "python3"


def test_plan_honours_an_explicit_remote_interpreter(monkeypatch):
    monkeypatch.setenv("FIPS_QEMU_LANE", "1")
    monkeypatch.setenv("FIPS_QEMU_HOST", "t440")
    monkeypatch.setenv("FIPS_QEMU_PYTHON", "/opt/prta/bin/python")
    assert plan_lane().remote_python == "/opt/prta/bin/python"


# --- the run must be able to tell a real run from a silent skip ---------------

def test_all_skipped_run_is_not_a_pass():
    """A rail that never ran must not report success.

    ``run-lane.sh`` returned 0 on its first end-to-end invocation while every
    test in the module skipped, because FIPS_QEMU_LANE was not propagated into
    the remote environment. A green exit code for a run that exercised nothing
    is the worst outcome this rail can produce: it looks like evidence.
    """
    output = (
        "tests/phone/test_qemu_android_fips_lane.py::test_apk_identity_and_abi "
        "SKIPPED [ 66%]\n"
        "tests/phone/test_qemu_android_fips_lane.py::test_install_and_launch "
        "SKIPPED [ 77%]\n"
        "============================== 9 skipped in 0.30s "
        "==============================\n"
    )
    verdict = summarize_run(output)
    assert verdict.skipped == 9
    assert verdict.passed == 0
    assert verdict.ran is False
    assert verdict.is_pass() is False


def test_a_run_with_passes_is_a_pass_even_with_some_skips():
    output = (
        "tests/phone/test_qemu_android_fips_lane.py::test_install_and_launch "
        "PASSED [ 77%]\n"
        "tests/phone/test_qemu_android_fips_lane.py::test_exit_venue_is_only_"
        "the_exit_when_one_is_named SKIPPED [ 55%]\n"
        "======================== 8 passed, 1 skipped in 12.03s "
        "========================"
    )
    verdict = summarize_run(output)
    assert verdict.passed == 8
    assert verdict.skipped == 1
    assert verdict.ran is True
    assert verdict.is_pass() is True


def test_a_failing_run_is_not_a_pass():
    output = ("FAILED tests/phone/test_qemu_android_fips_lane.py::x - AssertionError\n"
              "================= 1 failed, 7 passed, 1 skipped in 21.83s "
              "================")
    verdict = summarize_run(output)
    assert verdict.failed == 1
    assert verdict.is_pass() is False


def test_summarize_run_does_not_invent_counts_from_prose():
    """Only pytest's own summary line is trusted, not the word 'passed' in a
    test name or a docstring echoed into output."""
    output = (
        "tests/phone/test_qemu_android_fips_lane.py::test_passed_things_skipped "
        "PASSED [ 11%]\n"
        "============================== 1 passed in 0.05s "
        "==============================\n"
    )
    verdict = summarize_run(output)
    assert verdict.passed == 1
    assert verdict.skipped == 0
