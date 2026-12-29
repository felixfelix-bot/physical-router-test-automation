"""Guards on setup-local-exit.sh's fips-exit release directory resolution.

The pre-built fips-exit release is shipped as a version *directory*:

    fips-exit-0.3.0-x86_64-unknown-linux-gnu/
        fips-exit            <- admin script
        fips-exitd           <- daemon
        fips-exit-payd       <- HTTP payment service
        ...

``find_release_dir()`` returns the version directory. The caller then
constructs paths to the three binaries inside it. A previous bug resolved
the version directory itself as the binary (directories pass ``-x``), which
caused ``start`` to die with ``Is a directory``.

These tests run the real ``find_release_dir`` function against a fake HOME and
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
    fn = _extract_function(SCRIPT.read_text(encoding="utf-8"), "find_release_dir")
    harness = tmp_path / "harness.sh"
    harness.write_text(
        "#!/usr/bin/env bash\n"
        f"HOME={shlex.quote(str(home))}\n"
        f"REPO_ROOT={shlex.quote(str(repo_root))}\n"
        f"FIPS_EXIT_RELEASE_DIR={shlex.quote(override)}\n"
        f"{fn}\n"
        "find_release_dir\n",
        encoding="utf-8",
    )
    # A clean PATH with no fips-exit, so the PATH fallback cannot mask the
    # pre-built-release branch under test.
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
    return subprocess.run(
        ["bash", str(harness)], env=env, capture_output=True, text=True
    )


def _make_release(home: Path) -> Path:
    """Build the real on-disk shape: a version dir holding the binaries."""
    version_dir = home / "repos" / "fips-exit-bin" / "fips-exit-0.3.0-x86_64-unknown-linux-gnu"
    version_dir.mkdir(parents=True)
    for name in ("fips-exit", "fips-exitd", "fips-exit-payd"):
        binary = version_dir / name
        binary.write_text(f"#!/bin/sh\necho {name}\n", encoding="utf-8")
        binary.chmod(0o755)
    return version_dir


def test_resolver_returns_the_release_dir_containing_binaries(tmp_path):
    """The resolver must return the version directory, not a bare binary path.

    The caller constructs ``$dir/fips-exit``, ``$dir/fips-exitd``, etc.
    from the returned directory.
    """
    home = tmp_path / "home"
    version_dir = _make_release(home)

    result = _resolve(tmp_path, home, repo_root=tmp_path / "repo")

    assert result.returncode == 0, result.stderr
    resolved = result.stdout.strip()
    assert resolved == str(version_dir), resolved
    assert Path(resolved).is_dir()
    # The returned dir must contain the admin binary
    assert (Path(resolved) / "fips-exit").is_file()


def test_resolver_rejects_a_directory_with_no_binaries(tmp_path):
    """An empty version dir must not be returned — it has no fips-exit inside.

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

    assert result.returncode != 0, f"resolver accepted an empty directory: {result.stdout!r}"


def test_explicit_override_still_wins_when_it_is_a_valid_dir(tmp_path):
    """The FIPS_EXIT_RELEASE_DIR override must keep working."""
    home = tmp_path / "home"
    override = tmp_path / "my-release"
    override.mkdir()
    binary = override / "fips-exit"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)

    result = _resolve(tmp_path, home, repo_root=tmp_path / "repo", override=str(override))

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(override)
