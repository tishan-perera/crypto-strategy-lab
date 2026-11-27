# GitHub Repo and Rebuild Kit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the Crypto-Bot repo into a private, branded GitHub repo that Claude Code can rebuild from on any Mac, and that can move the live paper record between Macs with checks.

**Architecture:**
- **Two new CLI commands.**
  - `setup check` is read-only verification.
  - `paper export` / `paper import` pack and unpack the paper record with a manifest of checksums.
- **A bootstrap script** wraps the rebuild steps and ends with `setup check`.
- **Docs.** A Claude Code skill, `CLAUDE.md`, a README with a brand hero, and `docs/setup.md` tell Claude and Tishan what to run and where to stop.
- **The frozen research** (`cryptobt/state/`) moves into git.

**Tech Stack:** Python 3.12 (existing `cryptobt` package), bash, `fonttools` (new dev extra, used only to draw the hero), headless Chrome for PNGs, and GitHub via `gh`.

**Spec:** `docs/specs/2026-11-27-github-repo-kit-design.md`

**Branch:** `feat/github-repo-kit`. The spec is committed at 8a40c6c.

## Global Constraints

- **Private repo.** Real research results may be committed. Never commit `cryptobt/paper/`, `dashboard.key`, `.venv/`, `.uv-python/`, `cryptobt/data_cache/`, `cryptobt/reports/` or `*.placeholder-fees-archive/`.
- **Never re-run research.** `freeze` and `holdout` are never re-run. `setup check` verifies the freeze with the existing `HoldoutGuard` tamper check. Reuse it; don't reimplement sha logic.
- **Nothing outward-facing runs on its own.** No code or script runs `launchctl`, pushes to git, or deletes a paper record. Commands for Tishan are printed. `--replace` renames the old record to `paper.bak-<UTC timestamp>`.
- **The dashboard key never travels.** It is never archived and never printed by any new command.
- **Export preconditions.** Export needs `paper/bot.lock` (the bot stopped). It refuses when `commands/inbox/` has pending files. The archive includes everything under `cryptobt/paper/` except `dashboard.key`, `bot.lock` and `logs/*.log`; `logs/events.jsonl` is kept.
- **Import refusals.**
  - It always refuses on a checksum mismatch.
  - It always refuses when a dry-run restore of `state.json` (`SimulatedExchange.from_state` + `BotLoop.restore`) fails.
  - It refuses when a record already exists, unless `--replace`.
  - It warns and stops when the manifest commit is unknown or not an ancestor of HEAD, unless `--allow-commit-mismatch`.
- **`setup check` required items.** The venv and package import, the freeze verified, `holdout_verdicts.json` showing `s1_hp_trend` with label `pass`, and the data cache present. The data cache is waived with `--no-data`. Informational items: launch agents installed, paper record present, port 8791.
- **Tests never bind sockets** and never touch the network. `bootstrap.sh` has a `--dry-run` that prints the commands instead of running them.
- **Brand.** Paper `#F8FAFC`, navy `#0B1F33`, teal `#14B8A6`, amber `#F59E0B` only on the human-approval step. Inter and JetBrains Mono, the four-step flow motif, and assets copied into the repo, never linked to `~/.claude/`. Copy is AI-first, and no invented metrics.
- **Commits** end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. The sandbox blocks git writes, so run git with `dangerouslyDisableSandbox: true`.

## Review Focus

1. **A stale `dashboard.key` or `bot.lock` inside an exported archive** would leak the key or block the new Mac. The archive file list must exclude both. Pinned in Task 2 (`test_export_excludes_key_lock_and_logs`).
2. **Importing over a running bot on the new Mac.** Import must refuse while `bot.lock` is held, just as export does. Pinned in Task 2 (`test_import_refuses_while_bot_running`).
3. **A truncated or edited archive.** The first bad checksum refuses the whole import, and nothing is written. Pinned in Task 2 (`test_import_refuses_on_checksum_mismatch_writes_nothing`).
4. **`setup check` on a fresh Mac with no agents and no record.** It must pass when the required items pass. Pinned in Task 1 (`test_check_passes_without_agents_or_record`).
5. **`bootstrap.sh` run twice.** It is idempotent: an existing venv is reused and no data is re-downloaded unnecessarily. Pinned in Task 3 (`test_bootstrap_dry_run_idempotent`).

---

## File Structure

```
cryptobt/.gitignore                  - state/ ; + *.placeholder-fees-archive/
cryptobt/state/*                     now tracked (frozen research)
cryptobt/src/cryptobt/setup_check.py run_checks(root, data=True) -> list[Check]; render
cryptobt/src/cryptobt/paper/transfer.py   export_record(), import_record(), Manifest
cryptobt/src/cryptobt/__main__.py    + `setup check [--no-data]`, `paper export --out`, `paper import FILE [--replace] [--allow-commit-mismatch]`
cryptobt/pyproject.toml              dev extra + fonttools
scripts/bootstrap.sh                 rebuild + verify; --skip-data --skip-tests --dry-run
scripts/make_hero.py                 builds docs/assets/repo-hero.svg (type as paths) + PNGs
docs/assets/repo-hero.svg, repo-hero.png, social-preview.png, social-preview.svg
docs/setup.md                        human runbook: rebuild, move, manual checks
.claude/skills/rebuild-crypto-bot/SKILL.md
CLAUDE.md
README.md
cryptobt/tests/test_setup_check.py, test_paper_transfer.py, test_bootstrap.py, test_repo_kit_docs.py
```

---

### Task 1: Track frozen research; `setup check`

**Files:**
- Modify: `cryptobt/.gitignore`, `cryptobt/src/cryptobt/__main__.py`
- Create: `cryptobt/src/cryptobt/setup_check.py`
- Test: `cryptobt/tests/test_setup_check.py`

**Interfaces:**
- Produces:
  - `Check(name: str, ok: bool, required: bool, detail: str)`, a frozen dataclass.
  - `run_checks(root: Path, data: bool = True, agents_dir: Path | None = None, port_probe=None) -> list[Check]`. `root` is the `cryptobt/` project dir.
  - `exit_code(checks) -> int` returns 0 if every required check passed.
  - CLI: `python -m cryptobt setup check [--no-data] [--agents-dir DIR]` prints one `PASS`/`FAIL`/`INFO` line per check and exits with `exit_code`.
- Required checks, in order:
  1. `package`: `cryptobt` imports, and `sys.prefix` is a venv.
  2. `freeze`: verified through `evaluate.holdout.HoldoutGuard`'s existing tamper check. Read `evaluate/holdout.py` and call its verification without git or a worktree requirement.
  3. `holdout`: `holdout_verdicts.json` has `s1_hp_trend.label == "pass"`.
  4. `data`: `data_cache/klines/BTCUSDT` and `ETHUSDT` each hold at least one zip. Skipped as INFO when `data=False`.
- Info checks, never required:
  - `agents`: both plists exist in `agents_dir` (default `~/Library/LaunchAgents`).
  - `paper_record`: `paper/state.json` exists.
  - `port`: `port_probe(config.DASHBOARD_PORT)` reports "free" or "in use". The default probe connects, never binds; tests inject a stub.

- [ ] **Step 1: Make `state/` tracked.** Remove the `state/` line from `cryptobt/.gitignore` and add `*.placeholder-fees-archive/`. Then run `git add cryptobt/state` (git outside the sandbox) and confirm `git status --short cryptobt/state` lists the frozen files and no archive dirs.
- [ ] **Step 2: Write the failing tests** in `tests/test_setup_check.py`. Build a temp project dir by copying `cryptobt/state/` into `tmp_path`.
  - `test_check_passes_with_real_frozen_state`
  - `test_tampered_freeze_fails` (edit one byte in `freeze.json`, then `freeze` is not ok, and `exit_code == 1`)
  - `test_holdout_not_pass_fails`
  - `test_missing_data_fails_unless_no_data`
  - `test_check_passes_without_agents_or_record`
  - `test_cli_prints_one_line_per_check`
  - `test_state_dir_tracked_and_archives_ignored` (runs `git check-ignore` on `cryptobt/state/freeze.json`, which must not be ignored, and on `cryptobt/state.placeholder-fees-archive/x`, which must be ignored)
- [ ] **Step 3: Run them to make sure they fail.** Run: `../.venv/bin/python -m pytest tests/test_setup_check.py -v` (from `cryptobt/`). Expected: import error.
- [ ] **Step 4: Implement** `setup_check.py` and wire the CLI as a new `setup` subparser with a `check` sub-command.
- [ ] **Step 5: Run the tests and the full suite.** Expected: everything passes.
- [ ] **Step 6: Commit.** Commit `cryptobt/.gitignore`, `cryptobt/state/`, the new module, the CLI and the tests. Message: `feat: track frozen research and add setup check`.

---

### Task 2: `paper export` / `paper import`

**Files:**
- Create: `cryptobt/src/cryptobt/paper/transfer.py`
- Modify: `cryptobt/src/cryptobt/__main__.py`
- Test: `cryptobt/tests/test_paper_transfer.py`

**Interfaces:**
- Consumes: `PaperStore` (`paper/store.py`); `_take_lock(paper_dir)` from `__main__.py`, moved into `transfer.py` or a small shared helper and imported back so there's one lock implementation; `SimulatedExchange.from_state`, `BotLoop.restore` and `PaperRunner`'s state layout (`paper/runner.py` `start()`).
- Produces:
  - `ExportRefused(Exception)` and `ImportRefused(Exception)`.
  - `export_record(paper_dir: Path, out: Path, commit: str, dirty: bool) -> Path`. It writes a `.tar.gz` containing `MANIFEST.json` plus the files.
  - `import_record(archive: Path, paper_dir: Path, head_has_commit: Callable[[str], bool], replace: bool = False, allow_commit_mismatch: bool = False) -> dict`. It returns the manifest.
  - `MANIFEST.json` holds `{"format": 1, "exported_at", "commit", "dirty", "paper_start", "last_processed_bar", "files": {relpath: sha256}}`.
  - CLI:
    - `paper export --out FILE` (default `~/Desktop/cryptobt-paper-<UTC>.tar.gz`) gets the commit and dirty flag from `git rev-parse HEAD` and `git status --porcelain`.
    - `paper import FILE [--replace] [--allow-commit-mismatch]`. `head_has_commit` is `git merge-base --is-ancestor <c> HEAD`.
    - Both print plain next steps. Import ends with `paper install`, the `launchctl bootstrap` lines and `paper url`, all to run in Terminal.
- Rules: see Global Constraints (export and import preconditions). Import unpacks into a temp directory next to `paper_dir`, verifies, dry-run restores, and only then renames into place, so a failed import leaves no partial files.

- [ ] **Step 1: Write the failing tests.** Build a synthetic paper record by running a real `PaperRunner` from the existing test fakes for a few bars. Reuse the helpers in `tests/test_paper_runner.py`, or move shared fakes into a helper module.
  - `test_round_trip_byte_identical`: export, then import into a fresh dir. Every archived file is identical.
  - `test_export_excludes_key_lock_and_logs`: `dashboard.key`, `bot.lock` and `logs/run.log` are absent, and `logs/events.jsonl` is present.
  - `test_export_refuses_while_bot_running`: hold the lock in the test.
  - `test_export_refuses_with_pending_commands`.
  - `test_import_refuses_on_checksum_mismatch_writes_nothing`.
  - `test_import_refuses_existing_record_without_replace`.
  - `test_import_replace_backs_up_old_record`.
  - `test_import_refuses_while_bot_running`.
  - `test_import_commit_mismatch_needs_flag`.
  - `test_import_refuses_unloadable_state`.
  - `test_cli_export_import_never_prints_key`.
- [ ] **Step 2: Run them to make sure they fail.** Run: `../.venv/bin/python -m pytest tests/test_paper_transfer.py -v`. Expected: import error.
- [ ] **Step 3: Implement** `transfer.py` and the CLI. Use `tarfile` and `hashlib`. Reject archive members with absolute paths or `..` on import.
- [ ] **Step 4: Run the tests and the full suite.** Expected: everything passes, including the network guard (`transfer.py` has no network code).
- [ ] **Step 5: Commit.** Message: `feat(paper): export and import the paper record between Macs`.

---

### Task 3: `scripts/bootstrap.sh`

**Files:**
- Create: `scripts/bootstrap.sh`
- Test: `cryptobt/tests/test_bootstrap.py`

**Interfaces:**
- Consumes: `python -m cryptobt download` and `python -m cryptobt setup check [--no-data]` (Task 1).
- Produces: `scripts/bootstrap.sh [--skip-data] [--skip-tests] [--dry-run]`, run from anywhere. It `cd`s to the repo root, the script dir's parent. Steps, each printing `==> step` then `ok` or `FAILED: <hint>`:
  1. `uname` must be Darwin.
  2. Find Python 3.12: `uv` (`uv venv -p 3.12 .venv`), else `python3.12 -m venv .venv`, else fail with the install hint `brew install uv`.
  3. Reuse `.venv` if `.venv/bin/python -V` reports 3.12.
  4. `.venv/bin/python -m pip install -e "cryptobt[dev]"`, or the `uv pip` equivalent.
  5. Unless `--skip-data`: `cd cryptobt && ../.venv/bin/python -m cryptobt download`. It's incremental; it skips cached months.
  6. Unless `--skip-tests`: `cd cryptobt && ../.venv/bin/python -m pytest -q`.
  7. `cd cryptobt && ../.venv/bin/python -m cryptobt setup check`, plus `--no-data` when the data step was skipped.

  It uses `set -euo pipefail`. `--dry-run` prints each command prefixed `DRY:` and runs nothing except the read-only detection in steps 1–3. It never runs `launchctl`, git or any `paper` command.

- [ ] **Step 1: Write the failing tests.** Run the script with `--dry-run` through `subprocess`, with `PATH` stubs in `tmp_path` faking `uv`, `python3.12` and `uname`.
  - `test_bootstrap_dry_run_lists_steps_in_order`
  - `test_bootstrap_prefers_uv_then_python312`
  - `test_bootstrap_dry_run_idempotent` (an existing 3.12 `.venv` means no venv creation)
  - `test_skip_flags_and_no_data_passthrough`
  - `test_bootstrap_never_calls_launchctl_git_or_paper` (greps the script)
  - `test_fails_off_macos`
- [ ] **Step 2: Run them to make sure they fail. Step 3: Implement. Step 4: Run them to make sure they pass, then run the full suite.**
- [ ] **Step 5: Commit.** Message: `feat: bootstrap script rebuilds the bot on a new Mac`.

---

### Task 4: Brand hero and social preview

**Files:**
- Create: `scripts/make_hero.py`, `docs/assets/repo-hero.svg`, `docs/assets/repo-hero.png`, `docs/assets/social-preview.svg`, `docs/assets/social-preview.png`
- Modify: `cryptobt/pyproject.toml` (add `fonttools` to the `dev` extra)
- Test: `cryptobt/tests/test_repo_kit_docs.py` (asset part)

**Interfaces:**
- `make_hero.py` reads the fonts from a path argument, defaulting to `~/.claude/brand/fonts`. It's run once by the builder, and the outputs are committed, so the repo never links `~/.claude`. It writes both SVGs with all text converted to paths using fontTools' pen, so there are no `<text>` elements and they render on GitHub. PNGs are rendered with headless Chrome: `"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless --screenshot=... --window-size=W,H file://...`. Chrome may need to run outside the sandbox.
- **Content.** Model it on `~/.claude/brand/final/ap-repo-hero.svg`; read it for geometry, rules and the flow motif.
  - Hero: 1280×400, light. Paper field, navy title "Crypto Strategy Lab" in Inter SemiBold, and the subline "Paper trading on live Coinbase prices. No real orders." in Inter Regular.
  - The four-step flow, labelled exactly:
    1. "Live prices" (open teal ring)
    2. "Strategy signal" (teal double ring)
    3. "Paper fills" (teal double ring)
    4. "You approve go-live" (amber node with a navy check)
  - A thin teal connecting line between the steps.
  - Tools line in JetBrains Mono: "Python · pandas · Coinbase public data · launchd".
  - A navy rule with a teal line and a short amber end-cap.
  - Social preview: 1280×640, the same content with larger type in a centred safe area.
  - Minimum type size: 22px on the hero, 28px on the preview.

- [ ] **Step 1: Write the failing tests.**
  - `test_hero_assets_exist_with_sizes`: check the SVG `viewBox` values are 1280×400 and 1280×640, and read the PNG sizes from their headers.
  - `test_hero_svgs_have_no_text_elements_or_external_refs`: no `<text`, no `~/.claude`, and no `http` font links.
  - `test_hero_colors_are_brand_only`: every hex colour is in the four brand colours plus white.
  - `test_amber_only_on_approval_node`: count the elements filled with `#F59E0B`, allowing the approval node and the end-cap.
- [ ] **Step 2: Red. Step 3: Implement and generate the assets.** Show the PNG in the built-in browser if possible and look at it. **Step 4: Green.**
- [ ] **Step 5: Commit.** Message: `feat: branded repo hero and social preview`.

---

### Task 5: `docs/setup.md`, the `rebuild-crypto-bot` skill, `CLAUDE.md`, `README.md`

**Files:**
- Create: `docs/setup.md`, `.claude/skills/rebuild-crypto-bot/SKILL.md`, `CLAUDE.md`, `README.md`
- Test: `cryptobt/tests/test_repo_kit_docs.py` (docs part)

**Interfaces:**
- Consumes: the commands from Tasks 1–3 and the assets from Task 4. The existing docs are `docs/paper-trading.md`, `docs/whats-next.md` and `docs/specs/*`.
- **`docs/setup.md`** is plain language for Tishan.
  - **A. Fresh rebuild.** Prerequisites: macOS, Homebrew and `uv`, Chrome not needed, the `gh` login. Then the clone command, `scripts/bootstrap.sh` and `setup check`.
  - **B. Move the paper bot.** On the old Mac:
    1. Run `paper uninstall` and run its printed `launchctl bootout` lines. This stops the bot, and the lock is then free.
    2. Run `paper export`.
    3. Copy the file across with AirDrop or USB.

    On the new Mac:
    1. Do the rebuild.
    2. Run `paper import FILE`.
    3. Run `paper install` and the printed `launchctl bootstrap` lines.
    4. Run `paper url`.
    5. Run `setup check`.

    A warning comes first: never run the bot on two Macs.
  - **C. Manual checks.** The real data download, and one fresh-clone run in a temp folder.
- **`SKILL.md`.** Frontmatter `name: rebuild-crypto-bot` and a `description` that triggers on setting up or rebuilding this repo, moving the paper bot to this Mac, or a pasted repo link with a setup request.
  - Body: ask whether this is a fresh rebuild or a move, then follow `docs/setup.md` A or B.
  - Run `scripts/bootstrap.sh` and `paper import` / `setup check` itself, after showing Tishan what will run.
  - Hand to Tishan's Terminal: `paper install`, every `launchctl` line, `paper export` on the old Mac, the file copy, and `paper url`.
  - Never read or print `dashboard.key`, never push, never delete a record.
  - Writing to `.claude/skills/` is sandbox-protected, so write it outside the sandbox. A permission prompt will appear for Tishan.
- **`CLAUDE.md`.** Under 200 lines, with spec section 5.4's seven sections in order.
  - The "Hard rules" are word-for-word the bullets in spec 5.4.
  - The commands are real ones, tested.
  - It points to the skill and to `docs/setup.md`.
  - Its brand section names the palette hex values, the fonts and the amber rule, and points to `docs/assets/`.
- **`README.md`.** In order:
  1. The hero image (`docs/assets/repo-hero.svg`).
  2. One-line tagline: "AI-built research harness and paper-trading bot for crypto perpetual futures. Paper only."
  3. Status badges: shields.io static, navy label `0B1F33`, teal message `14B8A6`. One says "paper trading", one shows the test count from the last full-suite run (state the number), one says "private".
  4. What it is.
  5. Guardrails.
  6. How it works: research → freeze → holdout → stage 3 replay → paper, as a short list.
  7. Results. Only numbers present in committed `state/` files or `docs/whats-next.md`, with a link to them.
  8. Quick start: paste the repo link into Claude Code and say "set this up", or follow `docs/setup.md`.
  9. Repo map.
  10. Docs index.

  The copy is AI-first and contains no invented metrics.

- [ ] **Step 1: Write the failing tests** in `test_repo_kit_docs.py`.
  - `test_claude_md_under_200_lines_and_has_hard_rules`: every hard-rule phrase is present, namely "real orders", "re-freeze" or "re-open the holdout", "dashboard.key", "launchctl", "one Mac".
  - `test_claude_md_commands_exist`: each `python -m cryptobt ...` command named is a real argparse sub-command.
  - `test_skill_frontmatter_and_human_steps`: the skill names `paper install`, `launchctl` and `paper url` as Tishan's steps.
  - `test_readme_hero_and_no_invented_numbers`: every number with a `%` or `$` in the README appears in `docs/whats-next.md` or `cryptobt/state/*.json`.
  - `test_docs_never_link_claude_home`: no `~/.claude` or `/Users/` paths in the four files, apart from instructions that tell Tishan about his own setup.
  - `test_git_tracks_no_secrets`: `git ls-files` has no `cryptobt/paper/`, `dashboard.key` or `.venv`.
- [ ] **Step 2: Red. Step 3: Write the four files. Step 4: Green, then the full suite.**
- [ ] **Step 5: Commit.** Message: `docs: CLAUDE.md, README, setup runbook and rebuild skill`.

---

### Task 6: Publish (with Tishan)

**Files:** none. This is git and GitHub only, and each outward step needs Tishan's explicit yes.

- [ ] **Step 1: Prepare `main`.** Fast-forward local `main` to `feat/github-repo-kit` with `git fetch . feat/github-repo-kit:main`, without checking out, so the running bot's files aren't touched. Run the full suite on `main` first.
- [ ] **Step 2: Check the GitHub login (Tishan).** He runs `gh auth status`, and `gh auth refresh -h github.com` if needed, in his own Terminal.
- [ ] **Step 3: Create and push, after his yes.** Run `gh repo create <name> --private --source . --remote origin`, using a repo name Tishan confirms, then `git push -u origin main`. Push other branches only if he asks.
- [ ] **Step 4: Social preview (Tishan).** He uploads `docs/assets/social-preview.png` under the repo's Settings → Social preview. The API has no endpoint for it, so give him the exact page path.
- [ ] **Step 5: Verify.** Run `gh repo view --json visibility,defaultBranchRef` and confirm it is PRIVATE with default branch `main`. Then open the repo page in the built-in browser if he's signed in there, and check that the README hero renders.
