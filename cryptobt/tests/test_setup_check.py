import json
import shutil
import subprocess
from pathlib import Path

import pytest

from cryptobt import __main__ as cli
from cryptobt.setup_check import Check, exit_code, run_checks

REAL = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path):
    shutil.copytree(REAL / "state", tmp_path / "state")
    for name in ("paper_protocol.json", "paper_protocol.sha256"):
        shutil.copy2(REAL / name, tmp_path / name)
    for sym in ("BTCUSDT", "ETHUSDT"):
        d = tmp_path / "data_cache" / "klines" / sym
        d.mkdir(parents=True)
        (d / f"{sym}-1h-2023-01.zip").write_bytes(b"x")
    return tmp_path


def _run(project, **kw):
    kw.setdefault("agents_dir", project / "agents")
    kw.setdefault("port_probe", lambda port: "free")
    return run_checks(project, **kw)


def _by_name(checks):
    return {c.name: c for c in checks}


def test_check_passes_with_real_frozen_state(project):
    checks = _run(project)
    assert [c.name for c in checks[:4]] == ["package", "freeze", "holdout", "data"]
    assert all(c.ok for c in checks if c.required), checks
    assert exit_code(checks) == 0


def test_tampered_freeze_fails(project):
    p = project / "state" / "freeze.json"
    raw = bytearray(p.read_bytes())
    raw[-3] ^= 0x01
    p.write_bytes(bytes(raw))
    checks = _run(project)
    assert not _by_name(checks)["freeze"].ok
    assert exit_code(checks) == 1


def test_holdout_not_pass_fails(project):
    p = project / "state" / "holdout_verdicts.json"
    v = json.loads(p.read_text())
    v["s1_hp_trend"]["label"] = "fail"
    p.write_text(json.dumps(v))
    checks = _run(project)
    assert not _by_name(checks)["holdout"].ok
    assert exit_code(checks) == 1


def test_missing_data_fails_unless_no_data(project):
    shutil.rmtree(project / "data_cache")
    checks = _run(project)
    assert not _by_name(checks)["data"].ok
    assert exit_code(checks) == 1
    checks = _run(project, data=False)
    data = _by_name(checks)["data"]
    assert not data.required
    assert exit_code(checks) == 0


def test_protocol_check_passes_with_tracked_protocol(project):
    p = _by_name(_run(project))["protocol"]
    assert p.ok and p.required
    assert "56 days" in p.detail


@pytest.mark.parametrize("damage", ["edit", "missing", "no_sidecar"])
def test_edited_or_missing_protocol_fails(project, damage):
    proto = project / "paper_protocol.json"
    if damage == "edit":
        proto.write_text(proto.read_text().replace('"length_days": 56', '"length_days": 84'))
    elif damage == "missing":
        proto.unlink()
    else:
        (project / "paper_protocol.sha256").unlink()
    checks = _run(project)
    p = _by_name(checks)["protocol"]
    assert not p.ok and p.required
    assert exit_code(checks) == 1


def test_check_passes_without_agents_or_record(project):
    checks = _run(project)
    by = _by_name(checks)
    assert not by["agents"].ok and not by["agents"].required
    assert not by["paper_record"].ok and not by["paper_record"].required
    assert exit_code(checks) == 0


def test_cli_prints_one_line_per_check(project, capsys):
    code = cli.main(["setup", "check", "--root", str(project), "--agents-dir", str(project / "agents")])
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 8
    assert all(l.split()[0] in ("PASS", "FAIL", "INFO") for l in lines)
    assert code in (0, 1)
    assert "\x1b" not in "".join(lines)


def test_exit_code_ignores_optional():
    assert exit_code([Check("a", True, True, ""), Check("b", False, False, "")]) == 0
    assert exit_code([Check("a", False, True, "")]) == 1


def test_state_dir_tracked_and_archives_ignored():
    repo = REAL.parent

    def ignored(path):
        return subprocess.run(["git", "check-ignore", "-q", path], cwd=repo).returncode == 0

    assert not ignored("cryptobt/state/freeze.json")
    assert ignored("cryptobt/state.placeholder-fees-archive/x")
