"""Local macOS notifications for the Needs you items.

Runs inside the dashboard process (a daemon thread), not the bot, so it can still say "the bot
isn't responding" when the bot is dead or the Mac slept. Every ``INTERVAL`` seconds it reads the
same payload ``/api/paper`` serves and posts each Needs you kind once. A kind that clears and
later comes back is posted again. The kinds already posted are kept in ``paper/alerts.json`` so a
dashboard restart doesn't repeat them. Notifications are local banners via ``osascript``: nothing
leaves the Mac.
"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from cryptobt.dashboard import app

INTERVAL = 60
TITLE = "Crypto Strategy Lab"


def _applescript_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def osascript_notify(title: str, text: str) -> None:
    """Post a macOS notification banner. Failures (not a Mac, no GUI session) are ignored."""
    script = f"display notification {_applescript_string(text)} with title {_applescript_string(title)}"
    try:
        subprocess.run(["osascript", "-e", script], check=False, capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


class Alerter:
    def __init__(self, store, notify: Callable[[str, str], None] = osascript_notify,
                 path: Path | None = None):
        self.store = store
        self.notify = notify
        self.path = Path(path) if path is not None else Path(store.root) / "alerts.json"

    def _load(self) -> set[str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return {str(k) for k in data.get("posted", [])}
        except (OSError, ValueError, AttributeError):
            return set()

    def _save(self, posted: set[str]) -> None:
        from cryptobt.paper.store import _atomic_write
        _atomic_write(self.path, json.dumps({"posted": sorted(posted)}))

    def tick(self, now: dt.datetime | None = None) -> list[str]:
        """Post the new Needs you kinds; returns the kinds posted this time."""
        now = now or dt.datetime.now(dt.timezone.utc)
        _, _, body = app._paper(self.store, now)
        items = [x for x in json.loads(body).get("needs_you") or [] if isinstance(x, dict)]
        current = {str(x.get("kind")): str(x.get("text") or "") for x in items}
        posted = self._load()
        new = [k for k in current if k not in posted]
        for k in new:
            self.notify(TITLE, current[k])
        keep = (posted & set(current)) | set(new)  # cleared kinds can be posted again later
        if keep != posted:
            self._save(keep)
        return new


def run_forever(alerter: Alerter, interval: float = INTERVAL,
                sleep: Callable[[float], None] = time.sleep) -> None:
    while True:
        try:
            alerter.tick()
        except Exception:  # never let a bad snapshot kill the thread
            pass
        sleep(interval)


def start_thread(store, notify: Callable[[str, str], None] = osascript_notify) -> threading.Thread:
    t = threading.Thread(target=run_forever, args=(Alerter(store, notify),),
                         name="needs-you-alerts", daemon=True)
    t.start()
    return t
