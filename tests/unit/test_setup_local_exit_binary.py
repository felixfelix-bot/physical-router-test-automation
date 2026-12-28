"""Guards on setup-local-exit.sh's fips-exit binary resolution.

The pre-built fips-exit release is shipped as a version *directory*:

    fips-exit-0.3.0-x86_64-unknown-linux-gnu/
        fips-exit            <- the executable
        fips-exit-client
        ...

``find_exit_binary()`` used to test ``-x`` on the version directory itself.
Directories are executable, so ``-x`` is true, and the resolver returned the
*directory*. ``cmd_start`` then handed that path to ``systemd-run`` and the
scope died with ``Is a directory``.

These tests run the real ``find_exit_binary`` function against a fake HOME and
repo layout (no network, no root, no systemd): the function text is lifted
verbatim out of the shipped script so the test pins the code that actually
runs, not a re-implementation of it.
"""
import shlex
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts" / "qemu-android"
SCRIPT = SCRIPTS / "setup-local-exit.sh"


def _extract_function(text: str, name: str) -> str:
    """Return the full ``name() { ... }`` definition, braces balanced."""
    start = text.index(f"{name}() {{")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    raise AssertionError(f"unbalanced braces in {name}()")


def _resolve(tmp_path: Path, home: Path, repo_root: Path, override: str = "") -> subprocess.CompletedProcess:
    """Source the shipped function with a controlled env and call it."""
    fn = _extract_function(SCRIPT.read_text(encoding="utf-8"), "find_exit_binary")
    harness = tmp_path / "harness.sh"
    harness.write_text(
        "#!/usr/bin/env bash\n"
        f"HOME={shlex.quote(str(home))}\n"
        f"REPO_ROOT={shlex.quote(str(repo_root))}\n"
        f"FIPS_EXIT_BINARY={shlex.quote(override)}\n"
        f"{fn}\n"
        "find_exit_binary\n",
        encoding="utf-8",
    )
    # A clean PATH with no fips-exit, so the PATH fallback cannot mask the
    # pre-built-release branch under test.
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    return subprocess.run(
        ["bash", str(harness)], env=env, capture_output=True, text=True
    )


def _make_release(home: Path) -> Path:
    """Build the real on-disk shape: a version dir holding an fips-exit file."""
    version_dir = home / "repos" / "fips-exit-bin" / "fips-exit-0.3.0-x86_64-unknown-linux-gnu"
    version_dir.mkdir(parents=True)
    binary = version_dir / "fips-exit"
    binary.write_text("#!/bin/sh\necho fips-exit\n", encoding="utf-8")
    binary.chmod(0o755)
    return version_dir


def test_resolver_returns_the_binary_inside_the_version_dir_not_the_dir(tmp_path):
    """RED before the fix: ``-x`` matched the directory, so this returned the dir.

    ``start`` then failed with ``Is a directory``. The resolver must return the
    executable file *inside* the version directory.
    """
    home = tmp_path / "home"
    version_dir = _make_release(home)

    result = _resolve(tmp_path, home, repo_root=tmp_path / "repo")

    assert result.returncode == 0, result.stderr
    resolved = result.stdout.strip()
    assert resolved == str(version_dir / "fips-exit"), resolved
    assert resolved != str(version_dir), "resolver returned the version directory"
    assert Path(resolved).is_file() and not Path(resolved).is_dir()


def test_resolver_rejects_a_bare_executable_directory_with_no_binary(tmp_path):
    """An executable version dir with no fips-exit inside must not be returned.

    ``-x`` is true for any directory, so a directory-only match is a false
    positive; the resolver must fall through to a non-zero result instead.
    """
    home = tmp_path / "home"
    version_dir = (
        home / "repos" / "fips-exit-bin" / "fips-exit-0.3.0-x86_64-unknown-linux-gnu"
    )
    version_dir.mkdir(parents=True)
    # empty, but a directory is still "executable"
    assert version_dir.is_dir()

    result = _resolve(tmp_path, home, repo_root=tmp_path / "repo")

    assert result.returncode != 0, f"resolver accepted a directory: {result.stdout!r}"
    assert str(version_dir) not in result.stdout


def test_explicit_override_still_wins_when_it_is_an_executable_file(tmp_path):
    """The FIPS_EXIT_BINARY override must keep working."""
    home = tmp_path / "home"
    override = tmp_path / "my-fips-exit"
    override.write_text("#!/bin/sh\n", encoding="utf-8")
    override.chmod(0o755)

    result = _resolve(tmp_path, home, repo_root=tmp_path / "repo", override=str(override))

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(override)
