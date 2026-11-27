# CLAUDE.md

Guide for Claude Code working in this repo. Keep it short; details live in `docs/`.

## What this is

`cryptobt` is Tishan's private research harness and paper-trading bot for crypto perpetual futures, built with Claude Code. Stage 1 researched strategies on Binance data, froze the winner (`s1_hp_trend`) and opened the holdout once. Stage 3 replayed it through the bot loop on a simulated Coinbase nano-futures exchange. The paper bot now runs that frozen strategy on live public Coinbase prices with pretend money, under launchd on one Mac, with a local dashboard. It places no orders. The repo is private.

## Hard rules

Never break these:

- The paper bot's only network code is `paper/coinbase.py`, which reads public Coinbase market data. Research downloads (`data/binance.py`, the basis check) read public data only. No code may call an order or authenticated endpoint, and no API keys are used.
- Never re-tune or re-freeze the strategy, and never re-open the holdout (`freeze`/`holdout` are one-time steps).
- Never commit `cryptobt/paper/`, `dashboard.key` or any secret. Never print the dashboard key.
- Never run `launchctl`, delete a paper record, or push without Tishan's explicit go-ahead. Print the commands for him instead.
- Only one Mac runs the paper bot at a time.

In practice:

- Don't run `python -m cryptobt paper url` or `python -m cryptobt paper open` (both use the dashboard key), and don't read or cat `cryptobt/paper/dashboard.key`. Hand `paper open` or `paper url` to Tishan's own Terminal.
- `cryptobt/paper_protocol.json` fixes the paper test in advance. Don't edit it or its `.sha256`; `setup check` verifies them.
- `cryptobt/state/` is the committed frozen research. Don't edit or regenerate it; `setup check` verifies `freeze.json` against `freeze.sha256`.
- Never invent numbers. Results quoted anywhere must come from `cryptobt/state/*.json` or `docs/whats-next.md`.

## If asked to set up or move the bot

Use the `rebuild-crypto-bot` skill (`.claude/skills/rebuild-crypto-bot/SKILL.md`). It covers a fresh rebuild and moving the live paper record from another Mac, and stops at each step only Tishan can do.

If skills aren't available, follow `docs/setup.md` (A: fresh rebuild, B: move the paper bot, C: manual checks).

## Repo map

```
README.md                 front page (hero, guardrails, results, quick start)
CLAUDE.md                 this file
scripts/bootstrap.sh      rebuild in one go: venv, install, data, tests, setup check
scripts/make_hero.py      builds docs/assets/ hero SVGs (type as paths)
docs/setup.md             rebuild and move runbook
docs/paper-trading.md     paper bot runbook: install, dashboard, Stop, logs, the 8-week paper test
docs/whats-next.md        stage 3 replay results and what live trading would need
docs/specs/               design specs
docs/superpowers/plans/   implementation plans
docs/assets/              brand assets: repo hero, social preview
cryptobt/                 the Python package (run commands from here)
  pyproject.toml
  src/cryptobt/
    __main__.py           the CLI (argparse)
    config.py             costs, contracts, products, DASHBOARD_PORT = 8791
    pipeline.py           develop -> select -> validate -> combine -> freeze -> holdout -> replay
    setup_check.py        read-only `setup check`
    data/                 Binance monthly archive download and loading (research data)
    engine/               backtest, metrics, sizing, walk-forward
    strategies/           the candidate strategies (s1_hp_trend is the frozen one)
    evaluate/             validation gates and the holdout guard (freeze tamper check)
    combine/              Kakushadze-Yu combination weights
    report/               HTML reports
    bot/                  the 15-minute bot loop, simulated Coinbase exchange, contracts, replay
    paper/                live paper runner, Coinbase public client, store, lock, launchd, export/import,
                          paper-test protocol, daily target check, code version
    dashboard/            local dashboard on 127.0.0.1:8791 (separate process, reads paper files,
                          posts local Mac notifications for Needs you items)
  paper_protocol.json     the fixed 8-week paper-test rules, with paper_protocol.sha256 (don't edit)
  tests/                  pytest suite
  state/                  committed frozen research (freeze.json, holdout_verdicts.json, replay.json, ...)
  paper/                  the live paper record and dashboard.key (ignored by git, never commit)
  data_cache/, reports/   regenerable, ignored by git
```

Launch agents: `com.cryptobt.paper-bot` and `com.cryptobt.paper-dashboard`, in `~/Library/LaunchAgents/`. Their plists hold absolute paths, so each Mac writes its own with `paper install`.

## Commands

Run from `cryptobt/` with the project's Python, `../.venv/bin/python`.

Tests:

```
../.venv/bin/python -m pytest -q
../.venv/bin/python -m pytest -q tests/test_paper_transfer.py
```

Setup (`bootstrap.sh` runs from the repo root):

```
scripts/bootstrap.sh [--skip-data] [--skip-tests] [--dry-run]
../.venv/bin/python -m cryptobt setup check
../.venv/bin/python -m cryptobt setup check --no-data
../.venv/bin/python -m cryptobt download
```

Paper bot (see `docs/paper-trading.md`):

```
../.venv/bin/python -m cryptobt paper status
../.venv/bin/python -m cryptobt paper start        # clear a Stop
../.venv/bin/python -m cryptobt paper install      # writes plists, prints launchctl bootstrap lines
../.venv/bin/python -m cryptobt paper uninstall    # prints launchctl bootout and rm lines
../.venv/bin/python -m cryptobt paper export --out FILE
../.venv/bin/python -m cryptobt paper import FILE [--replace] [--allow-commit-mismatch]
```

Tishan runs these (launchd normally does), or ask first. Starting a second bot breaks the one-Mac rule, and the dashboard binds a local port:

```
../.venv/bin/python -m cryptobt paper run
../.venv/bin/python -m cryptobt paper dashboard --port 8791
```

`paper open` opens the dashboard in Chrome, logged in; `paper url` prints the link with its key. Both read the key, so only Tishan runs them, in his own Terminal:

```
../.venv/bin/python -m cryptobt paper open [--browser APP]
../.venv/bin/python -m cryptobt paper url
```

Research commands (`develop`, `select`, `validate`, `combine`, `rehearse`, `basis`, `replay`) exist for the record. `freeze` and `holdout` are one-time steps and are done; never run them.

## Working conventions

- Use TDD: write the failing test, watch it fail, then make it pass. Run the full suite before committing.
- Specs go in `docs/specs/` and plans in `docs/superpowers/plans/`.
- Tests never bind sockets and never touch the network. Inject fakes (see `paper/feed.py`, `setup_check.default_port_probe`).
- Commits end with the Co-Authored-By line for the model that made them.
- The live paper bot runs from this checkout as an editable install. Do development in a git worktree, and never switch branches or rebase in the main checkout while the bot runs.
- Keep `python -m cryptobt` importable at every commit.
- After code changes Tishan restarts both agents with `launchctl kickstart -k gui/$(id -u)/com.cryptobt.paper-bot` and the same for `com.cryptobt.paper-dashboard` (Needs you flags code that changed since start). Claude prints these commands and doesn't run them.
- Stage files by name; never `git add -A` or `git add .`.
- Plain, specific copy. No hype, no investment advice, no invented metrics.
- Sandbox notes. These need Tishan's approval or his own Terminal:
  - git writes (`git add`, `git commit`; never push without his go-ahead);
  - network access: data.binance.vision, api.coinbase.com, PyPI and github.com (the Python download);
  - binding local ports (the dashboard on 8791);
  - writing `~/Library/LaunchAgents` (so `paper install` goes to his Terminal).

## Brand

The README hero (`docs/assets/repo-hero.svg`, `.png`) and the social preview (`docs/assets/social-preview.png`) set the look. Reuse those assets; copy any new ones into `docs/assets/`.

- Palette: paper `#F8FAFC` background, navy `#0B1F33` text, teal `#14B8A6` accents, white `#FFFFFF` cards.
- Amber `#F59E0B` only for the human-approval step ("needs a human"). Nothing else is amber.
- No teal text on light backgrounds.
- Fonts: Inter for UI and headings; JetBrains Mono (tabular numbers) for figures, IDs and code.
- The four-step flow motif: Live prices, Strategy signal, Paper fills, You approve go-live.
- Light, calm and uncluttered: white cards, thin borders, 12px radius, 8px grid.
