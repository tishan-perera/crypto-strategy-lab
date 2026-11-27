"""launchd helpers for the paper bot: build the two login-agent plists and the commands to run.

Nothing here runs ``launchctl`` or touches processes. ``paper install`` writes the plist files and
prints the commands for the user to run; ``paper uninstall`` only prints. The plist XML comes from
``plistlib``, which writes Apple's header itself. No keys or secrets go into a plist.
"""
from __future__ import annotations

import plistlib
from pathlib import Path

BOT_LABEL = "com.cryptobt.paper-bot"
DASHBOARD_LABEL = "com.cryptobt.paper-dashboard"
LABELS = {"run": BOT_LABEL, "dashboard": DASHBOARD_LABEL}
THROTTLE_SECONDS = 30
DEFAULT_AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"

KICKSTART = f"launchctl kickstart -k gui/$(id -u)/{BOT_LABEL}"


def plist(label: str, program_args: list[str], workdir: Path | str, log_path: Path | str) -> str:
    """XML for one launch agent. Restarts the program only after a crash, never after a clean
    exit (a bot stopped from the dashboard exits 0 and stays stopped)."""
    body = {
        "Label": label,
        "ProgramArguments": [str(a) for a in program_args],
        "WorkingDirectory": str(workdir),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": THROTTLE_SECONDS,
        "StandardOutPath": str(log_path),
        "StandardErrorPath": str(log_path),
    }
    return plistlib.dumps(body, sort_keys=False).decode("utf-8")


def program_args(python: Path | str, root: Path | str, command: str) -> list[str]:
    """``<python> -m cryptobt paper <command> --root <root>``, all absolute."""
    return [str(python), "-m", "cryptobt", "paper", command, "--root", str(root)]


def plist_path(agents_dir: Path | str, label: str) -> Path:
    return Path(agents_dir) / f"{label}.plist"


def agents(python: Path | str, root: Path | str) -> list[tuple[str, str]]:
    """(label, plist text) for the bot and the dashboard, for an absolute ``root``."""
    logs = Path(root) / "paper" / "logs"
    return [(LABELS[cmd], plist(LABELS[cmd], program_args(python, root, cmd), root,
                                logs / f"{cmd}.log"))
            for cmd in ("run", "dashboard")]


def install(agents_dir: Path | str, python: Path | str, root: Path | str) -> list[str]:
    """Write both plists into ``agents_dir`` (overwriting) and return the lines to print."""
    agents_dir = Path(agents_dir)
    agents_dir.mkdir(parents=True, exist_ok=True)
    logs = Path(root, "paper", "logs")
    logs.mkdir(parents=True, exist_ok=True, mode=0o700)
    logs.chmod(0o700)  # also when it already existed
    lines, written = [], []
    for label, text in agents(python, root):
        path = plist_path(agents_dir, label)
        existed = path.exists()
        path.write_text(text, encoding="utf-8")
        written.append(path)
        lines.append(f"{'Overwrote' if existed else 'Wrote'} {path}")
    lines += ["", "Now run these two commands yourself in Terminal. They start both at login:"]
    lines += [f"  launchctl bootstrap gui/$(id -u) {p}" for p in written]
    lines += ["", "Nothing has been started yet. Nothing is run for you."]
    return lines


def uninstall_lines(agents_dir: Path | str) -> list[str]:
    """The commands that stop and remove both agents. Prints only; deletes nothing."""
    lines = ["Run these commands yourself in Terminal. Nothing has been removed yet.", "",
             "Stop both agents:"]
    lines += [f"  launchctl bootout gui/$(id -u)/{label}" for label in LABELS.values()]
    lines += ["", "Then delete the files:"]
    lines += [f"  rm {plist_path(agents_dir, label)}" for label in LABELS.values()]
    return lines
