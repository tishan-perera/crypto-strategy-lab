---
name: rebuild-crypto-bot
description: Set up or rebuild the cryptobt Crypto-Bot repo on this Mac, or move the paper bot to this Mac from another one. Use when Tishan says "set this up", "set up this repo", "rebuild the bot" or "move the paper bot to this Mac", or pastes the repo link with a setup request.
---

# Rebuild the crypto bot

This skill follows `docs/setup.md`. Read it first; it is the source of truth. Section A is a fresh rebuild, section B moves the live paper record from another Mac, and section C lists manual checks.

## Rules for this skill

- Never read, cat or print `cryptobt/paper/dashboard.key`, and never run `paper url` or `paper open` yourself. Both use the key: `paper url` prints a link that contains it, and `paper open` hands that link to a browser.
- Never run `launchctl`. Never push. Never delete a paper record or a `paper.bak-*` folder.
- Never run `freeze` or `holdout`. The frozen research in `cryptobt/state/` comes from git.
- Before each command you run, show Tishan the exact command and what it does, then run it.
- At every step that is his, stop and give him the exact lines to run in his own Terminal. Wait until he says it is done.
- Only one Mac runs the paper bot at a time. Say so before any export.

## Step 1: Ask which job this is

Ask Tishan: "Is this a fresh rebuild on this Mac, or are you moving the running paper bot here from another Mac?"

- Fresh rebuild: do steps 2 and 3, then point him to `docs/paper-trading.md` to start paper trading from day 1.
- Move: do steps 2 to 7.

## Step 2: Rebuild (docs/setup.md, section A)

Check the prerequisites in `docs/setup.md` A: macOS, Homebrew and `uv`, and the `gh` login (the repo is private). Chrome is optional: `paper open` uses it if it is there, else the default browser.

Show, then run from the repo root:

```
scripts/bootstrap.sh
```

It needs network access to PyPI (the package install) and data.binance.vision (the data download), so the sandbox may need Tishan's approval. If the network is blocked, `--skip-data` does not fix it, because the install step needs PyPI too. Ask Tishan to approve network access for the command, or hand `scripts/bootstrap.sh` to his own Terminal and wait for its last line. On failure, read the hint it prints, fix the cause, and run it again; it is safe to re-run.

## Step 3: Setup check

Show, then run from `cryptobt/`:

```
../.venv/bin/python -m cryptobt setup check
```

Use `--no-data` if the download was skipped. Every required item must PASS. If the freeze check fails, stop and tell Tishan: do not regenerate anything in `cryptobt/state/`. If the protocol check fails, stop too: do not edit `paper_protocol.json` or its `.sha256`; restore them from git.

## Step 4: Export on the old Mac (move only)

Tell Tishan first: never run the bot on two Macs. Then hand him the old-Mac steps from `docs/setup.md` B (see the hand-off list below): `paper uninstall` and its printed `launchctl bootout` lines, then `paper export`, then copying the file to this Mac. Wait for him to say where the file is.

## Step 5: Import (move only)

Show, then run from `cryptobt/`:

```
../.venv/bin/python -m cryptobt paper import FILE
```

with the real path to the `.tar.gz`. If it refuses:

- an existing record: ask Tishan before adding `--replace`. It moves the old record to `cryptobt/paper.bak-<UTC time>`; nothing is deleted.
- a commit mismatch: suggest `git pull` first. Add `--allow-commit-mismatch` only if Tishan says so.
- a checksum or state-load failure: stop and report it. Do not work around it.

If an import was interrupted, follow "If an import is interrupted" in `docs/setup.md` B. All of it is Tishan's: first stop the bot if it is running (`paper uninstall` and its printed `launchctl bootout` lines), then the `mv` restore lines, then `paper status` and `setup check` to confirm, then `paper install` and the `launchctl bootstrap` lines again. A hard-killed import can leave a hidden `cryptobt/.paper-import-*` temp folder. Tell Tishan it is safe for him to remove by hand once nothing is running. Claude never removes it.

## Step 6: Hand over the launch agents and the dashboard link

Give Tishan the hand-off lines below for `paper install`, the `launchctl bootstrap` lines and `paper open` (the easier way in; `paper url` if he wants the link itself). Wait for him.

## Step 7: Final check

Show, then run `../.venv/bin/python -m cryptobt setup check` from `cryptobt/`. The launch agents and paper record should now show as present. Report the result in two or three plain sentences.

## Tishan runs these in his own Terminal

Claude never runs these. Give each one exactly, from `~/Crypto-Bot/cryptobt` unless stated:

- On the old Mac, `../.venv/bin/python -m cryptobt paper uninstall`, then the two `launchctl bootout` lines and the two `rm` lines it prints.
- On the old Mac, `../.venv/bin/python -m cryptobt paper export` (writes `~/Desktop/cryptobt-paper-<UTC time>.tar.gz`).
- The file copy to this Mac, by AirDrop or a USB drive.
- On this Mac, `../.venv/bin/python -m cryptobt paper install`, then the two `launchctl bootstrap` lines it prints. Writing `~/Library/LaunchAgents` is blocked in the sandbox, which is why this is his step.
- On this Mac, `../.venv/bin/python -m cryptobt paper open`, the easier way: it opens the dashboard in Chrome (or his default browser), already logged in. Or `../.venv/bin/python -m cryptobt paper url`, which prints the dashboard link with its key for him to open himself.
- Restoring a `paper.bak-*` folder after an interrupted import: first `../.venv/bin/python -m cryptobt paper uninstall` and its printed `launchctl bootout` lines to stop the bot if it is running, then the `mv` lines, then `../.venv/bin/python -m cryptobt paper status` and `setup check`, then `paper install` and the `launchctl bootstrap` lines again.
- Removing a leftover `cryptobt/.paper-import-*` temp folder, once nothing is running.
- Any `git push`.

## Claude runs these, after showing them

- `scripts/bootstrap.sh` (with `--skip-tests` or `--dry-run` as needed), once network access is approved
- `../.venv/bin/python -m cryptobt setup check`
- `../.venv/bin/python -m cryptobt paper import FILE`

Claude must never push, never read the dashboard key and never delete a record.
