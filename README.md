![Crypto Strategy Lab: live prices, strategy signal, paper fills, you approve go-live. Paper trading only, no real orders.](docs/assets/repo-hero.svg)

AI-built research harness and paper-trading bot for crypto perpetual futures. Paper only.

![status: paper trading](https://img.shields.io/badge/status-paper_trading-14B8A6?labelColor=0B1F33)
![tests: 625 passing](https://img.shields.io/badge/tests-625_passing-14B8A6?labelColor=0B1F33)
![repo: private](https://img.shields.io/badge/repo-private-14B8A6?labelColor=0B1F33)

## What it is

A strategy lab built with Claude Code: it researched candidate strategies on Binance futures history, froze one, tested it once on held-out data, and replayed it through the same bot loop that would trade live. That frozen strategy now paper trades on live public Coinbase prices, with a local dashboard and a human approval step before anything could ever go live.

## Guardrails

- **No real orders.** The bot trades pretend money on a simulated exchange. There is no connector to a real exchange.
- **No API keys.** It reads Coinbase's public market data only. No login, no credentials.
- **Frozen strategy.** The settings that passed the holdout are committed in `cryptobt/state/` and checked by sha256. Nothing re-tunes them.
- **Dashboard locked to this Mac.** It listens on 127.0.0.1 only and needs a key that never leaves the machine.
- **One Mac at a time.** The paper record moves between Macs through a checked export and import; it never runs in two places.
- **Fixed paper test.** The 8-week (56-day) paper test and its pass checks were set in advance in `cryptobt/paper_protocol.json`, which is checked by sha256. At the end the dashboard asks for a review.
- **A human decides.** Going live is not built. It would need Tishan's explicit approval, and the steps it would take are listed in [docs/whats-next.md](docs/whats-next.md).

## How it works

1. **Research.** Candidate strategies are developed and validated on 2021–2024 Binance data, with every variant logged.
2. **Freeze.** The chosen strategy and its settings are frozen and hashed before the holdout opens.
3. **Holdout.** The unseen period (2025-01 to 2026-10) is opened once and judged against a fixed pass bar.
4. **Stage 3 replay.** The survivor, `s1_hp_trend`, is replayed through the 15-minute bot loop on a simulated Coinbase nano-futures exchange, with whole contracts and published fees.
5. **Paper.** The same bot loop runs on live Coinbase prices under launchd, with pretend money.

## Results

From the committed research in [`cryptobt/state/`](cryptobt/state/) and the write-up in [docs/whats-next.md](docs/whats-next.md):

- **Holdout:** `s1_hp_trend` returned +41.7% with a Sharpe of 1.35 over 2025-01 to 2026-10, while buying and holding BTC lost 17.4% (`holdout_verdicts.json`).
- **The bot loop matches the research.** At $1,000,000, where contract rounding doesn't matter, the replay made +41.6% on the holdout (`replay.json`).
- **Minimum capital is $5,000.** That is the smallest amount on the tested grid where the replay tracks the backtest in every period (`replay.json`).

These are research and replay figures, not a forecast and not investment advice. The paper period is the real forward test. See [docs/whats-next.md](docs/whats-next.md) for the full table and caveats.

## Quick start

Clone the repo, open Claude Code in it, paste the repo link and say **"set this up"**. The `rebuild-crypto-bot` skill rebuilds the install, or moves the live paper record from another Mac, and stops at every step that needs you.

To do it by hand, follow [docs/setup.md](docs/setup.md).

## Repo map

```
cryptobt/src/cryptobt/   the package: research pipeline, bot loop, paper runner, dashboard
cryptobt/tests/          pytest suite
cryptobt/state/          committed frozen research (freeze, holdout verdicts, replay)
scripts/bootstrap.sh     rebuild in one go, ending with setup check
docs/                    runbooks, results, specs, plans, brand assets
CLAUDE.md                guide for Claude Code in this repo
```

## Docs

- [docs/setup.md](docs/setup.md): rebuild on a new Mac, or move the paper bot
- [docs/paper-trading.md](docs/paper-trading.md): running the paper bot and dashboard
- [docs/whats-next.md](docs/whats-next.md): stage 3 replay results and what live trading would need
- [docs/specs/](docs/specs/): design specs
- [docs/superpowers/plans/](docs/superpowers/plans/): implementation plans
- [CLAUDE.md](CLAUDE.md): hard rules and commands for Claude Code
