"""Which code is running: the git commit of the checkout this package is imported from."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent


def head_commit(path: Path = _HERE) -> str | None:
    """HEAD of the repository containing ``path``; None without git or outside a repo."""
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, check=True,
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out or None


class CachedHead:
    """``head_commit`` at most once per ``ttl`` seconds (the dashboard polls often)."""

    def __init__(self, ttl: float = 30.0, fn=head_commit, clock=time.monotonic):
        self.ttl, self.fn, self.clock = ttl, fn, clock
        self._at, self._value = None, None

    def __call__(self) -> str | None:
        now = self.clock()
        if self._at is None or now - self._at >= self.ttl:
            self._at, self._value = now, self.fn()
        return self._value
