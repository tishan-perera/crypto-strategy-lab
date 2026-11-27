"""bootstrap.sh is exercised only through --dry-run (or early failures) with
fake uname/uv/python3.12 binaries first on PATH. No venv, network or install."""
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "bootstrap.sh"


def _exe(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def env(tmp_path):
    root = tmp_path / "repo"
    (root / "cryptobt").mkdir(parents=True)
    bindir = tmp_path / "bin"
    _exe(bindir / "uname", 'echo Darwin')
    # Keep real tools (dirname, cd builtins, grep...) reachable after the stubs.
    e = dict(os.environ)
    e["PATH"] = f"{bindir}:/usr/bin:/bin"
    e["BOOTSTRAP_ROOT"] = str(root)
    return {"root": root, "bin": bindir, "env": e}


def _run(env, *args):
    return subprocess.run(
        ["/bin/bash", str(SCRIPT), *args],
        env=env["env"], capture_output=True, text=True, cwd=env["root"],
    )


def _fake_venv(root, version="3.12.4"):
    _exe(root / ".venv" / "bin" / "python", f'echo "Python {version}"')


def _dry(out):
    return [l for l in out.splitlines() if l.startswith("DRY: ")]


def test_bootstrap_dry_run_lists_steps_in_order(env):
    _exe(env["bin"] / "uv", "exit 0")
    r = _run(env, "--dry-run")
    assert r.returncode == 0, r.stderr + r.stdout
    assert _dry(r.stdout) == [
        "DRY: uv venv -p 3.12 .venv",
        'DRY: uv pip install --python .venv/bin/python -e "cryptobt[dev]"',
        "DRY: cd cryptobt && ../.venv/bin/python -m cryptobt download",
        "DRY: cd cryptobt && ../.venv/bin/python -m pytest -q",
        "DRY: cd cryptobt && ../.venv/bin/python -m cryptobt setup check",
    ]
    steps = [l for l in r.stdout.splitlines() if l.startswith("==> ")]
    assert len(steps) >= 5
    assert r.stdout.rstrip().splitlines()[-1] == (
        "Bootstrap complete. Next: see docs/setup.md")


def test_bootstrap_prefers_uv_then_python312(env):
    # No uv, but python3.12 present.
    _exe(env["bin"] / "python3.12", "exit 0")
    r = _run(env, "--dry-run")
    assert r.returncode == 0, r.stderr + r.stdout
    d = _dry(r.stdout)
    assert d[0] == "DRY: python3.12 -m venv .venv"
    assert d[1] == 'DRY: .venv/bin/python -m pip install -e "cryptobt[dev]"'
    # Both present: uv wins.
    _exe(env["bin"] / "uv", "exit 0")
    r = _run(env, "--dry-run")
    assert _dry(r.stdout)[0] == "DRY: uv venv -p 3.12 .venv"


def test_fails_when_no_python_found(env):
    r = _run(env, "--dry-run")
    assert r.returncode != 0
    assert "FAILED: Install uv: brew install uv (or https://docs.astral.sh/uv/)" in r.stdout
    assert "Bootstrap complete" not in r.stdout


def test_bootstrap_dry_run_idempotent(env):
    _exe(env["bin"] / "uv", "exit 0")
    _fake_venv(env["root"])
    r = _run(env, "--dry-run")
    assert r.returncode == 0, r.stderr + r.stdout
    d = _dry(r.stdout)
    assert not any(" venv " in x for x in d)
    # install still runs on reuse
    assert d[0] == 'DRY: uv pip install --python .venv/bin/python -e "cryptobt[dev]"'


def test_wrong_venv_version_is_not_reused(env):
    _exe(env["bin"] / "uv", "exit 0")
    _fake_venv(env["root"], "3.11.9")
    r = _run(env, "--dry-run")
    assert _dry(r.stdout)[0] == "DRY: uv venv -p 3.12 .venv"


def test_skip_flags_and_no_data_passthrough(env):
    _exe(env["bin"] / "uv", "exit 0")
    r = _run(env, "--dry-run", "--skip-data")
    d = _dry(r.stdout)
    assert not any("cryptobt download" in x for x in d)
    assert any("pytest" in x for x in d)
    assert d[-1] == "DRY: cd cryptobt && ../.venv/bin/python -m cryptobt setup check --no-data"

    r = _run(env, "--dry-run", "--skip-tests")
    d = _dry(r.stdout)
    assert not any("pytest" in x for x in d)
    assert any("cryptobt download" in x for x in d)
    assert d[-1].endswith("setup check")

    r = _run(env, "--dry-run", "--skip-data", "--skip-tests")
    d = _dry(r.stdout)
    assert len(d) == 3
    assert d[-1].endswith("setup check --no-data")


def test_bootstrap_never_calls_launchctl_git_or_paper():
    text = SCRIPT.read_text()
    code = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
    for banned in ("launchctl", "sudo", "paper"):
        assert banned not in code
    import re
    assert not re.search(r"(^|[\s;&|(])git(\s|$)", code)
    assert os.access(SCRIPT, os.X_OK)


def test_fails_off_macos(env):
    _exe(env["bin"] / "uname", "echo Linux")
    _exe(env["bin"] / "uv", "exit 0")
    r = _run(env, "--dry-run")
    assert r.returncode != 0
    assert "FAILED:" in r.stdout
    assert "DRY:" not in r.stdout


def test_unknown_flag_rejected(env):
    r = _run(env, "--bogus")
    assert r.returncode != 0


def test_install_uses_lock_as_constraint_when_present(env):
    (env["root"] / "cryptobt" / "requirements.lock").write_text("numpy==1.0\n")
    _exe(env["bin"] / "python3.12", "exit 0")
    r = _run(env, "--dry-run")
    assert _dry(r.stdout)[1] == (
        'DRY: .venv/bin/python -m pip install -e "cryptobt[dev]" -c cryptobt/requirements.lock')
    _exe(env["bin"] / "uv", "exit 0")
    r = _run(env, "--dry-run")
    assert _dry(r.stdout)[1] == ('DRY: uv pip install --python .venv/bin/python -e "cryptobt[dev]"'
                                 ' -c cryptobt/requirements.lock')
