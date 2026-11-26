import json
from pathlib import Path

import pytest

from cryptobt.config import HOLDOUT
from cryptobt.evaluate.holdout import (
    FreezeTampered,
    HoldoutAlreadyOpened,
    HoldoutGuard,
    HoldoutNotFrozen,
)


def make_guard(tmp_path, dirty=False, commit="abc123"):
    return HoldoutGuard(tmp_path / "state", git_info=lambda: (commit, dirty))


MANIFEST = {"strategy": "s1", "params": {"a": 1}}


def test_open_requires_freeze(tmp_path):
    g = make_guard(tmp_path)
    assert not g.is_open
    with pytest.raises(HoldoutNotFrozen):
        g.open()


def test_freeze_refuses_dirty_worktree(tmp_path):
    g = make_guard(tmp_path, dirty=True)
    with pytest.raises(RuntimeError):
        g.freeze(MANIFEST)
    assert not (tmp_path / "state" / "freeze.json").exists()


def test_freeze_writes_record(tmp_path):
    g = make_guard(tmp_path)
    digest = g.freeze(MANIFEST)
    data = json.loads((tmp_path / "state" / "freeze.json").read_text())
    assert data["manifest"] == MANIFEST
    assert data["commit"] == "abc123"
    assert data["sha256"] == digest
    assert "frozen_at" in data


def test_open_returns_holdout_and_sets_is_open(tmp_path):
    g = make_guard(tmp_path)
    g.freeze(MANIFEST)
    assert g.open() == HOLDOUT
    assert g.is_open
    assert g.rerun_label is None


def test_second_open_refused(tmp_path):
    g = make_guard(tmp_path)
    g.freeze(MANIFEST)
    g.open()
    with pytest.raises(HoldoutAlreadyOpened):
        g.open()
    # a fresh guard instance on the same state dir also refuses
    with pytest.raises(HoldoutAlreadyOpened):
        make_guard(tmp_path).open()


def test_rerun_with_reason_logged(tmp_path):
    g = make_guard(tmp_path)
    g.freeze(MANIFEST)
    g.open()
    assert g.open(rerun_reason="fixed off-by-one in fills") == HOLDOUT
    rec = json.loads((tmp_path / "state" / "holdout_opened.json").read_text())
    assert len(rec["reruns"]) == 1
    assert rec["reruns"][0]["reason"] == "fixed off-by-one in fills"
    assert "at" in rec["reruns"][0]
    assert rec["freeze_sha256"] == json.loads(
        (tmp_path / "state" / "freeze.json").read_text())["sha256"]
    assert g.rerun_label == "holdout re-run after fix"


def test_open_refused_if_freeze_tampered(tmp_path):
    g = make_guard(tmp_path)
    g.freeze(MANIFEST)
    p = tmp_path / "state" / "freeze.json"
    data = json.loads(p.read_text())
    data["manifest"]["params"]["a"] = 2
    p.write_text(json.dumps(data))
    with pytest.raises(FreezeTampered):
        g.open()
    assert not g.is_open


def test_open_refused_if_freeze_commit_edited(tmp_path):
    g = make_guard(tmp_path)
    g.freeze(MANIFEST)
    p = tmp_path / "state" / "freeze.json"
    data = json.loads(p.read_text())
    data["commit"] = "evil"
    p.write_text(json.dumps(data))
    with pytest.raises(FreezeTampered):
        g.open()


@pytest.mark.parametrize("reason", ["", "   ", "\n\t"])
def test_blank_rerun_reason_refused(tmp_path, reason):
    g = make_guard(tmp_path)
    g.freeze(MANIFEST)
    g.open()
    with pytest.raises(HoldoutAlreadyOpened):
        g.open(rerun_reason=reason)
    assert g.rerun_label is None


def test_freeze_after_open_refused(tmp_path):
    g = make_guard(tmp_path)
    g.freeze(MANIFEST)
    g.open()
    with pytest.raises(HoldoutAlreadyOpened):
        g.freeze({"strategy": "other"})


def test_rerun_after_freeze_edit_raises_tampered(tmp_path):
    g = make_guard(tmp_path)
    g.freeze(MANIFEST)
    g.open()
    # Re-freeze consistently (manifest, hash and file hash all agree) but differently.
    import hashlib
    p = tmp_path / "state" / "freeze.json"
    data = json.loads(p.read_text())
    data["manifest"] = {"strategy": "swapped"}
    data["sha256"] = hashlib.sha256(
        json.dumps(data["manifest"], sort_keys=True).encode()).hexdigest()
    p.write_text(json.dumps(data))
    (tmp_path / "state" / "freeze.sha256").write_text(
        hashlib.sha256(p.read_bytes()).hexdigest())
    with pytest.raises(FreezeTampered):
        g.open(rerun_reason="legit looking reason")


def test_first_open_is_exclusive(tmp_path):
    from cryptobt.evaluate.holdout import _create_exclusive
    f = tmp_path / "x.json"
    _create_exclusive(f, "a")
    with pytest.raises(FileExistsError):
        _create_exclusive(f, "b")
    assert f.read_text() == "a"
    assert not list(tmp_path.glob("*.tmp*"))


def test_default_git_info_outside_repo_raises_runtime_error(monkeypatch):
    import subprocess
    from cryptobt.evaluate import holdout

    def boom(*a, **k):
        raise subprocess.CalledProcessError(128, "git", stderr="not a git repository")

    monkeypatch.setattr(holdout.subprocess, "run", boom)
    with pytest.raises(RuntimeError, match="holdout guard needs a git repository"):
        holdout.default_git_info()


def test_default_git_info_git_missing_raises_runtime_error(monkeypatch):
    from cryptobt.evaluate import holdout

    def missing(*a, **k):
        raise FileNotFoundError("git")

    monkeypatch.setattr(holdout.subprocess, "run", missing)
    with pytest.raises(RuntimeError, match="holdout guard needs a git repository"):
        holdout.default_git_info()


def test_default_git_info_counts_untracked_files(monkeypatch):
    import subprocess
    from cryptobt.evaluate import holdout
    calls = []

    def fake(cmd, **k):
        calls.append(cmd)
        out = {"--show-toplevel": "/repo\n", "HEAD": "deadbeef\n", "--porcelain": "?? new.py\n"}
        key = next(x for x in out if x in cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout=out[key], stderr="")

    monkeypatch.setattr(holdout.subprocess, "run", fake)
    assert holdout.default_git_info() == ("deadbeef", True)
    assert not any("--untracked-files=no" in c for c in calls)


def test_frozen_manifest_returns_verified_manifest(tmp_path):
    from cryptobt.evaluate.holdout import FreezeTampered, HoldoutGuard
    g = HoldoutGuard(tmp_path, git_info=lambda: ("c0ffee", False))
    g.freeze({"a": {"params": {"x": 1}}})
    assert g.frozen_manifest() == {"a": {"params": {"x": 1}}}
    f = tmp_path / "freeze.json"
    f.write_text(f.read_text().replace('"x": 1', '"x": 2'))
    import pytest as _pytest
    with _pytest.raises(FreezeTampered):
        g.frozen_manifest()


# ---- fix round 1: code must still be the frozen code when the holdout opens ----

class _Git:
    def __init__(self, commit="abc123", dirty=False):
        self.commit, self.dirty = commit, dirty

    def __call__(self):
        return self.commit, self.dirty


def test_first_open_refused_on_dirty_worktree(tmp_path):
    from cryptobt.evaluate.holdout import DirtyWorktree
    git = _Git()
    g = HoldoutGuard(tmp_path / "state", git_info=git)
    g.freeze(MANIFEST)
    git.dirty = True
    with pytest.raises(DirtyWorktree):
        g.open()
    assert not g.is_open


def test_first_open_refused_when_commit_changed(tmp_path):
    from cryptobt.evaluate.holdout import CodeChanged
    git = _Git()
    g = HoldoutGuard(tmp_path / "state", git_info=git)
    g.freeze(MANIFEST)
    git.commit = "def456"
    with pytest.raises(CodeChanged, match="abc123"):
        g.open()
    assert not g.is_open


def test_rerun_allows_new_commit_and_records_it(tmp_path):
    git = _Git()
    g = HoldoutGuard(tmp_path / "state", git_info=git)
    g.freeze(MANIFEST)
    g.open()
    git.commit = "fix999"
    g.open(rerun_reason="fixed sizing bug")
    rec = json.loads((tmp_path / "state" / "holdout_opened.json").read_text())
    assert rec["reruns"][-1]["commit"] == "fix999"
    assert rec["reruns"][-1]["reason"] == "fixed sizing bug"


def test_rerun_refused_on_dirty_worktree(tmp_path):
    from cryptobt.evaluate.holdout import DirtyWorktree
    git = _Git()
    g = HoldoutGuard(tmp_path / "state", git_info=git)
    g.freeze(MANIFEST)
    g.open()
    git.dirty = True
    with pytest.raises(DirtyWorktree):
        g.open(rerun_reason="fixed sizing bug")
    rec = json.loads((tmp_path / "state" / "holdout_opened.json").read_text())
    assert rec["reruns"] == []


def test_messages_point_at_cli(tmp_path):
    from cryptobt.evaluate.holdout import DirtyWorktree
    with pytest.raises(HoldoutNotFrozen, match="python -m cryptobt freeze"):
        make_guard(tmp_path).open()
    with pytest.raises(DirtyWorktree, match="must be gitignored"):
        make_guard(tmp_path, dirty=True).freeze(MANIFEST)


def test_is_frozen(tmp_path):
    g = make_guard(tmp_path)
    assert not g.is_frozen
    g.freeze(MANIFEST)
    assert g.is_frozen


def test_default_git_info_failure_is_git_unavailable(monkeypatch):
    import subprocess
    from cryptobt.evaluate import holdout

    def fail(*a, **kw):
        raise subprocess.CalledProcessError(128, "git")

    monkeypatch.setattr(holdout.subprocess, "run", fail)
    with pytest.raises(holdout.GitUnavailable):
        holdout.default_git_info()


# ---------------------------------------------------------------- final review fixes

def test_freeze_history_appended_on_every_freeze(tmp_path):
    """M7: each (re-)freeze before the open appends {frozen_at, sha256, commit}."""
    g = make_guard(tmp_path)
    d1 = g.freeze(MANIFEST)
    d2 = make_guard(tmp_path, commit="def456").freeze({"strategy": "s2"})
    lines = (tmp_path / "state" / "freeze_history.jsonl").read_text().splitlines()
    hist = [json.loads(line) for line in lines]
    assert [h["sha256"] for h in hist] == [d1, d2]
    assert [h["commit"] for h in hist] == ["abc123", "def456"]
    assert all(set(h) == {"frozen_at", "sha256", "commit"} for h in hist)
    # freeze.json holds only the latest freeze, and still verifies
    assert make_guard(tmp_path, commit="def456").frozen_manifest() == {"strategy": "s2"}


def test_freeze_writes_atomically(tmp_path, monkeypatch):
    """M7: freeze.json is written through a temp file and os.replace (no partial file)."""
    import cryptobt.evaluate.holdout as h

    replaced = []
    real = h.os.replace
    monkeypatch.setattr(h.os, "replace", lambda a, b: (replaced.append(Path(b).name), real(a, b)))
    make_guard(tmp_path).freeze(MANIFEST)
    assert "freeze.json" in replaced and "freeze.sha256" in replaced
    assert not list((tmp_path / "state").glob("*.tmp*"))


def test_first_open_refused_when_package_versions_changed(tmp_path, monkeypatch):
    """M4: the versions recorded in the manifest must match at the first open."""
    import cryptobt.evaluate.holdout as h

    monkeypatch.setattr(h, "package_versions", lambda: {"numpy": "1.0", "pandas": "2.0"})
    g = make_guard(tmp_path)
    g.freeze({**MANIFEST, "_packages": {"numpy": "1.0", "pandas": "2.0"}})
    monkeypatch.setattr(h, "package_versions", lambda: {"numpy": "1.1", "pandas": "2.0"})
    with pytest.raises(h.CodeChanged, match="numpy"):
        g.open()
    assert not g.is_open
    monkeypatch.setattr(h, "package_versions", lambda: {"numpy": "1.0", "pandas": "2.0"})
    g.open()
    assert g.is_open


def test_package_versions_lists_the_numeric_stack():
    from cryptobt.evaluate.holdout import TRACKED_PACKAGES, package_versions

    assert set(TRACKED_PACKAGES) == {"numpy", "pandas", "scipy", "statsmodels", "scikit-learn", "torch"}
    v = package_versions()
    assert set(v) == set(TRACKED_PACKAGES)
    assert v["numpy"] and v["pandas"]
