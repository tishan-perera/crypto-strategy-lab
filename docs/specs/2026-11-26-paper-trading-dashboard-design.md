# Paper-Trading Bot and Strategy Lab Dashboard: Design

Date: 2026-11-26
Status: draft, awaiting approval

## 1. Intent and the why

HP trend (`s1_hp_trend`, frozen params `lamb=100000`, `window=180`) passed the holdout. In the stage 3 replay it needed about $5,000 to trade as designed. Tishan is willing to put $5,000 in, but HP trend has not yet traded a single day on data nobody has seen. **Paper trading is that test.** The bot runs live against real Coinbase prices with $5,000 of simulated money, simulated fills and full logging, so Tishan can watch how it behaves for weeks before any real money moves.

Tishan wants to **see and control** the system from a dashboard: the existing Crypto Strategy Lab design (a claude.ai mock), with a new "Paper trading" view. The page updates live and has controls for pausing, resuming, flattening and stopping the bot.

## 2. Goals, non-goals, anti-goals

**Goals**
- A paper bot that runs the reviewed stage 3 loop (`cryptobt.bot`) against live Coinbase perpetual-style futures prices, around the clock, on Tishan's Mac.
- A local Strategy Lab dashboard in the repo, with a live Paper trading view and the controls in section 5.
- An honest paper record, downtime included, that can be compared day by day with what the replay produces for the same days.

**Non-goals**
- Real orders on Coinbase. No code in this project sends an order to Coinbase or uses API keys.
- Hosting on a server, in the cloud, or anywhere other than the Mac.
- Alerts by email, text or chat. The dashboard is the only channel for now. Tishan may add alerts later.
- Changing the strategy, its params, sizing, risk rules or capital.

**Anti-goals: failures even if the code works**
- A paper record that hides downtime or replays missed bars as if they had been traded.
- Any dashboard path that can switch paper to live, or reach Coinbase's order API.
- A dashboard that another website in the same browser can control.
- Paper results computed differently from the replay: different targets, sizing, fills or fees for the same bars.

## 3. Constraints

- **Venue and prices.** Coinbase US perpetual-style futures, BTC and ETH nano contracts. The products are `BIP-20DEC30-CDE` and `ETP-20DEC30-CDE`, as found by the stage 1 basis check; the bot verifies them at startup. Candles and prices come from Coinbase's **public** market-data API, so no keys or account access are needed. Coinbase perp history starts mid-2025, which gives about 470 days, more than the 211 days the strategy needs.
- **Strategy inputs from Coinbase prices.** Targets are computed from Coinbase perp daily closes, not Binance. That is what a live bot would see. The research measured a gap of about 7–8 bps. The dashboard comparison against the replay therefore also uses Coinbase bars.
- **Funding.** Coinbase's perp funding rate comes from the public API if it is available there. Otherwise the bot uses Binance's public funding rate as in research, and the report says which source it used.
- **Runs on the Mac.** It is started by launchd at login and restarted on crash. It asks macOS to stay awake while it runs. On wake after missed checks it logs the gap as downtime and continues from current prices, rebalancing on wake if it slept through 00:00 UTC. It never replays missed bars.
- **Persistence.** Account state, the loss-limit lock, pending orders and every fill and event are written to `paper/` state files after each step, atomically. A restart resumes exactly.
- **Capital.** $5,000 simulated. Whole nano contracts, 2x gross cap, 3% UTC daily loss limit, fees as in stage 3: max(0.02% × notional, $0.15) + $0.10 per contract, plus 3 bps slippage.
- **Brand.** Tishan's dashboard style applies (`~/.claude/brand/dashboard-style.md`): paper background, navy text, teal accents, amber only for "needs a human", Inter and JetBrains Mono. Fonts and assets are copied into the repo, never linked from `~/.claude/`.
- **Data in the repo.** State files, logs and the dashboard's secret key stay out of git.

## 4. Approaches considered

1. **Static dashboard file rewritten each check.** The simplest option, with nothing extra to run. Rejected: it can't host controls, and controls are a requirement.
2. **Local web server, separate from the bot. Chosen by Tishan.** It gives live updates and hosts the controls. The cost is one more process, plus the security work in section 5.
3. **Push bot data to the claude.ai artifact.** Rejected: it sends trading data off the Mac for no gain.

## 5. What has been decided

### Processes
- **Two programs, both started by launchd at login:** `paper-bot` and `paper-dashboard`. The dashboard reads the bot's state files and writes commands to an inbox. It never trades and never imports the exchange.
  - If either program crashes, the other keeps running.
- **The bot's loop is the stage 3 `BotLoop` step order,** driven by wall-clock 15-minute candles:
  - fetch the latest closed candles;
  - check freshness;
  - mark;
  - apply funding;
  - reset the day;
  - compute the target at the first check after 00:00 UTC;
  - round to contracts;
  - fill at the bar's open price through `SimulatedExchange`;
  - mark at close;
  - apply the loss limit.
- **Paper fills** use the open of the 15-minute bar after the decision, the same as the replay.
- **Live timing (Claude's call).** `BotLoop.step(t)` is split into two halves:
  - `on_bar_open(t)`: mark at open, funding, day reset, target, then orders at bar t's open price. It runs a few seconds after the bar starts, once Coinbase reports the new candle's open.
  - `on_bar_close(t)`: mark at close and the loss-limit check. It runs once the bar has closed.

  `step(t)` becomes the two halves back to back, so the replay's results must stay **identical** (the existing tests prove it). Live fills therefore use the real first price of the new bar. Nothing is filled retroactively and nothing looks ahead.
- **First start (Claude's call).** Paper day 1 is the date the bot first starts. The bot sets its first target immediately from the latest complete daily bar and enters at the next bar's open, without waiting for 00:00 UTC. The comparison replay starts at the same moment.
- **Live data feed (Claude's call).** A live feed replaces `ReplayFeed` behind the same methods the loop uses. It appends closed 15-minute candles as they arrive and keeps the last 400+ days of daily bars for targets.
  - A bar that doesn't arrive, or has no trades, is marked stale. The rule is the same as the replay: a stale coin keeps its position and gets no orders.
  - If the latest closed candle is more than 2 bars old, the bot treats data as stale. It places no orders and shows "data stale" in Needs you after 1 hour.
  - Brief Coinbase maintenance windows are handled the same way.
- **Files (Claude's call).** `cryptobt/state/` holds the final frozen research results with real per-coin fees, and the dashboard's research views read from it. Paper state lives in `cryptobt/paper/`, which is gitignored.

### Controls (dashboard)
- **Pause.** No new orders. The position is held. Checks, logging and the loss limit keep running. A paused bot still flattens on a 3% breach.
- **Resume.** Trading resumes at the next check. If a rebalance was missed while paused, the bot catches up to today's target.
- **Flatten now.** Typed confirmation `FLATTEN`. The bot closes every position at the next bar's open, then pauses.
- **Stop bot.** Typed confirmation `STOP`. The bot saves state and exits cleanly. Restarting it happens from the Mac (Terminal or launchd), not from the page.
- **Excluded on purpose:** switching to live trading, and editing strategy, params, capital or risk rules.
- **The bot polls the command inbox every few seconds,** not every 15 minutes. Every command is logged with its time and appears in Recent events.

### Dashboard security
- It binds to 127.0.0.1 only.
- A random secret key is generated on first run and stored outside git. Every page and API request must carry it. The URL carries the key, and after the first load it lives in a cookie.
- State-changing requests are POSTs. They need the key in a header, and the Origin is checked, so another website open in the browser cannot press buttons.

### Dashboard content
- **Reference mockups (port these, don't redesign them):**
  - `docs/mockups/strategy-lab-mock.html` is the claude.ai Strategy Lab mock, copied into the repo. It defines the layout, the rail, the views, the cards, the chips and the chart style.
  - `docs/mockups/paper-trading-view-mock.html` is the Paper trading view Tishan saw and approved.

  Both contain made-up numbers. Port the structure and style, never the numbers. Swap the Google Fonts link for the repo's embedded fonts.
- **Strategy Lab comes into the repo** with the same layout as the claude.ai mock: navy top bar with the teal line and amber end-cap, the left rail of views, and white cards. A new **Paper trading** view is added to the rail.
- **The Paper trading view** follows the mockup Tishan saw:
  - **Status strip:** running or paused, last and next check, the rebalance countdown, and the day of the paper period.
  - **Needs you card,** amber and the only amber on the page. It shows the bot stopped, checks missed, stale data, a loss limit hit, or a gap from the replay.
  - **KPIs:** paper equity, today against the 3% limit, contracts held, and exposure against target.
  - **Equity chart:** paper equity in teal against the replay of the same days, dashed in a navy tint, with downtime bands.
  - **Recent events.**
  - **Paper-period summary:** return, worst drawdown, fees, loss-limit days, uptime, and correlation with the replay.
  - **Controls card.**
- **The other views show real results, not mock data** (Claude's call): Overview, Strategies, Verdict, Data, Costs & risk, and Go-live readiness. They read the existing state files: `selected.json`, `variants.jsonl`, `holdout_verdicts.json`, `replay.json`, `basis.json` and config fees. The "MOCK" flag is removed. Any figure that has no real source is dropped rather than invented, for example the run log's agent names.

### Comparison with the replay (Claude's call)
- **How the replay is run.** It runs on the same stored Coinbase bars, from the same start moment, from the same flat $5,000. It trades straight through with no downtime, pauses or manual flattens. So the gap between paper and replay is the cost of downtime and of Tishan's own actions, and that is the point of showing it.
- **What the comparison shows.** Correlation and the gap are computed over all days. The dashboard also lists how many days included downtime or a manual action.
- **When it becomes amber.** Needs you shows "paper and replay disagree" when the gap exceeds 2% of starting capital ($100) and the days since it opened contain no logged downtime or manual action. Unexplained drift points to a bug; explained drift is expected.

### Process details (Claude's call)
- launchd restarts a program only after a crash, so **Stop bot** really stays stopped.
- The paused state survives restarts.

## 6. Pass bar for the build
- With the clock and data source faked in tests, a paper day produces the same fills as `bot.loop.replay` on the same bars.
- Restarting mid-day resumes with identical state.
- A sleep gap is logged as downtime, with no replayed trades.
- Every control works and is logged. Flatten and Stop need the typed confirmation.
- A request without the key, or from another Origin, is refused.
- No module can reach Coinbase's authenticated or order endpoints, and a test guards this.
- The brand rules hold.

## 7. Left to the builder
- The HTTP framework. Prefer the standard library or the existing dependencies. Live updates can use Server-Sent Events or polling.
- File formats under `paper/`, and the launchd plist details. A `make`-style install and uninstall script is included.
- How replay-of-the-same-days is computed for the comparison: an incremental run of `bot.loop.replay` on the stored Coinbase bars.
- Exact Coinbase endpoints and retry and backoff behaviour for the public API.
- Testing approach. At minimum: a fake clock and fake data feed, a replay-parity test, restart, the downtime gap, controls, and security.

## 8. Open questions
- **Paper-period length and what result would justify live money.** This is Tishan's decision. The design shows days elapsed and the comparison with the replay, but sets no fixed length.
