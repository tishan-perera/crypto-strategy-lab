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
    for cmd in ("run", "start", "dashboard", "status", "install", "uninstall"):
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


def test_dashboard_prints_url_with_key_then_serves(tmp_path, monkeypatch, capsys):
    from cryptobt.dashboard import server
    seen = {}
    monkeypatch.setattr(server, "serve", lambda **kw: seen.update(kw))
    assert cli.main(["paper", "dashboard", "--port", "9123", "--root", str(tmp_path)]) == 0
    key = PaperStore(tmp_path / "paper").key()
    assert f"http://127.0.0.1:9123/?key={key}" in capsys.readouterr().out
    assert seen["port"] == 9123
