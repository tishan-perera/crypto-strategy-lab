"""Holdout guard: the holdout period opens once, after a clean, hashed freeze."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from cryptobt.config import HOLDOUT, Period

RERUN_LABEL = "holdout re-run after fix"


class HoldoutAlreadyOpened(Exception):
    pass


class HoldoutNotFrozen(Exception):
    pass


class FreezeTampered(Exception):
    pass


class DirtyWorktree(RuntimeError):
    pass


class GitUnavailable(RuntimeError):
    """git is missing or this package is not inside a git repository."""


class CodeChanged(RuntimeError):
    """HEAD is not the commit recorded at freeze time."""


_DIRTY_HINT = ("state/, reports/ and data_cache/ must be gitignored, run from the cryptobt/ folder")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _manifest_hash(manifest: dict) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def default_git_info() -> tuple[str, bool]:
    """(HEAD commit, worktree dirty?) for the repository containing this package.

    Untracked, non-ignored files count as dirty: they may be code under test that the
    recorded commit does not contain.
    """
    here = Path(__file__).resolve().parent

    def run(cwd: Path, *args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout

    try:
        top = Path(run(here, "rev-parse", "--show-toplevel").strip())
        commit = run(top, "rev-parse", "HEAD").strip()
        dirty = bool(run(top, "status", "--porcelain").strip())
    except (OSError, subprocess.CalledProcessError) as e:
        raise GitUnavailable(f"holdout guard needs a git repository: {e}") from e
    return commit, dirty


def _atomic_write(path: Path, text: str) -> None:
    """Write via a temp file and os.replace so readers never see a partial file."""
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(text)
    os.replace(tmp, path)


def _create_exclusive(path: Path, text: str) -> None:
    """Create `path` with full contents atomically; FileExistsError if it exists."""
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    tmp.write_text(text)
    try:
        os.link(tmp, path)  # fails with FileExistsError if path exists
    finally:
        tmp.unlink(missing_ok=True)


class HoldoutGuard:
    def __init__(
        self,
        state_dir: Path,
        git_info: Callable[[], tuple[str, bool]] | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self._git_info = git_info or default_git_info
        self._freeze = self.state_dir / "freeze.json"
        self._freeze_hash = self.state_dir / "freeze.sha256"
        self._opened = self.state_dir / "holdout_opened.json"

    def git_info(self) -> tuple[str, bool]:
        """(HEAD commit, worktree dirty?) from this guard's git source (injectable in tests)."""
        return self._git_info()

    @property
    def is_open(self) -> bool:
        return self._opened.exists()

    @property
    def is_frozen(self) -> bool:
        return self._freeze.exists()

    @property
    def rerun_label(self) -> str | None:
        if not self._opened.exists():
            return None
        reruns = json.loads(self._opened.read_text()).get("reruns", [])
        return RERUN_LABEL if reruns else None

    def freeze(self, manifest: dict) -> str:
        commit, dirty = self._git_info()
        if dirty:
            raise DirtyWorktree(f"refusing to freeze: git worktree has uncommitted changes ({_DIRTY_HINT})")
        if self._opened.exists():
            raise HoldoutAlreadyOpened("cannot re-freeze after the holdout was opened")
        digest = _manifest_hash(manifest)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._freeze.write_text(
            json.dumps(
                {"manifest": manifest, "commit": commit, "sha256": digest, "frozen_at": _now()},
                sort_keys=True,
                indent=2,
            )
        )
        self._freeze_hash.write_text(_file_hash(self._freeze))
        return digest

    def _verify_freeze(self) -> str:
        if not self._freeze.exists() or not self._freeze_hash.exists():
            raise HoldoutNotFrozen("no freeze recorded; run `python -m cryptobt freeze` first")
        try:
            data = json.loads(self._freeze.read_text())
            stored = data["sha256"]
            recomputed = _manifest_hash(data["manifest"])
        except (ValueError, KeyError, TypeError) as e:
            raise FreezeTampered(f"freeze.json is unreadable: {e}") from e
        if recomputed != stored:
            raise FreezeTampered("freeze.json manifest does not match its recorded sha256")
        if _file_hash(self._freeze) != self._freeze_hash.read_text().strip():
            raise FreezeTampered("freeze.json changed since it was written")
        return stored

    def frozen_manifest(self) -> dict:
        """The manifest recorded at freeze time, after verifying it was not altered."""
        self._verify_freeze()
        return json.loads(self._freeze.read_text())["manifest"]

    def open(self, rerun_reason: str | None = None) -> Period:
        """Open the holdout. The worktree must be clean; the first open also requires
        HEAD to be the frozen commit. A re-run (non-empty reason) may run newer code,
        and its commit is recorded."""
        freeze_sha = self._verify_freeze()
        commit, dirty = self._git_info()
        if dirty:
            raise DirtyWorktree(f"refusing to open the holdout: git worktree has uncommitted changes ({_DIRTY_HINT})")
        frozen_commit = json.loads(self._freeze.read_text()).get("commit")
        if not self._opened.exists() and commit != frozen_commit:
            raise CodeChanged(
                f"refusing to open the holdout: HEAD is {commit} but the freeze recorded {frozen_commit}; "
                "check out the frozen commit")
        first = json.dumps(
            {"opened_at": _now(), "freeze_sha256": freeze_sha, "reruns": []}, indent=2
        )
        if not self._opened.exists():
            try:
                _create_exclusive(self._opened, first)
                return HOLDOUT
            except FileExistsError:
                pass  # lost a race; fall through to the already-opened path
        if rerun_reason is None or not rerun_reason.strip():
            raise HoldoutAlreadyOpened(
                "holdout already opened; pass a non-empty rerun_reason to log a re-run"
            )
        rec = json.loads(self._opened.read_text())
        if rec.get("freeze_sha256") != freeze_sha:
            raise FreezeTampered("freeze changed since the holdout was first opened")
        rec.setdefault("reruns", []).append({"at": _now(), "reason": rerun_reason.strip(), "commit": commit})
        _atomic_write(self._opened, json.dumps(rec, indent=2))
        return HOLDOUT
