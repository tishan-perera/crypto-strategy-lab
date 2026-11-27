# GitHub Repo and Rebuild Kit: Design

Date: 2026-11-27
Status: draft, awaiting approval

## 1. Intent and the why

Tishan wants the Crypto-Bot project on GitHub as a **private** repo. It should look like his other work (his brand kit) and work as a **kit**: on any Mac, he pastes the repo link into Claude Code, and Claude Code knows how to rebuild the bot. The paper bot is already running, so a move must also **carry the live paper record across**, keeping day N as day N. `CLAUDE.md` is the main guide Claude Code reads for all of this.

## 2. Goals, non-goals, anti-goals

**Goals**
- A private GitHub repo with a branded README: hero banner, what it is, status, guardrails, quick start and an architecture outline.
- **Rebuild:** a fresh clone becomes a working, tested install with one script, and ends with a clear pass/fail check.
- **Move:** the live paper record goes from the old Mac to the new one through a checked export and import, with the gap logged as downtime.
- A project skill that Claude Code loads when asked to set the repo up. It runs rebuild and move in order and stops at every step only Tishan can do.
- A `CLAUDE.md` that lets any Claude Code session work safely in this repo: the project map, the hard rules, the commands, and the brand.

**Non-goals**
- Making the repo public, cleaning git history, or swapping in synthetic data. The repo is private, so real research results may be committed.
- Containers, CI or cloud hosting. The bot is macOS-specific.
- Live trading, API keys, or any change to strategy behaviour.
- Syncing the paper record continuously between machines. Only one Mac runs the bot at a time.

**Anti-goals: things that would make this a failure even if the code works**
- Two Macs running the paper bot on the same record at once.
- The dashboard key, any Coinbase credential, or the live `paper/` record ending up in git.
- A rebuild that silently re-runs the research and produces different frozen settings from the ones that passed the holdout.
- Claude Code running `launchctl`, deleting a paper record, or pushing without Tishan's say-so.

## 3. Constraints

- **Repo.** Private, on Tishan's GitHub account. There is no remote today. The default branch becomes `main`, with the current `feat/stage3-replay` merged in. It already contains stage 1, stage 3 and paper trading.
- **What goes in git.**
  - `cryptobt/state/` (about 150 KB, the frozen research: `freeze.json`, `holdout_verdicts.json`, `replay.json` and the rest). This is a change to `cryptobt/.gitignore`.
  - **Stays out:** `data_cache/` (38 MB, re-downloaded in about 5 minutes), `reports/` (5.9 MB, regenerable), `cryptobt/paper/` (the live record and key), `.venv/` and `.uv-python/`.
- **Freeze integrity.** `freeze.json` with `freeze.sha256` is what the paper bot trades from. After a clone, the setup check must verify the sha256. It must never re-run `freeze` or `holdout`.
- **Python.** The project uses Python 3.12 in `.venv` (uv). The rebuild script prefers `uv`, falls back to `python3.12 -m venv`, and fails clearly if neither exists.
- **Sandbox.** In Claude Code's sandbox, git writes, network calls to `data.binance.vision` and `api.coinbase.com`, local ports, and the repo's `.claude/skills` folder are restricted. The kit must say which steps need Tishan's approval or his own Terminal.
- **launchd.** The agent labels are `com.cryptobt.paper-bot` and `com.cryptobt.paper-dashboard`, as built. The plists hold absolute paths, so they must be regenerated on each Mac with `paper install`; they are never copied.
- **Brand.** Follow `~/.claude/brand/brand-kit.md` and `dashboard-style.md`:
  - Paper and navy, teal accents.
  - Amber only on the human-approval step.
  - Inter and JetBrains Mono.
  - The four-step flow motif.
  - Assets are copied into the repo, never linked to `~/.claude/`.
  - Copy is AI-first, and no metric is invented.

## 4. Approaches considered

1. **A written playbook only** (`CLAUDE.md` plus `docs/setup.md`). Least to build, but Claude retypes about 15 commands each time, and nothing checks the paper move.
2. **Playbook, scripts and a project skill. Chosen by Tishan.** Every step works the same way each time, and the move is verified. Its cost is about a day of work.
3. **A container.** Rejected: launchd, `caffeinate` and a Mac that stays awake are core to how the bot runs.

## 5. What has been decided

### Repo layout additions
```
README.md                         branded front page
CLAUDE.md                         Claude Code's guide (section 5.4)
docs/assets/repo-hero.svg         1280×400, type as paths (GitHub-safe), plus .png
docs/assets/social-preview.png    1280×640, for GitHub's social-preview setting
docs/setup.md                     human-readable rebuild and move runbook
scripts/bootstrap.sh              rebuild in one go + verification
.claude/skills/rebuild-crypto-bot/SKILL.md   the project skill
cryptobt: `paper export`, `paper import` CLI commands; `setup check` command
```

### 5.1 README (brand)
- The hero sits at the top. It is the light variant: paper field, navy title "Crypto Strategy Lab", and a navy and teal letterhead rule with a short amber end-cap. It shows the four-step flow, labelled:
  1. **Live prices** (open teal ring)
  2. **Strategy signal** (teal double ring)
  3. **Paper fills** (teal double ring)
  4. **You approve go-live** (amber node with a navy check)

  It also carries a tools line ("Python · pandas · Coinbase public data · launchd") and "Paper trading only. No real orders." It is modelled on `ap-repo-hero`.
- The sections that follow are:
  - What it is (two sentences).
  - Status (badges: navy label, teal message).
  - Guardrails (no real orders, no API keys, frozen strategy, dashboard locked to this Mac).
  - How it works (a short pipeline: research → freeze → holdout → stage 3 replay → paper).
  - Quick start (one line pointing to "paste the repo link into Claude Code", plus a link to `docs/setup.md`).
  - Repo map.
  - Docs index.
- Results: the private repo may show the real headline numbers, but only figures that come from committed `state/` files, linked to `docs/whats-next.md`. No new numbers.

### 5.2 Rebuild: `scripts/bootstrap.sh`
- It is idempotent and safe to re-run. It works from the repo root and takes no arguments, plus `--skip-data` and `--skip-tests`.
- Steps, in order:
  1. Check it's on macOS.
  2. Find Python 3.12 (uv first).
  3. Create `.venv`.
  4. `pip install -e "cryptobt[dev]"`.
  5. Download the data (`python -m cryptobt download`).
  6. Run the test suite.
  7. Run `python -m cryptobt setup check`.
- It prints one summary line per step and exits non-zero on the first failure, with a fix hint.
- It never runs `launchctl`, never touches `cryptobt/paper/`, and never pushes.

### 5.3 `setup check` and the move commands (new CLI)
- **`python -m cryptobt setup check`** is read-only and prints PASS or FAIL per item:
  - the venv and package import;
  - `state/` is present, and the `freeze.json` sha256 matches `freeze.sha256`;
  - `holdout_verdicts.json` shows `s1_hp_trend` as a pass;
  - the data cache is present;
  - whether the launch agents are installed (plist files exist);
  - whether a paper record exists;
  - whether port 8791 is free or used by the dashboard.

  It exits 0 only if every required item passes.
- **`python -m cryptobt paper export --out <file>`**:
  - It refuses unless the bot is not running. It checks the single-instance lock (`paper/bot.lock`), and it must be able to take the lock itself.
  - It refuses if the dashboard key would be included; the key is always excluded.
  - It writes a `.tar.gz` of `cryptobt/paper/` without `dashboard.key`, `bot.lock` and `logs/*.log`, plus a `MANIFEST.json`. The manifest holds the file list with sha256 values, the export time (UTC), the `paper_start`, the last processed bar, and the git commit.
  - It prints the file path and the steps for moving it across.
- **`python -m cryptobt paper import <file>`**:
  - It verifies every checksum.
  - It refuses if `cryptobt/paper/` already holds a record, unless `--replace`. That flag first renames the old record to `paper.bak-<timestamp>`; nothing is deleted.
  - It refuses if the manifest's commit is not an ancestor of the current HEAD, because the code could differ in incompatible ways. The message explains how to fix it.
  - It restores the files and prints next steps: `paper install`, the `launchctl bootstrap` lines, then `paper url`.
  - When the bot starts on the new Mac, the existing runner logic logs the gap since the last processed bar as downtime. No change to that logic is needed.
- **The old Mac after a move.** Tishan unloads the agents with the existing `paper uninstall` printed commands. The runbook states this before the export step, because two machines must never run the bot at once.

### 5.4 `CLAUDE.md` (design of the file)
Short and scannable. Under about 200 lines. The sections:
1. **What this is.** A one-paragraph project summary, and the fact that it's private and Tishan's.
2. **Hard rules.** Never break these:
   - The paper bot's only network code is `paper/coinbase.py`, which reads public Coinbase market data. Research downloads (`data/binance.py`, the basis check) read public data only. No code may call an order or authenticated endpoint, and no API keys are used.
   - Never re-tune or re-freeze the strategy, and never re-open the holdout (`freeze`/`holdout` are one-time steps).
   - Never commit `cryptobt/paper/`, `dashboard.key` or any secret. Never print the dashboard key.
   - Never run `launchctl`, delete a paper record, or push without Tishan's explicit go-ahead. Print the commands for him instead.
   - Only one Mac runs the paper bot at a time.
3. **If asked to set up or move the bot.** Use the `rebuild-crypto-bot` skill. If skills aren't available, follow `docs/setup.md`.
4. **Repo map.** The key packages, `bot/`, `paper/` and `dashboard/`, and what each does, plus where state lives.
5. **Commands.** Tests (`../.venv/bin/python -m pytest` from `cryptobt/`), the `paper *` commands and `setup check`.
6. **Working conventions.**
   - Use TDD.
   - Specs go in `docs/specs/` and plans in `docs/superpowers/plans/`.
   - Tests never bind sockets.
   - Commits end with the Co-Authored-By line.
   - Sandbox notes: git writes, network and ports need approval.
7. **Brand.** Point to the README hero, the palette, the fonts and the amber rule.

### 5.5 The `rebuild-crypto-bot` skill
- Its description triggers on "set up this repo", "rebuild the bot", "move the paper bot to this Mac", or a pasted repo link with a setup request.
- Its flow:
  1. Ask whether this is a fresh rebuild or a move.
  2. Run `scripts/bootstrap.sh`.
  3. For a move: tell Tishan to run `paper export` on the old Mac (after stopping and uninstalling the agents there), then to copy the file across himself. Then run `paper import`.
  4. Run `paper install`, and hand Tishan the `launchctl bootstrap` lines to run.
  5. Run `setup check`.
  6. Hand Tishan `paper url` to run in his own Terminal. Claude never reads or prints the key.
- At every human step it stops and says exactly what to run.

### 5.6 Decisions from the builder check (Claude's calls)
1. **Branches.** The kit is built on `feat/github-repo-kit`. When it's done and reviewed, `main` is fast-forwarded to that branch, pushed as the repo's default branch (with Tishan's approval), and becomes the only branch Macs run from. Today `main` is 69 commits behind.
2. **Commit check on import is a warning, not a hard stop.**
   - Export records the commit and whether the worktree was dirty.
   - Import does a hard refuse only when the record can't be loaded by the current code: a dry-run `PaperRunner`/`BotLoop` restore from the archived state must succeed.
   - If the manifest's commit is unknown to the clone, or isn't an ancestor of HEAD, import stops with a clear warning and proceeds only with `--allow-commit-mismatch`.
   - This means an unpushed commit on the old Mac can't strand the live record.
3. **Ignore rules.**
   - Remove only the `state/` line from `cryptobt/.gitignore`.
   - `data_cache/` and `reports/` stay ignored.
   - Add `*.placeholder-fees-archive/` to `cryptobt/.gitignore` so the old research archives never go in.
   - The root `.gitignore` keeps `cryptobt/paper/`.
4. **What `setup check` requires.**
   - Required: the venv and package import, the `freeze.json` sha256, s1 passing in `holdout_verdicts.json`, and the data cache. The data cache is waived when called with `--no-data`, which `bootstrap.sh --skip-data` passes.
   - Informational only, so they never fail the check: launch agents installed, paper record present, port 8791.
5. **Testing the data step.** `bootstrap.sh`'s step logic is covered by a test that stubs the commands (a `--dry-run` mode that prints the commands it would run). The real download and the full fresh-clone run are a documented manual check that Tishan runs in his Terminal. The sandbox blocks PyPI and Binance for automated tests.
6. **Export consistency.**
   - Export needs the bot's `bot.lock`, meaning the bot is stopped.
   - The dashboard may keep running: it only reads the record and writes command files.
   - Export refuses if `commands/inbox/` has pending commands, so nothing pending is lost. It includes `commands/done/` as history.
7. **Record contents.**
   - The archive holds everything under `cryptobt/paper/` except `dashboard.key`, `bot.lock` and `logs/*.log`. `logs/events.jsonl` is kept, because it is the event history.
   - The new Mac creates its own key the first time it runs `paper url` or `paper dashboard`. That's existing `PaperStore.key()` behaviour, and it doesn't need the old key.
   - The round-trip test compares the archived file set byte for byte.
8. **Who runs install steps.** `paper install` only writes plist files; it never runs `launchctl`. The sandbox may still block writing to `~/Library/LaunchAgents`, so the skill hands `paper install` and the printed `launchctl bootstrap` lines to Tishan's own Terminal. Claude runs neither.
9. **Hero tooling.**
   - The fonts are in `~/.claude/brand/fonts/`: Inter Regular, Medium, SemiBold and Bold, and JetBrains Mono.
   - Install `fonttools` into the dev extras to turn the hero's type into paths, so it renders on GitHub.
   - Render the PNGs with headless Chrome, which is installed. Rendering may need to run outside the sandbox.
   - Fallback: build the hero by adapting `~/.claude/brand/final/ap-repo-hero-github.svg`, whose type is already paths, and re-set only the changed labels.

## 6. Pass bar
- A fresh clone in a temp directory, with `--skip-data` for speed, runs `bootstrap.sh` to a passing `setup check`. The data step is checked separately.
- Export then import round-trips a synthetic paper record byte for byte. It excludes the key, refuses while the lock is held, refuses an existing record without `--replace`, and refuses a commit that is not an ancestor.
- `setup check` fails on a tampered `freeze.json`.
- `git ls-files` contains no `paper/`, no key and no `.venv`.
- The README renders on GitHub with the hero SVG.
- `CLAUDE.md` is under about 200 lines and includes every hard rule.

## 7. Left to the builder
- The exact hero SVG drawing. Follow `ap-repo-hero` geometry and generate the type as paths.
- Badge styling, using shields.io static badges with brand hex colours, or plain text.
- The archive format details and the manifest fields beyond those listed.
- How `bootstrap.sh` reports progress.

## 8. Tishan's steps (not automatable here)
- Create the private repo on GitHub and push. Claude can run `gh repo create --private` and the push once he approves; his `gh` login may need refreshing first (`gh auth refresh -h github.com`).
- Set the social preview image in the repo's GitHub settings.
- Approve the permission prompt for writing `.claude/skills/`.
