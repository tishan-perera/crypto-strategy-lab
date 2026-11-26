import json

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
