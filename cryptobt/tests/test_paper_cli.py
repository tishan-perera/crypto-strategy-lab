"""CLI wiring and launchd helpers for paper trading. No sockets, no launchctl, no network."""
import plistlib
import subprocess
from pathlib import Path

import pytest

from cryptobt import __main__ as cli
from cryptobt.paper import launchd
from cryptobt.paper.store import PaperStore

ROOT = Path("/opt/repo/cryptobt")
PY = Path("/opt/repo/.venv/bin/python")


def _plist(cmd="run"):
    label = launchd.LABELS[cmd]
    return plistlib.loads(launchd.plist(label, launchd.program_args(PY, ROOT, cmd), ROOT,
                                        ROOT / "paper" / "logs" / f"{cmd}.log").encode())


def test_plist_restarts_only_on_crash():
    d = _plist()
    assert d["RunAtLoad"] is True
    assert d["KeepAlive"] == {"SuccessfulExit": False}
    assert d["ThrottleInterval"] == 30
    assert d["Label"] == "com.cryptobt.paper-bot"
    assert _plist("dashboard")["Label"] == "com.cryptobt.paper-dashboard"


def test_plist_paths_absolute_and_no_secrets(tmp_path):
    store = PaperStore(tmp_path / "paper")
    key = store.key()
    for label, text in launchd.agents(PY, tmp_path):
        d = plistlib.loads(text.encode())
        assert key not in text and "EnvironmentVariables" not in d
        assert Path(d["ProgramArguments"][0]).is_absolute()
        assert d["ProgramArguments"][1:4] == ["-m", "cryptobt", "paper"]
        assert Path(d["ProgramArguments"][-1]).is_absolute()
        assert d["ProgramArguments"][-2] == "--root"
        assert Path(d["WorkingDirectory"]).is_absolute()
        for k in ("StandardOutPath", "StandardErrorPath"):
            p = Path(d[k])
            assert p.is_absolute() and p.parent == tmp_path / "paper" / "logs"


def test_plist_has_no_literal_url_in_source():
    src = Path(launchd.__file__).read_text()
    assert "http://" not in src and "https://" not in src
    assert "<!DOCTYPE plist" in launchd.plist("x", ["a"], "/w", "/l")  # plistlib wrote it


def test_install_prints_not_runs_launchctl(tmp_path, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("must not run a subprocess")
    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    agents = tmp_path / "LaunchAgents"
    assert cli.main(["paper", "install", "--root", str(tmp_path), "--agents-dir", str(agents)]) == 0
    out = capsys.readouterr().out
    for label in launchd.LABELS.values():
        f = agents / f"{label}.plist"
        assert f.exists()
        assert f"launchctl bootstrap gui/$(id -u) {f}" in out
    assert "Overwrote" not in out
    assert cli.main(["paper", "install", "--root", str(tmp_path), "--agents-dir", str(agents)]) == 0
    assert "Overwrote" in capsys.readouterr().out


def test_uninstall_prints_and_deletes_nothing(tmp_path, capsys):
    agents = tmp_path / "LaunchAgents"
    cli.main(["paper", "install", "--root", str(tmp_path), "--agents-dir", str(agents)])
    capsys.readouterr()
    assert cli.main(["paper", "uninstall", "--agents-dir", str(agents)]) == 0
    out = capsys.readouterr().out
    for label in launchd.LABELS.values():
        assert f"launchctl bootout gui/$(id -u)/{label}" in out
        assert f"rm {agents / (label + '.plist')}" in out
        assert (agents / f"{label}.plist").exists()


def test_paper_subcommands_wired():
    ap = cli._parser()
    for cmd in ("run", "start", "dashboard", "url", "status", "install", "uninstall"):
        assert ap.parse_args(["paper", cmd]).paper_cmd == cmd
    assert ap.parse_args(["paper", "dashboard", "--port", "9000"]).port == 9000


def test_status_without_state_is_clean_message(tmp_path, capsys):
    assert cli.main(["paper", "status", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "The paper bot hasn't run yet. Start it with: python -m cryptobt paper run" in out


def test_status_summary(tmp_path, capsys):
    PaperStore(tmp_path / "paper").write_snapshot({
        "status": "running", "equity": 5012.5, "day_n": 3, "last_check": "2026-11-26T10:15:00+00:00",
        "needs_you": [{"kind": "stale", "text": "Data stale for 70 minutes"}]})
    assert cli.main(["paper", "status", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "needs you: 1 item(s)" in out
    assert "running" in out and "5,012.50" in out and "day 3" in out
    assert "2026-11-26T10:15:00" in out and "Data stale for 70 minutes" in out


def test_start_clears_stop_and_prints_kickstart(tmp_path, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("must not run a subprocess")
    monkeypatch.setattr(subprocess, "run", boom)
    store = PaperStore(tmp_path / "paper")
    store.save_state({"version": 1, "stopped": True, "processed_bars": 7})
    agents = tmp_path / "LaunchAgents"
    agents.mkdir()
    (agents / "com.cryptobt.paper-bot.plist").write_text("x")
    assert cli.main(["paper", "start", "--root", str(tmp_path), "--agents-dir", str(agents)]) == 0
    st = store.load_state()
    assert st["stopped"] is False and st["processed_bars"] == 7
    assert "launchctl kickstart -k gui/$(id -u)/com.cryptobt.paper-bot" in capsys.readouterr().out
    assert [(e["kind"], e["cmd"], e["source"]) for e in store.events()] == [("command", "start", "cli")]


def test_start_without_agent_says_run_in_terminal(tmp_path, capsys):
    PaperStore(tmp_path / "paper").save_state({"version": 1, "stopped": True})
    assert cli.main(["paper", "start", "--root", str(tmp_path),
                     "--agents-dir", str(tmp_path / "none")]) == 0
    out = capsys.readouterr().out
    assert "kickstart" not in out and "python -m cryptobt paper run" in out


class FakeRunner:
    calls = []

    def __init__(self, stopped):
        self.stopped = stopped

    def start(self, clear_stop=False):
        FakeRunner.calls.append(("start", clear_stop))
        return 0 if self.stopped and not clear_stop else None

    def run_forever(self):
        FakeRunner.calls.append(("run_forever",))
        return 0


@pytest.mark.parametrize("stopped,expect", [(True, [("start", False)]),
                                            (False, [("start", False), ("run_forever",)])])
def test_run_respects_stopped_state(tmp_path, monkeypatch, stopped, expect):
    FakeRunner.calls = []
    monkeypatch.setattr(cli, "_build_runner", lambda root: FakeRunner(stopped))
    assert cli.main(["paper", "run", "--root", str(tmp_path)]) == 0
    assert FakeRunner.calls == expect


def _dash(tmp_path, monkeypatch, capsys, tty):
    import sys

    from cryptobt.dashboard import server
    seen = {}
    monkeypatch.setattr(server, "serve", lambda **kw: seen.update(kw))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: tty, raising=False)
    assert cli.main(["paper", "dashboard", "--port", "9123", "--root", str(tmp_path)]) == 0
    assert seen["port"] == 9123
    return capsys.readouterr().out, PaperStore(tmp_path / "paper").key()


def test_dashboard_prints_url_with_key_on_tty(tmp_path, monkeypatch, capsys):
    out, key = _dash(tmp_path, monkeypatch, capsys, True)
    assert f"http://127.0.0.1:9123/?key={key}" in out


def test_dashboard_no_key_when_not_tty(tmp_path, monkeypatch, capsys):
    out, key = _dash(tmp_path, monkeypatch, capsys, False)
    assert key not in out and "?key=" not in out
    assert "Dashboard running on 127.0.0.1:9123. Get the link with: python -m cryptobt paper url" in out


def test_url_command_prints_key(tmp_path, capsys):
    assert cli.main(["paper", "url", "--root", str(tmp_path)]) == 0
    key = PaperStore(tmp_path / "paper").key()
    assert f"http://127.0.0.1:8791/?key={key}" in capsys.readouterr().out


def test_install_creates_private_logs_dir(tmp_path):
    logs = tmp_path / "paper" / "logs"
    logs.mkdir(parents=True, mode=0o755)  # pre-existing and too open
    cli.main(["paper", "install", "--root", str(tmp_path), "--agents-dir", str(tmp_path / "a")])
    assert logs.stat().st_mode & 0o777 == 0o700


def test_second_lock_attempt_fails_then_succeeds_after_release(tmp_path):
    first = cli._take_lock(tmp_path)
    assert first is not None
    assert cli._take_lock(tmp_path) is None
    first.close()
    again = cli._take_lock(tmp_path)
    assert again is not None
    again.close()


def test_run_exits_zero_when_lock_held(tmp_path, monkeypatch, capsys):
    held = cli._take_lock(tmp_path / "paper")
    monkeypatch.setattr(cli, "_build_runner", lambda root: pytest.fail("must not build a runner"))
    assert cli.main(["paper", "run", "--root", str(tmp_path)]) == 0
    assert "Another paper bot is already running" in capsys.readouterr().out
    held.close()


def test_start_when_not_stopped_writes_nothing(tmp_path, capsys):
    store = PaperStore(tmp_path / "paper")
    store.save_state({"version": 1, "stopped": False})
    assert cli.main(["paper", "start", "--root", str(tmp_path),
                     "--agents-dir", str(tmp_path / "none")]) == 0
    assert "The bot isn't stopped." in capsys.readouterr().out
    assert store.events() == []


def test_start_with_no_saved_state(tmp_path, capsys):
    store = PaperStore(tmp_path / "paper")
    assert cli.main(["paper", "start", "--root", str(tmp_path),
                     "--agents-dir", str(tmp_path / "none")]) == 0
    assert store.load_state() is None and store.events() == []
    assert "nothing to clear" in capsys.readouterr().out


def test_dashboard_cannot_enqueue_start(tmp_path):
    with pytest.raises(ValueError):
        PaperStore(tmp_path / "paper").enqueue_command("start")


def test_export_next_steps_use_venv_python_and_full_path(tmp_path, monkeypatch, capsys):
    import types

    from cryptobt.paper import transfer

    out = tmp_path / "cryptobt-paper-X.tar.gz"
    monkeypatch.setattr(transfer, "export_record", lambda *a, **k: out)
    monkeypatch.setattr(cli, "_git_commit", lambda root: ("a" * 40, False))
    assert cli._paper_export(types.SimpleNamespace(out=out), tmp_path) == 0
    text = capsys.readouterr().out
    assert "cd <repo>/cryptobt" in text
    assert "../.venv/bin/python -m cryptobt paper import <full path to the copied file>" in text
    assert "full path to the file after you copy it," in text
    assert "for example ~/Downloads/cryptobt-paper-X.tar.gz" in text


def test_import_next_steps_use_venv_python(tmp_path, monkeypatch, capsys):
    import types

    from cryptobt.paper import transfer

    monkeypatch.setattr(transfer, "import_record", lambda *a, **k: {"files": {}, "commit": "c"})
    args = types.SimpleNamespace(file=tmp_path / "f.tar.gz", replace=False, allow_commit_mismatch=False)
    assert cli._paper_import(args, tmp_path) == 0
    text = capsys.readouterr().out
    assert "from the cryptobt/ folder" in text
    assert "  ../.venv/bin/python -m cryptobt paper install" in text
    assert "  ../.venv/bin/python -m cryptobt paper url" in text
    assert "  python -m cryptobt" not in text


def test_failed_rollback_refusal_does_not_claim_nothing_changed(tmp_path, monkeypatch, capsys):
    import types

    from cryptobt.paper import transfer

    def boom(*a, **k):
        raise transfer.ImportRefused("Couldn't move it. The old directory is at /x/paper.bak-1.",
                                     nothing_changed=False)

    monkeypatch.setattr(transfer, "import_record", boom)
    args = types.SimpleNamespace(file=tmp_path / "f.tar.gz", replace=True, allow_commit_mismatch=False)
    assert cli._paper_import(args, tmp_path) == 1
    err = capsys.readouterr().err
    assert "paper.bak-1" in err and "Nothing was changed" not in err


def test_pre_change_refusals_say_nothing_was_changed(tmp_path, capsys):
    import types

    args = types.SimpleNamespace(file=tmp_path / "missing.tar.gz", replace=False, allow_commit_mismatch=False)
    assert cli._paper_import(args, tmp_path) == 1
    err = capsys.readouterr().err
    assert err.count("Nothing was changed.") == 1


# --- the dashboard opens reliably ------------------------------------------------------------

def test_dashboard_port_in_use_exits_cleanly(tmp_path, monkeypatch, capsys):
    import errno
    import sys

    from cryptobt.dashboard import server

    def busy(**kw):
        raise OSError(errno.EADDRINUSE, "Address already in use")

    monkeypatch.setattr(server, "serve", busy)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    assert cli.main(["paper", "dashboard", "--port", "9123", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    key = PaperStore(tmp_path / "paper").key()
    assert "already running" in out
    assert f"http://127.0.0.1:9123/?key={key}" in out
    assert "Traceback" not in out


def test_dashboard_port_in_use_no_key_when_not_tty(tmp_path, monkeypatch, capsys):
    import errno
    import sys

    from cryptobt.dashboard import server
    monkeypatch.setattr(server, "serve",
                        lambda **kw: (_ for _ in ()).throw(OSError(errno.EADDRINUSE, "busy")))
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False, raising=False)
    assert cli.main(["paper", "dashboard", "--root", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "already running" in out and "?key=" not in out


def test_dashboard_other_oserror_still_raises(tmp_path, monkeypatch):
    from cryptobt.dashboard import server
    monkeypatch.setattr(server, "serve",
                        lambda **kw: (_ for _ in ()).throw(OSError(13, "Permission denied")))
    with pytest.raises(OSError):
        cli.main(["paper", "dashboard", "--root", str(tmp_path)])


class _Run:
    def __init__(self, codes):
        self.codes, self.calls = list(codes), []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.codes.pop(0))


def test_open_uses_chrome(tmp_path, monkeypatch, capsys):
    run = _Run([0])
    monkeypatch.setattr(cli.subprocess, "run", run)
    assert cli.main(["paper", "open", "--root", str(tmp_path)]) == 0
    key = PaperStore(tmp_path / "paper").key()
    url = f"http://127.0.0.1:8791/?key={key}"
    assert run.calls == [["open", "-a", "Google Chrome", url]]
    assert key not in capsys.readouterr().out  # opened, so the key is not printed


def test_open_falls_back_to_default_browser_then_prints(tmp_path, monkeypatch, capsys):
    run = _Run([1, 1])
    monkeypatch.setattr(cli.subprocess, "run", run)
    assert cli.main(["paper", "open", "--browser", "Arc", "--root", str(tmp_path)]) == 0
    key = PaperStore(tmp_path / "paper").key()
    url = f"http://127.0.0.1:8791/?key={key}"
    assert run.calls == [["open", "-a", "Arc", url], ["open", url]]
    assert url in capsys.readouterr().out


def test_open_prints_when_open_is_missing(tmp_path, monkeypatch, capsys):
    def missing(argv, **kw):
        raise FileNotFoundError("open")
    monkeypatch.setattr(cli.subprocess, "run", missing)
    assert cli.main(["paper", "open", "--root", str(tmp_path)]) == 0
    assert "?key=" in capsys.readouterr().out
