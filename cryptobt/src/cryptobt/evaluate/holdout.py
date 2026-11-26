"""Holdout guard: the holdout period opens once, after a clean, hashed freeze."""
from __future__ import annotations

import hashlib
import json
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


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _manifest_hash(manifest: dict) -> str:
    return hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def default_git_info() -> tuple[str, bool]:
    """(HEAD commit, worktree dirty?) for the repository containing this package."""
    cwd = Path(__file__).resolve().parent

    def run(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
        ).stdout

    commit = run("rev-parse", "HEAD").strip()
    dirty = bool(run("status", "--porcelain", "--untracked-files=no").strip())
    return commit, dirty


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

    @property
    def is_open(self) -> bool:
        return self._opened.exists()

    @property
    def rerun_label(self) -> str | None:
        if not self._opened.exists():
            return None
        reruns = json.loads(self._opened.read_text()).get("reruns", [])
        return RERUN_LABEL if reruns else None

    def freeze(self, manifest: dict) -> str:
        commit, dirty = self._git_info()
        if dirty:
            raise DirtyWorktree("refusing to freeze: git worktree has uncommitted changes")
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
            raise HoldoutNotFrozen("no freeze recorded; call freeze() first")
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

    def open(self, rerun_reason: str | None = None) -> Period:
        freeze_sha = self._verify_freeze()
        if not self._opened.exists():
            self._opened.write_text(
                json.dumps(
                    {"opened_at": _now(), "freeze_sha256": freeze_sha, "reruns": []}, indent=2
                )
            )
            return HOLDOUT
        if not rerun_reason:
            raise HoldoutAlreadyOpened(
                "holdout already opened; pass rerun_reason to log a re-run"
            )
        rec = json.loads(self._opened.read_text())
        rec.setdefault("reruns", []).append({"at": _now(), "reason": rerun_reason})
        self._opened.write_text(json.dumps(rec, indent=2))
        return HOLDOUT
