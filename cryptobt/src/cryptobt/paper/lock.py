"""The paper bot's single-instance lock on ``paper/bot.lock``.

``paper run`` holds it for as long as the bot runs; ``paper export`` and ``paper import`` take it
briefly to prove no bot is using the record.
"""
from __future__ import annotations

import fcntl
from pathlib import Path


def take_lock(paper_dir: Path):
    """Non-blocking exclusive lock on ``bot.lock``; the returned file keeps it until it is
    closed (or the process exits). None if another process holds it."""
    paper_dir = Path(paper_dir)
    paper_dir.mkdir(parents=True, exist_ok=True)
    f = open(paper_dir / "bot.lock", "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f
