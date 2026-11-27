"""paper export / paper import: moving the paper record between Macs. Temp dirs only, no network."""
import io
import json
import re
import tarfile
from pathlib import Path

import pytest

from cryptobt import __main__ as cli
from cryptobt.paper import transfer
from cryptobt.paper.lock import take_lock
from cryptobt.paper.store import PaperStore
from cryptobt.paper.transfer import ExportRefused, ImportRefused, export_record, import_record
from tests.test_paper_feed import FakeClock
from tests.test_paper_runner import T0, hm, make_runner, run_until, scaled_bars

COMMIT = "a" * 40


@pytest.fixture(scope="module")
def bars():
    return scaled_bars(101)


def _files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def record(tmp_path, bars):
    """A real paper record: the runner over a midnight rebalance, plus the files export skips."""
    clock = FakeClock(T0)
    runner, _, store = make_runner(tmp_path, bars, clock, store_dir="src/paper")
    run_until(runner, clock, hm(96, 0, 30))
    paper = tmp_path / "src" / "paper"
    key = store.key()
    (paper / "logs" / "run.log").write_text("bot log\n")
    (paper / "logs" / "dashboard.log").write_text("dashboard log\n")
    (paper / "commands" / "done" / "00000000000000000001-abc.json").write_text('{"cmd": "pause"}')
    take_lock(paper).close()  # leaves an unlocked bot.lock, as a stopped bot does
    assert store.load_state()["last_opened"] is not None
    return paper, key


def _export(paper, tmp_path, **kw):
    return export_record(paper, tmp_path / "out" / "rec.tar.gz", commit=kw.get("commit", COMMIT),
                         dirty=kw.get("dirty", False))


def _yes(c):
    return True


def _no(c):
    return False


def _rewrite(archive: Path, out: Path, change) -> Path:
    """Copy an archive, passing each (member, data) through ``change``."""
    with tarfile.open(archive, "r:gz") as src, tarfile.open(out, "w:gz") as dst:
        for m in src.getmembers():
            data = src.extractfile(m).read()
            m, data = change(m, data)
            if m is None:
                continue
            m.size = len(data)
            dst.addfile(m, io.BytesIO(data))
    return out


def test_round_trip_byte_identical(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    manifest = import_record(archive, dest, head_has_commit=_yes)
    src = _files(paper)
    got = _files(dest)
    assert set(got) == set(manifest["files"])
    assert got and all(got[k] == src[k] for k in got)
    assert manifest["format"] == 1
    assert manifest["commit"] == COMMIT and manifest["dirty"] is False
    state = json.loads((paper / "state.json").read_text())
    assert manifest["paper_start"] == state["paper_start"]
    assert manifest["last_processed_bar"] == state["last_opened"]
    assert manifest["exported_at"].endswith("Z")
    assert not list((tmp_path / "new").glob(".paper-import-*"))


def test_export_excludes_key_lock_and_logs(record, tmp_path):
    paper, key = record
    (paper / "dashboard.key.123.abc.tmp").write_text(key)  # a leftover key temp file
    archive = _export(paper, tmp_path)
    with tarfile.open(archive, "r:gz") as tf:
        names = tf.getnames()
        manifest = json.loads(tf.extractfile("MANIFEST.json").read())
        blobs = [tf.extractfile(m).read() for m in tf.getmembers() if m.isfile()]
    rels = set(manifest["files"])
    assert "logs/events.jsonl" in rels and "state.json" in rels
    assert "commands/done/00000000000000000001-abc.json" in rels
    for bad in ("dashboard.key", "bot.lock", "logs/run.log", "logs/dashboard.log"):
        assert bad not in rels
    assert not any("dashboard.key" in n or n.endswith(".log") or "bot.lock" in n for n in names)
    assert not any(key.encode() in b for b in blobs)


def test_export_refuses_while_bot_running(record, tmp_path):
    paper, _ = record
    held = take_lock(paper)
    try:
        with pytest.raises(ExportRefused, match="running"):
            _export(paper, tmp_path)
    finally:
        held.close()
    assert not (tmp_path / "out" / "rec.tar.gz").exists()


def test_export_refuses_with_pending_commands(record, tmp_path):
    paper, _ = record
    (paper / "commands" / "inbox" / "00000000000000000002-def.json").write_text('{"cmd": "stop"}')
    with pytest.raises(ExportRefused, match="pending"):
        _export(paper, tmp_path)
    assert not (tmp_path / "out" / "rec.tar.gz").exists()


def test_export_refuses_without_a_record(tmp_path):
    with pytest.raises(ExportRefused):
        export_record(tmp_path / "nothing", tmp_path / "x.tar.gz", commit=COMMIT, dirty=False)
    assert not (tmp_path / "nothing").exists()


def test_import_refuses_on_checksum_mismatch_writes_nothing(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)

    def flip(m, data):
        if m.name == "paper/state.json":
            data = data.replace(b"paper_start", b"paper_StarT")
        return m, data

    bad = _rewrite(archive, tmp_path / "bad.tar.gz", flip)
    dest = tmp_path / "new" / "paper"
    with pytest.raises(ImportRefused, match="checksum"):
        import_record(bad, dest, head_has_commit=_yes)
    assert not dest.exists()
    assert list((tmp_path / "new").iterdir()) == []


def test_import_refuses_missing_file_and_unsafe_members(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    drop = _rewrite(archive, tmp_path / "drop.tar.gz",
                    lambda m, d: (None, d) if m.name == "paper/logs/events.jsonl" else (m, d))
    with pytest.raises(ImportRefused, match="missing"):
        import_record(drop, dest, head_has_commit=_yes)

    def rename(target):
        def change(m, d):
            if m.name == "paper/logs/events.jsonl":
                m.name = target
            return m, d
        return change

    for i, target in enumerate(("../evil", "/tmp/evil", "paper/../../evil", "paper/extra.txt")):
        bad = _rewrite(archive, tmp_path / f"bad{i}.tar.gz", rename(target))
        with pytest.raises(ImportRefused):
            import_record(bad, dest, head_has_commit=_yes)

    def link(m, d):
        if m.name == "paper/logs/events.jsonl":
            m.type, m.linkname = tarfile.SYMTYPE, "/etc/passwd"
            return m, b""
        return m, d

    with pytest.raises(ImportRefused):
        import_record(_rewrite(archive, tmp_path / "link.tar.gz", link), dest,
                      head_has_commit=_yes)
    assert not dest.exists()
    assert not (tmp_path / "evil").exists()
    assert list((tmp_path / "new").iterdir()) == []


def test_import_refuses_existing_record_without_replace(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    dest.mkdir(parents=True)
    (dest / "state.json").write_text('{"old": true}')
    with pytest.raises(ImportRefused, match="--replace"):
        import_record(archive, dest, head_has_commit=_yes)
    assert _files(dest) == {"state.json": b'{"old": true}'}
    assert sorted(p.name for p in (tmp_path / "new").iterdir()) == ["paper"]


def test_import_replace_backs_up_old_record(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    dest.mkdir(parents=True)
    (dest / "state.json").write_text('{"old": true}')
    (dest / "dashboard.key").write_text("oldkey")
    result = import_record(archive, dest, head_has_commit=_yes, replace=True)
    backups = list((tmp_path / "new").glob("paper.bak-*"))
    assert len(backups) == 1
    old = _files(backups[0])
    assert old.pop("bot.lock", b"") == b""  # the lock this import took
    assert old == {"state.json": b'{"old": true}', "dashboard.key": b"oldkey"}
    assert result["backup"] == str(backups[0])
    assert _files(dest)["state.json"] == (paper / "state.json").read_bytes()
    assert re.fullmatch(r"paper\.bak-\d{8}T\d{6}Z", backups[0].name)


def test_import_into_empty_tree_needs_no_replace(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    (dest / "commands" / "inbox").mkdir(parents=True)  # dirs only, no state.json: not a record
    result = import_record(archive, dest, head_has_commit=_yes)
    assert (dest / "state.json").exists()
    assert (Path(result["backup"]) / "commands" / "inbox").is_dir()  # moved aside, not deleted


def test_import_into_fresh_location_makes_no_backup(record, tmp_path):
    paper, _ = record
    dest = tmp_path / "new" / "paper"
    result = import_record(_export(paper, tmp_path), dest, head_has_commit=_yes)
    assert result["backup"] is None
    assert sorted(p.name for p in (tmp_path / "new").iterdir()) == ["paper"]
    assert not (dest / "bot.lock").exists() and not (dest / "dashboard.key").exists()


def test_import_into_key_only_dir_keeps_key(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    key = PaperStore(dest).key()  # e.g. paper url ran on the new Mac before the import
    result = import_record(archive, dest, head_has_commit=_yes)
    assert (dest / "dashboard.key").read_text() == key
    assert (dest / "dashboard.key").stat().st_mode & 0o777 == 0o600
    assert (dest / "state.json").read_bytes() == (paper / "state.json").read_bytes()
    assert (Path(result["backup"]) / "dashboard.key").read_text() == key


def test_import_into_stale_lock_only_dir_without_replace(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    take_lock(dest).close()  # a stale, unlocked bot.lock and nothing else
    (dest / "logs").mkdir()
    (dest / "logs" / "run.log").write_text("old log\n")
    result = import_record(archive, dest, head_has_commit=_yes)
    assert (dest / "state.json").exists()
    assert not (dest / "bot.lock").exists() and not (dest / "logs" / "run.log").exists()
    assert _files(Path(result["backup"])) == {"bot.lock": b"", "logs/run.log": b"old log\n"}


def test_replace_keeps_destination_key(record, tmp_path):
    paper, key_src = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    dest_store = PaperStore(dest)
    dest_store.save_state({"old": True})
    key = dest_store.key()
    assert key != key_src
    result = import_record(archive, dest, head_has_commit=_yes, replace=True)
    assert (dest / "dashboard.key").read_text() == key
    assert (dest / "dashboard.key").stat().st_mode & 0o777 == 0o600
    assert json.loads((Path(result["backup"]) / "state.json").read_text()) == {"old": True}


def test_failed_swap_puts_old_record_back(record, tmp_path, monkeypatch):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    dest.mkdir(parents=True)
    (dest / "state.json").write_text('{"old": true}')
    real = transfer._rename

    def flaky(src, dst):
        if Path(src).name.startswith(".paper-import-"):
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(transfer, "_rename", flaky)
    with pytest.raises(ImportRefused, match="put back"):
        import_record(archive, dest, head_has_commit=_yes, replace=True)
    assert _files(dest) == {"state.json": b'{"old": true}'}
    assert sorted(p.name for p in (tmp_path / "new").iterdir()) == ["paper"]


def test_failed_rollback_names_backup(record, tmp_path, monkeypatch):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    dest.mkdir(parents=True)
    (dest / "state.json").write_text('{"old": true}')
    real = transfer._rename

    def flaky(src, dst):
        if Path(src).name.startswith(".paper-import-") or ".bak-" in Path(src).name:
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(transfer, "_rename", flaky)
    with pytest.raises(ImportRefused) as e:
        import_record(archive, dest, head_has_commit=_yes, replace=True)
    backups = list((tmp_path / "new").glob("paper.bak-*"))
    assert len(backups) == 1
    assert str(backups[0]) in str(e.value) and "mv '" in str(e.value)
    assert json.loads((backups[0] / "state.json").read_text()) == {"old": True}


def test_import_unpack_oserror_is_refusal(record, tmp_path, monkeypatch):
    paper, _ = record
    archive = _export(paper, tmp_path)

    def boom(a, d):
        raise OSError("name clash")

    monkeypatch.setattr(transfer, "_unpack", boom)
    dest = tmp_path / "new" / "paper"
    with pytest.raises(ImportRefused, match="Nothing was changed"):
        import_record(archive, dest, head_has_commit=_yes)
    assert list((tmp_path / "new").iterdir()) == []


def test_import_refuses_state_missing_runner_keys(record, tmp_path):
    paper, _ = record
    state = json.loads((paper / "state.json").read_text())
    del state["downtime"]
    (paper / "state.json").write_text(json.dumps(state))
    with pytest.raises(ImportRefused, match="downtime"):
        import_record(_export(paper, tmp_path), tmp_path / "new" / "paper", head_has_commit=_yes)
    assert list((tmp_path / "new").iterdir()) == []


def test_export_deletes_archive_if_command_arrives(record, tmp_path, monkeypatch):
    paper, _ = record
    real = transfer._unpack

    def unpack_and_enqueue(a, d):
        PaperStore(paper).enqueue_command("pause")  # the dashboard, mid-export
        return real(a, d)

    monkeypatch.setattr(transfer, "_unpack", unpack_and_enqueue)
    with pytest.raises(ExportRefused, match="during the export"):
        _export(paper, tmp_path)
    assert list((tmp_path / "out").iterdir()) == []


def test_import_refuses_while_bot_running(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    held = take_lock(dest)
    try:
        with pytest.raises(ImportRefused, match="running"):
            import_record(archive, dest, head_has_commit=_yes)
    finally:
        held.close()
    assert _files(dest) == {"bot.lock": b""}
    assert not list((tmp_path / "new").glob("paper.bak-*"))


def test_import_commit_mismatch_needs_flag(record, tmp_path):
    paper, _ = record
    dest = tmp_path / "new" / "paper"
    seen = []
    archive = _export(paper, tmp_path)
    with pytest.raises(ImportRefused, match="--allow-commit-mismatch"):
        import_record(archive, dest, head_has_commit=lambda c: seen.append(c) or False)
    assert seen == [COMMIT]
    assert not dest.exists()
    unknown = export_record(paper, tmp_path / "out" / "u.tar.gz", commit="unknown", dirty=True)
    with pytest.raises(ImportRefused, match="--allow-commit-mismatch"):
        import_record(unknown, dest, head_has_commit=_yes)
    assert not dest.exists()
    manifest = import_record(unknown, dest, head_has_commit=_no, allow_commit_mismatch=True)
    assert manifest["commit"] == "unknown" and manifest["dirty"] is True
    assert (dest / "state.json").exists()


def test_import_never_passes_odd_commit_to_git(record, tmp_path):
    paper, _ = record
    archive = export_record(paper, tmp_path / "o.tar.gz", commit="--output=/tmp/x", dirty=False)
    with pytest.raises(ImportRefused, match="--allow-commit-mismatch"):
        import_record(archive, tmp_path / "new" / "paper",
                      head_has_commit=lambda c: pytest.fail("must not reach git"))


def test_import_refuses_unloadable_state(record, tmp_path):
    paper, _ = record
    state = json.loads((paper / "state.json").read_text())
    state["exchange"]["symbols"] = ["BTCUSDT", "SOLUSDT"]  # not what this code trades
    (paper / "state.json").write_text(json.dumps(state))
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    with pytest.raises(ImportRefused, match="loaded"):
        import_record(archive, dest, head_has_commit=_yes)
    assert not dest.exists()
    assert list((tmp_path / "new").iterdir()) == []


def test_cli_export_import_never_prints_key(record, tmp_path, capsys):
    paper, key = record
    out = tmp_path / "out" / "cli.tar.gz"
    assert cli.main(["paper", "export", "--root", str(paper.parent), "--out", str(out)]) == 0
    text = capsys.readouterr().out
    assert str(out) in text and "paper import" in text
    new_root = tmp_path / "newroot"
    # tmp dirs are not git repos: the commit is "unknown", so import stops without the flag
    assert cli.main(["paper", "import", str(out), "--root", str(new_root)]) == 1
    err = capsys.readouterr()
    assert "--allow-commit-mismatch" in err.out + err.err
    assert not (new_root / "paper").exists()
    assert cli.main(["paper", "import", str(out), "--root", str(new_root),
                     "--allow-commit-mismatch"]) == 0
    text2 = capsys.readouterr().out
    assert "python -m cryptobt paper install" in text2
    assert "launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.cryptobt.paper-bot.plist" in text2
    assert ("launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/"
            "com.cryptobt.paper-dashboard.plist") in text2
    assert text2.rstrip().endswith("python -m cryptobt paper url")
    assert key not in text and key not in text2 and key not in err.out + err.err
    assert not (new_root / "paper" / "dashboard.key").exists()
    assert _files(new_root / "paper")["state.json"] == (paper / "state.json").read_bytes()


def test_cli_export_refusal_is_plain(record, tmp_path, capsys):
    paper, _ = record
    held = take_lock(paper)
    try:
        assert cli.main(["paper", "export", "--root", str(paper.parent),
                         "--out", str(tmp_path / "x.tar.gz")]) == 1
    finally:
        held.close()
    out = capsys.readouterr()
    assert "running" in out.out + out.err
    assert "Traceback" not in out.out + out.err


def test_real_failed_rollback_message_omits_nothing_changed(record, tmp_path, monkeypatch):
    paper, _ = record
    archive = _export(paper, tmp_path)
    dest = tmp_path / "new" / "paper"
    dest.mkdir(parents=True)
    (dest / "state.json").write_text('{"old": true}')
    real = transfer._rename

    def flaky(src, dst):
        if Path(src).name.startswith(".paper-import-") or ".bak-" in Path(src).name:
            raise OSError("disk full")
        return real(src, dst)

    monkeypatch.setattr(transfer, "_rename", flaky)
    with pytest.raises(ImportRefused) as e:
        import_record(archive, dest, head_has_commit=_yes, replace=True)
    assert "Nothing was changed" not in str(e.value)


# --- files and state keys added by paper-ops -------------------------------------------------

def test_export_skips_alert_state_and_temp_files(record, tmp_path):
    paper, _ = record
    (paper / "alerts.json").write_text('{"posted": ["stopped"]}')  # per-Mac notification state
    (paper / "alerts.json.123.abcd1234.tmp").write_text("{}")  # the dashboard mid-write
    (paper / "state.json.9.deadbeef.tmp").write_text("{}")  # a leftover temp write
    archive = _export(paper, tmp_path)
    with tarfile.open(archive, "r:gz") as tf:
        rels = set(json.loads(tf.extractfile("MANIFEST.json").read())["files"])
        names = tf.getnames()
    assert "state.json" in rels and "snapshot.json" in rels
    assert not any(r.startswith("alerts.json") or r.endswith(".tmp") for r in rels)
    assert not any("alerts.json" in n or n.endswith(".tmp") for n in names)


def test_import_refuses_archive_carrying_alert_state(record, tmp_path):
    paper, _ = record
    archive = _export(paper, tmp_path)

    def add_alerts(m, data):
        if m.name != "MANIFEST.json":
            return m, data
        man = json.loads(data)
        man["files"]["alerts.json"] = "0" * 64
        return m, json.dumps(man).encode()

    bad = _rewrite(archive, tmp_path / "bad.tar.gz", add_alerts)
    with pytest.raises(ImportRefused, match="alerts.json"):
        import_record(bad, tmp_path / "new" / "paper", head_has_commit=_yes)
    assert not (tmp_path / "new" / "paper").exists()


def test_record_carries_paper_ops_state_and_older_records_still_import(record, tmp_path):
    """The merged runner writes target_check (setdefault) and code_commit (set at each start).
    Both travel with the record, and a record without them still loads: the runner never
    indexes them before writing them, so they are not in REQUIRED_STATE_KEYS."""
    paper, _ = record
    state = json.loads((paper / "state.json").read_text())
    assert "target_check" in state and "code_commit" in state
    assert not {"target_check", "code_commit"} & set(transfer.REQUIRED_STATE_KEYS)
    assert all(k in state for k in transfer.REQUIRED_STATE_KEYS)
    for k in ("target_check", "code_commit"):
        del state[k]
    (paper / "state.json").write_text(json.dumps(state))
    dest = tmp_path / "new" / "paper"
    import_record(_export(paper, tmp_path), dest, head_has_commit=_yes)
    assert json.loads((dest / "state.json").read_text()) == state
