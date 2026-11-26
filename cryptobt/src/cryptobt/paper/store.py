"""Files shared by the paper bot and the local dashboard (separate processes).

Whole-file writes go temp file -> fsync -> ``os.replace`` in the same directory, and commands
are created the same way, so a reader never sees a half-written file.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import math
import os
import secrets
import time
import uuid
from pathlib import Path

import pandas as pd

EVENT_KINDS = frozenset(
    {"check", "fill", "target", "downtime", "command", "loss_limit", "stale", "start", "stop"}
)
COMMANDS = ("pause", "resume", "flatten", "stop")
BAR_COLS = ["open", "high", "low", "close", "volume", "stale"]


def _atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    """Temp file in the same directory, fsync, then os.replace. The old file survives a crash."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _clean(v):
    """JSON-safe copy: timestamps -> ISO strings, NaN/inf -> None, numpy scalars -> python."""
    if isinstance(v, dict):
        return {str(k): _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if v is pd.NaT:
        return None
    if isinstance(v, (pd.Timestamp, dt.datetime, dt.date)):
        return v.isoformat()
    if hasattr(v, "item") and not isinstance(v, (str, bytes)):  # numpy scalar
        v = v.item()
    if isinstance(v, float) and not math.isfinite(v):
        return None
    return v


def _dumps(obj) -> str:
    return json.dumps(_clean(obj), sort_keys=True, allow_nan=False)


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class PaperStore:
    def __init__(self, root: Path = Path("cryptobt/paper")):
        self.root = Path(root)
        self._state = self.root / "state.json"
        self._snapshot = self.root / "snapshot.json"
        self._events = self.root / "logs" / "events.jsonl"
        self._bars = self.root / "bars"
        self._inbox = self.root / "commands" / "inbox"
        self._done = self.root / "commands" / "done"
        self._key = self.root / "dashboard.key"
        for d in (self._bars, self._inbox, self._done, self._events.parent):
            d.mkdir(parents=True, exist_ok=True)

    # -- state and snapshot -------------------------------------------------
    def _read_json(self, path: Path) -> dict | None:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def save_state(self, d: dict) -> None:
        _atomic_write(self._state, _dumps(d))

    def load_state(self) -> dict | None:
        return self._read_json(self._state)

    def write_snapshot(self, d: dict) -> None:
        _atomic_write(self._snapshot, _dumps(d))

    def read_snapshot(self) -> dict | None:
        return self._read_json(self._snapshot)

    # -- events -------------------------------------------------------------
    def append_event(self, kind: str, **fields) -> None:
        if kind not in EVENT_KINDS:
            raise ValueError(f"unknown event kind {kind!r}; allowed: {sorted(EVENT_KINDS)}")
        line = _dumps({**fields, "ts": _now_iso(), "kind": kind}) + "\n"
        self._events.parent.mkdir(parents=True, exist_ok=True)
        with self._events.open("ab+") as f:
            if f.seek(0, os.SEEK_END):
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":  # torn line from a crash: don't let it swallow this event
                    line = "\n" + line
            f.write(line.encode("utf-8"))  # one write call (append mode: lands at the end)
            f.flush()
            os.fsync(f.fileno())

    def events(self, limit: int | None = None) -> list[dict]:
        try:
            lines = self._events.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return []
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                continue  # a torn final line from a crash
        return out if limit is None else (out[-limit:] if limit > 0 else [])

    # -- bars ---------------------------------------------------------------
    def _bars_path(self, symbol: str) -> Path:
        if not symbol or "/" in symbol or "\\" in symbol or symbol.startswith("."):
            raise ValueError(f"bad symbol {symbol!r}")
        return self._bars / f"{symbol}.csv"

    @staticmethod
    def _empty_bars() -> pd.DataFrame:
        df = pd.DataFrame({c: pd.Series(dtype=float) for c in BAR_COLS[:-1]})
        df["stale"] = pd.Series(dtype=bool)
        df.index = pd.DatetimeIndex([], tz="UTC")
        return df

    def bars(self, symbol: str) -> pd.DataFrame:
        path = self._bars_path(symbol)
        if not path.exists() or path.stat().st_size == 0:
            return self._empty_bars()
        df = pd.read_csv(path, index_col=0)
        if df.empty:
            return self._empty_bars()
        df.index = pd.DatetimeIndex(pd.to_datetime(df.index, utc=True))
        df.index.name = None
        df["stale"] = df["stale"].astype(str).str.lower().eq("true")
        return df[BAR_COLS].sort_index()

    def append_bars(self, symbol: str, df: pd.DataFrame) -> None:
        """Merge rows by index; later rows replace earlier ones, so a retry is idempotent."""
        new = df[BAR_COLS].copy()
        new.index = pd.DatetimeIndex(pd.to_datetime(new.index, utc=True))
        old = self.bars(symbol)
        merged = pd.concat([old, new]) if len(old) else new
        merged = merged[~merged.index.duplicated(keep="last")].sort_index()
        buf = io.StringIO()
        merged.to_csv(buf, index_label="ts")
        _atomic_write(self._bars_path(symbol), buf.getvalue())

    # -- commands -----------------------------------------------------------
    def enqueue_command(self, cmd: str) -> str:
        if cmd not in COMMANDS:
            raise ValueError(f"unknown command {cmd!r}; allowed: {list(COMMANDS)}")
        cid = uuid.uuid4().hex
        name = f"{time.time_ns():020d}-{cid}.json"
        _atomic_write(self._inbox / name, _dumps({"id": cid, "cmd": cmd, "ts": _now_iso()}))
        return cid

    def _bad(self, f: Path) -> None:
        try:
            os.replace(f, self._done / (f.name + ".bad"))
        except FileNotFoundError:
            pass

    def pending_commands(self) -> list[dict]:
        """Inbox commands in filename order. Nothing is moved: the runner applies a command,
        saves its id in state, and only then calls ack_command. Malformed files go to done/
        with a .bad suffix. OSError propagates so the next poll retries."""
        self._done.mkdir(parents=True, exist_ok=True)
        out = []
        for f in sorted(p for p in self._inbox.iterdir() if p.suffix == ".json"):
            try:
                raw = f.read_bytes()
            except FileNotFoundError:
                continue  # acked or moved while we were listing
            try:
                cmd = json.loads(raw.decode("utf-8"))  # UnicodeDecodeError is a ValueError
                if not isinstance(cmd, dict) or cmd.get("cmd") not in COMMANDS or "id" not in cmd:
                    raise ValueError("not a command")
            except ValueError:  # includes JSONDecodeError
                self._bad(f)
                continue
            out.append(cmd)
        return out

    def ack_command(self, id: str) -> None:
        """Move that command's file to done/. Already gone: nothing happens."""
        if not id.isalnum():
            return
        for f in self._inbox.glob(f"*-{id}.json"):
            try:
                os.replace(f, self._done / f.name)
            except FileNotFoundError:
                pass

    # -- dashboard key ------------------------------------------------------
    def key(self) -> str:
        if not self._key.exists():
            tmp = self._key.with_name(f"{self._key.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
            try:
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                try:
                    os.fchmod(fd, 0o600)
                except BaseException:
                    os.close(fd)
                    raise
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(secrets.token_urlsafe(32))
                    f.flush()
                    os.fsync(f.fileno())
                try:
                    os.link(tmp, self._key)  # never overwrites a key another process just made
                except FileExistsError:
                    pass
            finally:
                tmp.unlink(missing_ok=True)
        os.chmod(self._key, 0o600)
        return self._key.read_text(encoding="utf-8").strip()
