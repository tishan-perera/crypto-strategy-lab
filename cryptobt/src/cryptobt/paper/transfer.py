"""Move the paper record between Macs: ``paper export`` and ``paper import``.

The archive is a ``.tar.gz`` holding ``MANIFEST.json`` and the record's files under ``paper/``.
The manifest lists every file with its sha256, so import can verify each byte.

Never archived: ``dashboard.key`` (and any leftover key temp file), ``bot.lock``,
``logs/*.log``, ``alerts.json`` (which Needs you notifications this Mac already posted; the new
Mac posts the open ones afresh) and any ``*.tmp`` file (a write in progress). The new Mac makes
its own dashboard key.

Import never leaves a half-written record. It unpacks into a temp directory next to the
destination, verifies every checksum, checks that the saved state loads with this code (the
same restore calls ``PaperRunner.start`` makes, on a throwaway loop with no market data), and
only then renames the temp directory into place. Whatever was at the destination (a record,
which needs ``replace``, or leftovers such as a key, a stale lock or logs) is first renamed to
``<name>.bak-<UTC timestamp>``; nothing is deleted. The destination Mac's own dashboard key is
carried into the new record, so its bookmarked dashboard link keeps working.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
from collections.abc import Callable
from pathlib import Path, PurePosixPath

from cryptobt.paper.lock import take_lock

FORMAT = 1
MANIFEST = "MANIFEST.json"
PREFIX = "paper"
_SHA = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{7,64}")
# top-level state keys PaperRunner.start / run_once index directly (runner.py); the rest of
# the state is filled with setdefault or read with .get, so it may be absent
REQUIRED_STATE_KEYS = (
    "paper_start", "last_opened", "last_closed", "downtime", "loop", "exchange", "symbols",
    "start_capital", "applied_command_ids", "processed_bars", "fills_logged",
    "last_target_logged", "loss_limit_logged", "peak_equity", "max_drawdown", "equity_series",
    "stale_since", "resume_after_flatten", "last_check",
)
_rename = os.rename  # one seam, so tests can make the final rename fail


class ExportRefused(Exception):
    """Export would be unsafe or incomplete; nothing was written."""


class ImportRefused(Exception):
    """Import would be unsafe. By default nothing was changed and the message ends by saying
    so; pass ``nothing_changed=False`` when the message itself says where things are."""

    def __init__(self, message: str, nothing_changed: bool = True):
        if nothing_changed and "Nothing was changed." not in message:
            message = f"{message} Nothing was changed."
        super().__init__(message)


def _utc_stamp() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _utc_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _excluded(rel: PurePosixPath) -> bool:
    """Files that never travel: the dashboard key (and its temp files), the lock, launchd logs,
    the dashboard's per-Mac notification state (and its temp files) and in-progress temp files.
    The dashboard may still run during an export, so its files can appear and vanish."""
    name = rel.name
    if name.startswith("dashboard.key") or name == "bot.lock":
        return True
    if len(rel.parts) == 1 and name.startswith("alerts.json"):
        return True
    if name.endswith(".tmp"):
        return True
    return len(rel.parts) == 2 and rel.parts[0] == "logs" and name.endswith(".log")


def _later(a: str | None, b: str | None) -> str | None:
    """The later of two ISO timestamps (either may be None)."""
    if a is None or b is None:
        return a if b is None else b
    pa = dt.datetime.fromisoformat(a.replace("Z", "+00:00"))
    pb = dt.datetime.fromisoformat(b.replace("Z", "+00:00"))
    return b if pb > pa else a


# --- export ----------------------------------------------------------------


def _collect(paper_dir: Path) -> list[tuple[str, Path]]:
    out = []
    for p in sorted(paper_dir.rglob("*")):
        rel = PurePosixPath(p.relative_to(paper_dir).as_posix())
        if p.is_symlink():
            raise ExportRefused(f"The record holds a symbolic link ({rel}); not exporting it.")
        if not p.is_file() or _excluded(rel):
            continue
        out.append((rel.as_posix(), p))
    return out


def _pending(inbox: Path) -> list[str]:
    return sorted(p.name for p in inbox.iterdir()) if inbox.is_dir() else []


def export_record(paper_dir: Path, out: Path, commit: str, dirty: bool) -> Path:
    """Write the record at ``paper_dir`` to the ``.tar.gz`` at ``out`` and return ``out``.

    Refuses while the bot runs (it holds ``bot.lock``), while ``commands/inbox/`` has pending
    commands, or when there is no record. The archive is written to a temp file and renamed into
    place only after it has been read back and verified."""
    paper_dir, out = Path(paper_dir), Path(out)
    state_path = paper_dir / "state.json"
    if not state_path.is_file():
        raise ExportRefused(f"No paper record at {paper_dir} (no state.json), so nothing to export.")
    if out.exists():
        raise ExportRefused(f"{out} already exists. Choose another file with --out.")
    lock = take_lock(paper_dir)
    if lock is None:
        raise ExportRefused(
            "The paper bot is running (it holds paper/bot.lock). Stop it first: "
            "python -m cryptobt paper uninstall prints the commands. Then export again.")
    try:
        inbox = paper_dir / "commands" / "inbox"
        pending = _pending(inbox)
        if pending:
            raise ExportRefused(
                f"{len(pending)} pending command(s) in commands/inbox/. Start the bot once so "
                "it applies them, stop it, then export again.")
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ExportRefused(f"state.json is not valid JSON: {e}") from None
        if not isinstance(state, dict):
            raise ExportRefused("state.json does not hold a saved state.")
        key_path = paper_dir / "dashboard.key"
        key = key_path.read_bytes().strip() if key_path.is_file() else b""

        blobs: list[tuple[str, bytes, int, float]] = []
        files: dict[str, str] = {}
        for rel, p in _collect(paper_dir):
            data = p.read_bytes()
            if key and key in data:
                raise ExportRefused(f"{rel} contains the dashboard key; not exporting it.")
            st = p.stat()
            blobs.append((rel, data, st.st_mode & 0o777, st.st_mtime))
            files[rel] = hashlib.sha256(data).hexdigest()
        manifest = {
            "format": FORMAT,
            "exported_at": _utc_iso(),
            "commit": str(commit),
            "dirty": bool(dirty),
            "paper_start": state.get("paper_start"),
            "last_processed_bar": _later(state.get("last_closed"), state.get("last_opened")),
            "files": files,
        }

        out.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=out.parent)
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as raw:
                with tarfile.open(fileobj=raw, mode="w:gz") as tf:
                    _add(tf, MANIFEST, json.dumps(manifest, indent=2, sort_keys=True).encode(),
                         0o644, dt.datetime.now(dt.timezone.utc).timestamp())
                    for rel, data, mode, mtime in blobs:
                        _add(tf, f"{PREFIX}/{rel}", data, mode, mtime)
                raw.flush()
                os.fsync(raw.fileno())
            with tempfile.TemporaryDirectory(dir=out.parent, prefix=".verify-") as check:
                try:
                    _unpack(tmp, Path(check))  # read back: every file present and matching
                except (ImportRefused, OSError) as e:
                    raise ExportRefused(f"The new archive failed its own check: {e}") from None
            os.replace(tmp, out)
            if _pending(inbox):  # the dashboard queued a command while we were writing
                out.unlink(missing_ok=True)
                raise ExportRefused(
                    "A command arrived in commands/inbox/ during the export, so the archive was "
                    "deleted. Start the bot once so it applies the command, stop it, then export "
                    "again.")
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
        return out
    finally:
        lock.close()


def _add(tf: tarfile.TarFile, name: str, data: bytes, mode: int, mtime: float) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    info.mtime = int(mtime)
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    tf.addfile(info, io.BytesIO(data))


# --- import ----------------------------------------------------------------


def _safe_rel(name: str) -> PurePosixPath | None:
    """A plain relative path with no ``..``, ``.`` or empty parts; None otherwise."""
    if not name or name.startswith("/") or "\\" in name or "\x00" in name:
        return None
    parts = name.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return PurePosixPath(*parts)


def _read_manifest(tf: tarfile.TarFile, members: list[tarfile.TarInfo]) -> dict:
    found = [m for m in members if m.name == MANIFEST]
    if len(found) != 1 or not found[0].isfile():
        raise ImportRefused("The archive has no MANIFEST.json, so it is not a paper export.")
    try:
        manifest = json.loads(tf.extractfile(found[0]).read().decode("utf-8"))
    except ValueError as e:
        raise ImportRefused(f"MANIFEST.json is not valid JSON: {e}") from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise ImportRefused(f"Unknown archive format (expected format {FORMAT}).")
    files = manifest.get("files")
    if not isinstance(files, dict) or "state.json" not in files:
        raise ImportRefused("The manifest lists no state.json, so there is no record to import.")
    for rel, sha in files.items():
        p = _safe_rel(rel) if isinstance(rel, str) else None
        if p is None:
            raise ImportRefused(f"The manifest lists an unsafe path: {rel!r}.")
        if _excluded(p):
            raise ImportRefused(f"The archive carries {rel}, which never travels between Macs.")
        if not isinstance(sha, str) or not _SHA.fullmatch(sha):
            raise ImportRefused(f"The manifest has a bad checksum for {rel}.")
    return manifest


def _unpack(archive: Path, dest: Path) -> dict:
    """Verify ``archive`` and write its record files into the empty directory ``dest``.
    Returns the manifest. Raises ImportRefused on anything unexpected."""
    try:
        tf = tarfile.open(archive, "r:gz")
    except (OSError, tarfile.TarError) as e:
        raise ImportRefused(f"Can't read {archive}: {e}") from None
    with tf:
        try:
            members = tf.getmembers()
        except (OSError, tarfile.TarError, EOFError) as e:
            raise ImportRefused(f"The archive is damaged: {e}") from None
        manifest = _read_manifest(tf, members)
        files: dict[str, str] = manifest["files"]
        seen: set[str] = set()
        for m in members:
            if m.name == MANIFEST:
                continue
            rel = m.name[len(PREFIX) + 1:] if m.name.startswith(PREFIX + "/") else None
            if rel is None or _safe_rel(rel) is None or rel not in files:
                raise ImportRefused(f"The archive holds {m.name!r}, which is not in the manifest.")
            if not m.isfile():  # symlinks, hardlinks, directories, devices
                raise ImportRefused(f"{m.name!r} is not a regular file.")
            if rel in seen:
                raise ImportRefused(f"{m.name!r} appears twice in the archive.")
            seen.add(rel)
            try:
                data = tf.extractfile(m).read()
            except (OSError, tarfile.TarError, EOFError) as e:
                raise ImportRefused(f"The archive is damaged at {m.name}: {e}") from None
            if hashlib.sha256(data).hexdigest() != files[rel]:
                raise ImportRefused(f"checksum mismatch for {rel}: the archive is damaged or "
                                    "was changed after export.")
            target = dest.joinpath(*_safe_rel(rel).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                         (m.mode & 0o777) | 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        missing = sorted(set(files) - seen)
        if missing:
            raise ImportRefused(f"{len(missing)} file(s) in the manifest are missing from the "
                                f"archive: {', '.join(missing[:5])}.")
    return manifest


class _NoMarketData:
    """Stands in for the Coinbase client during the import check: any call is a bug."""

    def __getattr__(self, name):
        raise RuntimeError(f"no market data during an import check (called {name})")


def _dry_run_restore(state_path: Path) -> None:
    """Load the saved state exactly as ``PaperRunner.start`` restores it, on a throwaway loop.
    Never runs the strategy and never fetches market data."""
    from cryptobt.bot.exchange import SimulatedExchange
    from cryptobt.bot.loop import BotLoop
    from cryptobt.config import PAPER_PRODUCTS
    from cryptobt.paper.feed import LiveFeed

    try:
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict):
            raise ValueError("state.json does not hold a saved state")
        missing = [k for k in REQUIRED_STATE_KEYS if k not in saved]
        if missing:
            raise ValueError(f"state.json lacks {', '.join(missing)}")
        feed = LiveFeed(_NoMarketData(), PAPER_PRODUCTS)
        symbols = list(feed.symbols)
        if symbols != list(PAPER_PRODUCTS):  # as PaperRunner.start checks the feed
            raise ValueError(f"feed symbols {symbols} differ from PAPER_PRODUCTS "
                             f"{list(PAPER_PRODUCTS)}")
        if list(saved["symbols"]) != symbols:
            raise ValueError(f"saved symbols {saved['symbols']} differ from PAPER_PRODUCTS "
                             f"{symbols}")
        exchange = SimulatedExchange.from_state(saved["exchange"], symbols=symbols)
        loop = BotLoop(None, feed, exchange)
        loop.restore(saved["loop"])
        feed.restore_funding_state(saved.get("funding_state"))
    except Exception as e:
        raise ImportRefused(f"The saved state can't be loaded by this code ({type(e).__name__}: "
                            f"{e}). Update this clone to the code the record was made with.") from None


def _carry_key(src_dir: Path, dest_dir: Path) -> None:
    """Copy this Mac's dashboard key into the new record (same bytes, mode 0600), so the
    bookmarked dashboard link keeps working. A symlinked or missing key is not carried."""
    key = src_dir / "dashboard.key"
    if key.is_symlink() or not key.is_file():
        return
    data = key.read_bytes()
    fd = os.open(dest_dir / "dashboard.key", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600)
    with os.fdopen(fd, "wb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def import_record(archive: Path, paper_dir: Path, head_has_commit: Callable[[str], bool],
                  replace: bool = False, allow_commit_mismatch: bool = False) -> dict:
    """Restore the record in ``archive`` to ``paper_dir`` and return its manifest, plus a
    ``backup`` key: the path the old directory was renamed to, or None.

    A record exists when ``paper_dir/state.json`` exists; then ``replace`` is needed. Whatever
    was at ``paper_dir`` before (a record, or leftovers such as a key, a stale lock or logs) is
    renamed to ``<name>.bak-<UTC>``, never deleted. This Mac's ``dashboard.key`` is carried into
    the new record. The bot lock is held for the whole import.

    Refuses (leaving ``paper_dir`` untouched) on a checksum mismatch, a missing or unexpected
    file, a state this code can't load, a running bot, an existing record without ``replace``,
    or a commit that isn't an ancestor of HEAD without ``allow_commit_mismatch``."""
    archive, paper_dir = Path(archive), Path(paper_dir)
    if not archive.is_file():
        raise ImportRefused(f"{archive} does not exist.")
    if paper_dir.is_symlink() or (paper_dir.exists() and not paper_dir.is_dir()):
        raise ImportRefused(f"{paper_dir} is not a plain directory (a link or a file). Move it "
                            "aside by hand, then import again. Nothing was changed.")
    parent = paper_dir.parent
    parent.mkdir(parents=True, exist_ok=True)
    existed = paper_dir.exists()
    created_lock = not (paper_dir / "bot.lock").exists()
    # held throughout: a paper run starting mid-import finds the lock taken and exits
    lock = take_lock(paper_dir)
    if lock is None:
        raise ImportRefused("A paper bot is running here (it holds paper/bot.lock). Stop it "
                            "first: python -m cryptobt paper uninstall prints the commands.")
    tmp = None
    done = False
    try:
        if (paper_dir / "state.json").exists() and not replace:
            raise ImportRefused(f"A paper record already exists at {paper_dir}. To keep it as a "
                                "backup and import over it, run the import again with --replace.")
        try:
            tmp = Path(tempfile.mkdtemp(prefix=f".{paper_dir.name}-import-", dir=parent))
            manifest = _unpack(archive, tmp)
        except OSError as e:
            raise ImportRefused(f"Couldn't unpack the archive ({e}). Nothing was changed.") from None
        _dry_run_restore(tmp / "state.json")

        commit = manifest.get("commit")
        ok = (isinstance(commit, str) and _COMMIT.fullmatch(commit) is not None
              and head_has_commit(commit))
        if not ok and not allow_commit_mismatch:
            raise ImportRefused(
                f"The record was exported from commit {commit!r}, which this clone's HEAD does "
                "not contain. The code may differ from the code that made the record. Fix it by "
                "pulling that commit (git pull), or, if you are sure, run the import again with "
                "--allow-commit-mismatch.")
        try:
            _carry_key(paper_dir, tmp)
        except OSError as e:
            raise ImportRefused(f"Couldn't copy this Mac's dashboard key ({e}). "
                                "Nothing was changed.") from None

        backup = None
        leftovers = [p for p in paper_dir.rglob("*")
                     if not (p.is_dir() and not p.is_symlink())]
        ours_only = (not existed and created_lock
                     and leftovers == [paper_dir / "bot.lock"])
        if ours_only:
            # the directory and its empty bot.lock are the ones this import just made
            (paper_dir / "bot.lock").unlink()
            paper_dir.rmdir()
        else:
            backup = parent / f"{paper_dir.name}.bak-{_utc_stamp()}"
            if backup.exists() or backup.is_symlink():
                raise ImportRefused(f"{backup} already exists; wait a second and try again. "
                                    "Nothing was changed.")
            _rename(paper_dir, backup)
        try:
            _rename(tmp, paper_dir)
        except OSError as e:
            if backup is None:
                raise ImportRefused(f"Couldn't move the new record into place ({e}). "
                                    "Nothing was changed.") from None
            try:
                _rename(backup, paper_dir)  # put the old directory back
            except OSError as e2:
                raise ImportRefused(
                    f"Couldn't move the new record into place ({e}), and couldn't put the old "
                    f"directory back ({e2}). Nothing was deleted: the old directory is at "
                    f"{backup}. To recover by hand, run in Terminal: "
                    f"mv '{backup}' '{paper_dir}'  (first move aside anything now at "
                    f"{paper_dir}). Then import again.", nothing_changed=False) from None
            raise ImportRefused(f"Couldn't move the new record into place ({e}). The old "
                                "directory was put back. Nothing was changed.") from None
        tmp = None
        done = True
        return {**manifest, "backup": None if backup is None else str(backup)}
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)  # our own temp dir, never a record
        if not done and created_lock:
            # a refused import leaves no trace: remove the lock file (and directory) it made
            try:
                (paper_dir / "bot.lock").unlink()
                if not existed:
                    paper_dir.rmdir()
            except OSError:
                pass
        lock.close()
