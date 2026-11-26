# Paper-Trading Bot and Strategy Lab Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run HP trend on paper against live Coinbase prices on Tishan's Mac, with a local Strategy Lab dashboard that shows it live and can pause, resume, flatten or stop it.

**Architecture:**
- **Bot loop.** The reviewed stage 3 `BotLoop` is split into an open half and a close half, and gains pause, flatten and save/restore. The replay keeps calling both halves back to back, so its results are unchanged.
- **Live pieces.** A new `cryptobt.paper` package holds everything that touches the network:
  - a public Coinbase market-data client;
  - a live feed with the same interface as `ReplayFeed`;
  - a state store and command inbox;
  - a wall-clock runner;
  - the paper-vs-replay comparison.
- **Dashboard.** A separate `cryptobt.dashboard` package serves the Strategy Lab page on 127.0.0.1. It reads the bot's files, writes commands to the inbox, and never trades.

**Tech Stack:** Python 3.11+, pandas, numpy and requests (already dependencies), and the standard library's `http.server`. The front end is vanilla HTML/CSS/JS ported from the mock. There are no new dependencies.

**Spec:** `docs/specs/2026-11-26-paper-trading-dashboard-design.md`

**Branch:** `feat/paper-trading` (already created, design committed at 1030288).

## Global Constraints

- **Strategy and params.** `s1_hp_trend` only, with params read from `cryptobt/state/freeze.json`. Do not edit strategy, params, sizing, risk rules or capital.
- **Account.** Paper capital is $5,000 (`PAPER_CAPITAL = 5000.0`). Whole nano contracts, `GROSS_CAP` 2.0, `DAILY_LOSS_LIMIT` 3%, fees and slippage exactly as stage 3. Fills go through `SimulatedExchange` only.
- **Prices.** Coinbase perpetual-style futures `BIP-20DEC30-CDE` (BTC) and `ETP-20DEC30-CDE` (ETH), verified at startup via the products list. Only public endpoints under `https://api.coinbase.com/api/v3/brokerage/market/` are used. No API keys, no authenticated endpoints, no order endpoints anywhere.
- **Package boundary.** `cryptobt/bot/` stays network-free; the existing test `test_bot_package_has_no_network` must keep passing. All network code lives in `cryptobt/paper/coinbase.py`.
- **Timing.**
  - The open half runs once the new 15-minute candle's open is known. Orders fill at that open price.
  - The close half runs after the bar closes.
  - No retroactive fills and no look-ahead.
- **Downtime.** Missed bars are logged as downtime and never replayed. If the bot slept through 00:00 UTC, it rebalances on wake.
- **First start.** Paper day 1 is the first start. The first target comes from the latest complete daily bar and fills at the next bar's open.
- **Stale data.** A bar that is missing or has no trades is stale: the coin keeps its position and gets no orders. If the latest closed candle is more than 2 bars old, there are no orders at all, and the dashboard shows "data stale" under Needs you after 1 hour.
- **Controls.**
  - Pause: no new orders, but a 3% loss-limit flatten still happens.
  - Resume.
  - Flatten now: typed `FLATTEN`; flattens at the next bar's open, then pauses.
  - Stop bot: typed `STOP`; saves state and exits 0.
  - Every command is logged. The bot polls the inbox every 5 seconds.
  - There is no paper-to-live switch anywhere.
- **Dashboard security.**
  - Binds 127.0.0.1 only.
  - A random key lives in `cryptobt/paper/dashboard.key` with mode 0600.
  - The page needs `?key=` once, which sets an HttpOnly, SameSite=Strict cookie.
  - GET API calls need that cookie.
  - POST calls need the `X-Dashboard-Key` header and an `Origin` equal to the dashboard's own origin.
- **Comparison with the replay.**
  - The replay of the same stored bars uses the paper bot's recorded daily targets, starts from the same moment and the same $5,000, and runs with no downtime, pauses or manual actions.
  - Correlation and gap are computed over all days.
  - The amber alert fires when |gap| > 2% of starting capital ($100) and the days since it opened contain no logged downtime or manual action.
- **Process.** launchd restarts a program only after a crash (`KeepAlive` → `SuccessfulExit: false`). Paused survives restarts. `caffeinate -i -w <pid>` keeps the Mac awake while the bot runs.
- **Files.**
  - Research views read `cryptobt/state/`.
  - Paper state lives in `cryptobt/paper/`. It is gitignored and covers state, bars, events, commands and the key.
  - Default dashboard port is 8765 (`DASHBOARD_PORT`).
- **Brand.** Read `~/.claude/brand/dashboard-style.md` before any UI work.
  - Paper background, navy text, teal accents, no teal text on light backgrounds.
  - Amber appears only in the Needs you card and on the confirm buttons.
  - Inter and JetBrains Mono, embedded from `cryptobt/report/assets/`. No Google Fonts link, no `~/.claude` paths.
  - Reference mockups to port, not redesign: `docs/mockups/strategy-lab-mock.html` and `docs/mockups/paper-trading-view-mock.html`. Port the structure, never the numbers.
- **No invented figures** in any view. A metric without a real source is dropped.

## Review Focus

1. **Bot restarted mid-bar or mid-day.** It must resume with identical account, lock and pending state, and must not double-fill a bar it already opened. Pinned in Task 5 (`test_restart_mid_bar_no_double_fill`).
2. **Coinbase returns the new candle late, or not at all, within the open window.** The open half retries for up to 60 s and then marks the bar stale, so there are no orders for it. Pinned in Task 3 (`test_open_missing_after_retry_is_stale`).
3. **A command arrives while the bot is between bars, or two commands arrive at once.** Commands are applied in file order. Flatten followed by resume flattens then resumes; stop exits after saving. Pinned in Task 5 (`test_commands_applied_in_order`).
4. **A dashboard request from another website.** A cross-origin POST, or a GET without the cookie, is refused with 403 and nothing is written to the inbox. Pinned in Task 7 (`test_cross_origin_post_refused`).
5. **The Mac sleeps across 00:00 UTC while the loss-limit lock is set.** On wake the new day unlocks, the day's target is set, and the gap is logged. Pinned in Task 5 (`test_sleep_across_midnight_unlocks_and_rebalances`).

---

## File Structure

```
cryptobt/src/cryptobt/
  config.py                 + PAPER_CAPITAL, PAPER_PRODUCTS, DASHBOARD_PORT, STALE_BARS,
                              STALE_ALERT_MINUTES, OPEN_RETRY_SECONDS, COMMAND_POLL_SECONDS,
                              REPLAY_GAP_ALERT
  bot/loop.py               split step → on_bar_open/on_bar_close; pause, flatten; to_state/from_state
  bot/exchange.py           SimulatedExchange.to_state/from_state
  paper/__init__.py
  paper/coinbase.py         public market-data client (the only network module)
  paper/feed.py             LiveFeed (same interface the loop uses as ReplayFeed)
  paper/store.py            atomic state, bars, events.jsonl, command inbox
  paper/runner.py           wall-clock runner: bars, downtime, commands, stop, caffeinate
  paper/compare.py          paper vs replay of the same days
  paper/launchd.py          plist generation, install/uninstall helpers
  dashboard/__init__.py
  dashboard/app.py          socket-free request handler (routing, auth, API)
  dashboard/research.py     research-view payloads from cryptobt/state/
  dashboard/server.py       thin http.server adapter
  dashboard/static/         index.html, app.css, app.js (ported Strategy Lab)
  __main__.py               + `paper run|dashboard|install|uninstall|status`
cryptobt/tests/  test_loop_split.py test_paper_coinbase.py test_paper_feed.py test_paper_store.py
                 test_paper_runner.py test_paper_compare.py test_dashboard_app.py
                 test_dashboard_research.py test_dashboard_static.py test_paper_cli.py
docs/paper-trading.md       runbook for Tishan
.gitignore                  + cryptobt/paper/
```

Run tests from `cryptobt/` with `../.venv/bin/python -m pytest`. Tests never open sockets, because the sandbox forbids binding. The dashboard handler is tested as a plain function.

---

### Task 1: Split the bot loop; add pause, flatten and save/restore

**Files:**
- Modify: `cryptobt/src/cryptobt/bot/loop.py`, `cryptobt/src/cryptobt/bot/exchange.py`
- Test: `cryptobt/tests/test_loop_split.py` (new). All existing `test_bot_*.py` and `test_replay_pipeline.py` must pass unchanged.

**Interfaces:**
- Produces:
  - `BotLoop.on_bar_open(t: pd.Timestamp) -> None`. It covers steps 1–5 of the current `step`: set_time, mark at open, funding, day reset and target, sizing and diff, and orders at bar t's open. It reads only `open` and `stale` from `feed.bar(t)`.
  - `BotLoop.on_bar_close(t: pd.Timestamp) -> None`: mark at bar t's close, set `equity_close`, and check the loss limit.
  - `BotLoop.step(t)` is `on_bar_open(t)` followed by `on_bar_close(t)`.
  - `BotLoop.paused: bool = False`. While paused, the open half places no orders except a lock flatten; pending targets wait. On resume, pending applies at the next open.
  - `BotLoop.request_flatten() -> None`. At the next open, desired becomes all zeros and is applied as if locked, then `paused = True`.
  - `BotLoop.recorded_targets: dict[pd.Timestamp, dict[str, float]]` records each day's target as it is set.
  - `BotLoop.to_state() -> dict` and `BotLoop.restore(state: dict) -> None` are JSON-safe. They cover the day id and day, day start, locked, target, pending, the fresh flag, paused, the flatten request, the counters, the recorded targets and `_last_daily`.
  - `SimulatedExchange.to_state() -> dict` and `SimulatedExchange.from_state(state: dict, slippage_bps=..., charge_fees=True) -> SimulatedExchange` are JSON-safe. They cover cash, positions, entries, marks, fills, fees_paid and funding_paid.

- [ ] **Step 1: Write the failing tests**

```python
def test_step_equals_open_then_close():  # replay result identical to pre-split baseline
    # run replay() on make_bars(...,"15min",96*300, seed=5) with HPTrend(window=60), capital 1e5;
    # compare equity/fills to a second run that calls on_bar_open(t); on_bar_close(t) per bar
def test_pause_blocks_orders_but_not_lock_flatten():
    # hold 1 BTC (targets= injection), pause, then a -5% bar: position flattened at next open, no other fills
def test_pause_defers_rebalance_until_resume():
def test_request_flatten_closes_at_next_open_then_pauses():
def test_state_roundtrip_mid_day_resumes_identically():
    # run half the bars, to_state()+exchange.to_state() -> json.dumps/loads -> restore into new objects,
    # finish the run; fills and equity equal an uninterrupted run
def test_recorded_targets_match_record_targets():
```

- [ ] **Step 2: Run them to make sure they fail.** Run: `../.venv/bin/python -m pytest tests/test_loop_split.py -v`. Expected: FAIL, because the attributes don't exist.
- [ ] **Step 3: Implement the split and the hooks** in `loop.py` and `exchange.py`. Keep the existing step order exactly; only cut it at "orders placed" and "mark at close".
- [ ] **Step 4: Run the bot and replay suites.** Run: `../.venv/bin/python -m pytest tests/test_loop_split.py tests/test_bot_loop.py tests/test_bot_exchange.py tests/test_replay_pipeline.py -q`. Expected: all pass.
- [ ] **Step 5: Commit.** Message: `feat(bot): split loop into open and close halves; pause, flatten, save and restore`.

---

### Task 2: Public Coinbase market-data client

**Files:**
- Create: `cryptobt/src/cryptobt/paper/__init__.py`, `cryptobt/src/cryptobt/paper/coinbase.py`
- Modify: `cryptobt/src/cryptobt/config.py`, which adds the paper constants listed in File Structure:
  - `PAPER_CAPITAL = 5000.0`
  - `PAPER_PRODUCTS = {"BTCUSDT": "BIP-20DEC30-CDE", "ETHUSDT": "ETP-20DEC30-CDE"}`
  - `DASHBOARD_PORT = 8765`
  - `STALE_BARS = 2`
  - `STALE_ALERT_MINUTES = 60`
  - `OPEN_RETRY_SECONDS = 60`
  - `COMMAND_POLL_SECONDS = 5`
  - `REPLAY_GAP_ALERT = 0.02`
- Test: `cryptobt/tests/test_paper_coinbase.py`

**Interfaces:**
- Consumes: `pipeline._find_perp` and `pipeline.COINBASE`. Import both; don't copy them.
- Produces:
  - `class CoinbasePublic(session=None, base=COINBASE)` with these methods:
    - `verify_products(expected: dict[str, str]) -> dict[str, str]` raises `RuntimeError` if a product is missing or isn't perpetual-style.
    - `candles(product_id, granularity: Literal["FIFTEEN_MINUTE","ONE_DAY"], start, end) -> pd.DataFrame`. It returns open, high, low, close and volume indexed by UTC candle start, sorted. It paginates in chunks of at most 300 rows and includes the in-progress candle if Coinbase returns it.
    - `funding(product_id) -> tuple[float, pd.Timestamp] | None`. It returns the rate and next funding time from `future_product_details.perpetual_details`, or None if they're absent.
  - `class MarketDataError(Exception)` covers HTTP errors after 3 retries with backoff.

- [ ] **Step 1: Write failing tests** with a fake session that returns canned JSON (see the `_coinbase_closes` and `basis` tests in `tests/test_pipeline.py` for the response shapes):
  - `test_candles_paginates_and_sorts`
  - `test_verify_products_rejects_non_perp`
  - `test_funding_absent_returns_none`
  - `test_http_error_retries_then_raises`
  - `test_only_public_market_endpoints`, which asserts that every URL the fake session saw starts with `https://api.coinbase.com/api/v3/brokerage/market/`.

  Also add `test_paper_has_single_network_module`: in `cryptobt/paper/`, only `coinbase.py` mentions `requests`, `http` or `socket`, and no file in the package mentions `orders`, `api_key` or `/brokerage/orders`.
- [ ] **Step 2: Run them to make sure they fail.** Run `../.venv/bin/python -m pytest tests/test_paper_coinbase.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `paper/coinbase.py`** and the config constants.
- [ ] **Step 4: Run them to make sure they pass.** Same command. Expected: PASS.
- [ ] **Step 5: Commit.** Message: `feat(paper): public Coinbase market-data client`.

---

### Task 3: LiveFeed

**Files:**
- Create: `cryptobt/src/cryptobt/paper/feed.py`
- Test: `cryptobt/tests/test_paper_feed.py`

**Interfaces:**
- Consumes:
  - Task 2's `CoinbasePublic`.
  - The interface `BotLoop` uses: `symbols`, `set_time`, `bar`, `funding_due`, `daily_history`, `daily_funding`.
  - `data.load._resample`, imported.
- Produces: `class LiveFeed(client, products: dict[str, str], store=None, clock=time.time, sleep=time.sleep)`. `store` is duck-typed: any object with `append_bars(symbol, df)`. Task 4's `PaperStore` fits, and tests can pass a stub. Its methods:
  - `prime(now)` loads at least 400 daily candles (ONE_DAY) and today's 15-minute candles.
  - `wait_open(t) -> None` polls the 15-minute candles for bar t's open, retrying until `OPEN_RETRY_SECONDS` runs out. If the open never arrives, the bar is stored with `open=NaN` and `stale=True`.
  - `close_bar(t) -> None` fetches bar t's final OHLCV. A bar with no trades (missing, or volume 0) is `stale=True` with close forward-filled.
  - `bar(t)` returns the row for t: open only after `wait_open`, the full row after `close_bar`.
  - `funding_due(t)` returns the rate × 1 if a funding time from `client.funding` falls in [t, t+15m), otherwise 0. If funding is unavailable for a product, it returns 0 and sets `funding_available[product] = False`.
  - `daily_history()` returns complete days only. Day D is included once D + 1 day ≤ now. The data is the ONE_DAY history plus days completed live.
  - `daily_funding()`, `symbols`.
  - `latest_closed_age_bars(now) -> int`.
  - Stored bars are appended through `store.append_bars` when a store is given.

- [ ] **Step 1: Write failing tests** with a fake client:
  - `test_daily_history_complete_days_only`
  - `test_open_known_before_close`: `bar(t)` after `wait_open` has a finite open, and asking for the close before `close_bar` raises KeyError.
  - `test_open_missing_after_retry_is_stale`: fake clock and sleep, no candle for t, so the bar becomes NaN open and stale after 60 s.
  - `test_zero_volume_bar_is_stale`
  - `test_funding_due_only_in_containing_bar`
  - `test_funding_unavailable_returns_zero_and_flags`
  - `test_feed_drives_botloop`: a `BotLoop` on a `LiveFeed` fed synthetic candles (from `tests/synthetic.make_bars`) produces the same fills as `replay(..., targets=...)` over the same bars.
- [ ] **Step 2: Run them to make sure they fail.** Run `../.venv/bin/python -m pytest tests/test_paper_feed.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `paper/feed.py`.**
- [ ] **Step 4: Run them to make sure they pass.** Expected: PASS.
- [ ] **Step 5: Commit.** Message: `feat(paper): live Coinbase feed with the replay feed's interface`.

---

### Task 4: PaperStore, the event log and the command inbox

**Files:**
- Create: `cryptobt/src/cryptobt/paper/store.py`
- Modify: `.gitignore` (add `cryptobt/paper/`)
- Test: `cryptobt/tests/test_paper_store.py`

**Interfaces:**
- Produces: `class PaperStore(root: Path)`. The root is `cryptobt/paper` by default, and every write is atomic (temp file plus `os.replace`). Methods:
  - `save_state(d)` and `load_state() -> dict | None` use `state.json`.
  - `append_event(kind: str, **fields)` appends to `events.jsonl` with an ISO UTC `ts`. The kinds are `check`, `fill`, `target`, `downtime`, `command`, `loss_limit`, `stale`, `start` and `stop`.
  - `events(limit=None) -> list[dict]`.
  - `append_bars(symbol, df)` and `bars(symbol) -> pd.DataFrame` use `bars/<symbol>.csv`, deduplicated by index.
  - `enqueue_command(cmd: Literal["pause","resume","flatten","stop"]) -> str` writes `commands/inbox/<ns-timestamp>-<uuid>.json` and returns the id. It is used by the dashboard.
  - `take_commands() -> list[dict]`. It returns commands in filename order and moves each to `commands/done/`. It is used by the bot.
  - `key() -> str` creates `dashboard.key` with `secrets.token_urlsafe(32)` and mode 0600 if it is missing.
  - `write_snapshot(d)` and `read_snapshot()` use `snapshot.json`, which the runner writes after every check for the dashboard.

- [ ] **Step 1: Write failing tests:**
  - `test_state_roundtrip_atomic` (a crash between temp write and replace leaves the old file intact)
  - `test_commands_fifo_and_moved`
  - `test_unknown_command_rejected`
  - `test_key_created_once_mode_0600`
  - `test_bars_append_dedup`
  - `test_paper_dir_gitignored`
- [ ] **Step 2: Run them to make sure they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them to make sure they pass.**
- [ ] **Step 5: Commit.** Message: `feat(paper): state store, event log and command inbox`.

---

### Task 5: The wall-clock runner

**Files:**
- Create: `cryptobt/src/cryptobt/paper/runner.py`
- Test: `cryptobt/tests/test_paper_runner.py`

**Interfaces:**
- Consumes:
  - Task 1: `BotLoop` and its hooks, plus `SimulatedExchange` state.
  - Task 3: `LiveFeed`.
  - Task 4: `PaperStore`.
  - `pipeline._build`, with params from `state/freeze.json` manifest `s1_hp_trend`.
- Produces: `class PaperRunner(store, feed, clock=time.time, sleep=time.sleep, keep_awake=True)`:
  - `start()` loads or initializes state. On first start it sets `paper_start` and $5,000 cash, primes the feed, logs `start`, and spawns `caffeinate -i -w <pid>` when `keep_awake` is set.
  - `run_forever()` runs this cycle:
    1. Every `COMMAND_POLL_SECONDS`, apply commands.
    2. At each 15-minute boundary b: call `close_bar` and `on_bar_close` for the previous bar if it was opened, then `wait_open` and `on_bar_open` for b.
    3. Save state and write the snapshot after each half.
  - `run_once(now)` does one iteration, for tests.
  - Exit code 0 on stop.

  **Downtime.** If the last processed bar is more than one bar behind the current boundary, the runner logs `downtime(from, to, missed=n)`, skips to the current bar, and never calls the loop for the missed bars. A bar that was opened but never closed before downtime is closed using its stored final candle.

  **Stale data.** If `feed.latest_closed_age_bars(now) > STALE_BARS`, the runner skips orders: it calls `on_bar_open` with the feed reporting every coin stale. It logs `stale`.

  **Snapshot contents.** The snapshot holds the fields the Paper trading view needs:
  - status, last check and next check;
  - next rebalance;
  - day N of the paper period;
  - equity, start capital, today's return and the 3% limit;
  - positions, exposure and target;
  - paper-period stats (return, max drawdown, fees, loss-limit days, uptime %);
  - the latest 50 events;
  - the needs_you list;
  - paused, and funding availability.

- [ ] **Step 1: Write failing tests**, all with a fake clock, fake sleep and fake client:
  - `test_paper_matches_replay_without_downtime`: two simulated days give fills equal to `replay(targets=runner.loop.recorded_targets)` on the stored bars.
  - `test_first_start_enters_at_next_bar`
  - `test_restart_mid_bar_no_double_fill`
  - `test_sleep_gap_logged_not_replayed`
  - `test_sleep_across_midnight_unlocks_and_rebalances`
  - `test_commands_applied_in_order` (flatten then resume)
  - `test_stop_saves_and_exits_zero`
  - `test_paused_survives_restart`
  - `test_stale_data_places_no_orders_and_alerts_after_hour`
  - `test_snapshot_has_required_fields`
- [ ] **Step 2: Run them to make sure they fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them to make sure they pass.**
- [ ] **Step 5: Commit.** Message: `feat(paper): wall-clock runner with downtime, commands and restart`.

---

### Task 6: Paper vs replay comparison

**Files:**
- Create: `cryptobt/src/cryptobt/paper/compare.py`
- Test: `cryptobt/tests/test_paper_compare.py`

**Interfaces:**
- Consumes:
  - `bot.loop.replay(..., targets=...)`.
  - `bot.compare.tracking`.
  - `PaperStore.bars`, `events` and `load_state`.
- Produces:
  - `compare_paper(store) -> dict`. It returns `replay_equity` (a daily series as a list of [iso, value] pairs), `paper_equity` (same format), `gap_usd`, `gap_pct`, `corr`, `days`, `days_with_downtime_or_manual`, and `alert: bool`.
  - The alert rule is `abs(gap_pct) > REPLAY_GAP_ALERT` and no `downtime` or `command` event since the gap first exceeded the threshold.
  - The runner calls it once per day close and puts the result in the snapshot. Add the call to the runner in this task, with a test.

- [ ] **Step 1: Write failing tests:**
  - `test_identical_when_no_downtime`: gap 0, corr 1.
  - `test_downtime_explains_gap_no_alert`
  - `test_unexplained_gap_alerts`
  - `test_runner_snapshot_includes_comparison`
- [ ] **Steps 2–4: Red, then green.**
- [ ] **Step 5: Commit.** Message: `feat(paper): compare paper record with replay of the same days`.

---

### Task 7: Dashboard request handler, research payloads and server adapter

**Files:**
- Create: `cryptobt/src/cryptobt/dashboard/__init__.py`, `dashboard/app.py`, `dashboard/research.py`, `dashboard/server.py`
- Test: `cryptobt/tests/test_dashboard_app.py`, `cryptobt/tests/test_dashboard_research.py`

**Interfaces:**
- Produces:
  - `dashboard.app.handle(method, path, query: dict, headers: dict, body: bytes, *, store, state_dir, static_dir, port) -> tuple[int, dict, bytes]`, with these routes:
    - `GET /` needs `?key` or the cookie. A matching `?key` returns 302 to `/` with `Set-Cookie: sl_key=<key>; HttpOnly; SameSite=Strict; Path=/`.
    - `GET /static/<file>` serves files and fonts (copied from `report/assets` at serve time).
    - `GET /api/paper` returns `store.read_snapshot()`.
    - `GET /api/research` returns `research.payload(state_dir)`.
    - `POST /api/command` takes `{"cmd": ..., "confirm": ...}`. It needs the `X-Dashboard-Key` header and an Origin of `http://127.0.0.1:<port>` or `http://localhost:<port>`. `flatten` needs confirm `"FLATTEN"` and `stop` needs `"STOP"`. On success it calls `store.enqueue_command` and returns 202 with the id.
    - Anything else returns 404. Auth failures return 403 and touch nothing.
  - `dashboard.research.payload(state_dir: Path) -> dict` builds the real data for Overview, Strategies, Verdict, Data, Costs & risk and Go-live readiness. Its sources:
    - `selected.json`, `variants.jsonl`, `holdout_verdicts.json`, `replay.json` and `basis.json`;
    - config fees and risk constants;
    - a data-coverage month list from `data_cache` filenames.

    A missing file means that section is `None`. Nothing is invented.
  - `dashboard.server.serve(port=DASHBOARD_PORT, ...) -> None` is a `ThreadingHTTPServer` on `127.0.0.1` that delegates to `handle`. Socket tests aren't possible in the sandbox, so `serve` stays logic-free.

- [ ] **Step 1: Write failing tests:**
  - `test_page_requires_key`
  - `test_key_sets_strict_httponly_cookie`
  - `test_api_requires_cookie`
  - `test_cross_origin_post_refused` (403, and the inbox stays empty)
  - `test_post_without_header_refused`
  - `test_flatten_needs_typed_confirm`
  - `test_stop_needs_typed_confirm`
  - `test_pause_enqueued`
  - `test_no_live_switch_route` (any `cmd` outside the four gives 400)
  - `test_research_payload_from_real_state_shape`, using small fixture copies of the state files
  - `test_research_missing_files_are_none`
  - `test_server_binds_loopback_only`, which inspects the configured address and does not bind
- [ ] **Steps 2–4: Red, then green.**
- [ ] **Step 5: Commit.** Message: `feat(dashboard): authenticated local API and research payloads`.

---

### Task 8: Strategy Lab front end with the Paper trading view

**Files:**
- Create: `cryptobt/src/cryptobt/dashboard/static/index.html`, `app.css`, `app.js`
- Modify: `cryptobt/pyproject.toml` package-data (add `"cryptobt.dashboard" = ["static/*"]`)
- Test: `cryptobt/tests/test_dashboard_static.py`

**Interfaces:**
- Consumes: Task 7's JSON from `/api/paper` and `/api/research`, and `/api/command`.
- Produces: the page.
  - **Porting.** Port `docs/mockups/strategy-lab-mock.html`: top bar with the teal line and amber end-cap, the left rail, the cards, chips, tables and SVG charts. Remove all synthetic-data code and the "MOCK" flag.
  - **Rail.** Paper trading, Overview, Strategies, Verdict, Data, Costs & risk, Go-live readiness. The mock's "Runs & agents" view is dropped because it has no real source.
  - **Paper trading view.** Follow `docs/mockups/paper-trading-view-mock.html`, plus a Controls card:
    - Pause and Resume are plain buttons.
    - Flatten now and Stop bot each have a text input that must equal `FLATTEN` or `STOP`, enabled only then, with amber confirm buttons.
  - **Updates.** Poll `/api/paper` every 5 s. The X-Dashboard-Key for POSTs comes from a `<meta>` the server injects into `index.html` after auth.
  - **Needs you.** Rendered from `snapshot.needs_you`. It is the only amber card.

- [ ] **Step 1: Write failing static tests:**
  - `test_no_external_fonts_or_claude_paths` (no `fonts.googleapis.com`, no `~/.claude`, no `.claude/brand`)
  - `test_no_mock_flag_or_synthetic_generator` (no `MOCK`, no `rng(`, no `gen(`)
  - `test_rail_has_expected_views`
  - `test_controls_require_typed_confirm` (the JS contains the exact strings `FLATTEN` and `STOP`, and buttons start disabled)
  - `test_amber_only_in_needs_you_and_confirm`, which greps CSS rules that use `--amber`
  - `test_no_teal_text_rule` (no `color:var(--teal)` on light surfaces)
  - `test_index_served_with_injected_key_meta`, through `handle`
- [ ] **Step 2: Red.**
- [ ] **Step 3: Implement.** Read `~/.claude/brand/dashboard-style.md` first.
- [ ] **Step 4: Green.** Then, from `cryptobt/`, render `index.html` with saved JSON fixtures in the built-in browser if a local file can be opened. Otherwise list what you couldn't check visually.
- [ ] **Step 5: Commit.** Message: `feat(dashboard): Strategy Lab with live Paper trading view and controls`.

---

### Task 9: CLI, launchd install and the runbook

**Files:**
- Create: `cryptobt/src/cryptobt/paper/launchd.py`, `docs/paper-trading.md`
- Modify: `cryptobt/src/cryptobt/__main__.py`
- Test: `cryptobt/tests/test_paper_cli.py`

**Interfaces:**
- Produces:
  - **CLI:**
    - `python -m cryptobt paper run` builds `PaperRunner` with the live client and calls `run_forever`.
    - `paper dashboard [--port]` calls `serve` and prints the full URL with `?key=`.
    - `paper status` prints the snapshot summary.
    - `paper install` writes two plists and prints the `launchctl bootstrap gui/$UID …` commands for Tishan to run. It does not run them itself.
    - `paper uninstall` prints the matching `bootout` commands.
  - **Plists.** `launchd.plist(label, program_args, workdir, log_path) -> str` generates labels `com.cryptobt.paper-bot` and `com.cryptobt.paper-dashboard`, with `RunAtLoad` true and `KeepAlive` set to `{SuccessfulExit: false}`. Paths come from the repo and venv, and stdout/stderr go to `cryptobt/paper/logs/`.
  - **`docs/paper-trading.md`** is a plain-language runbook covering install, opening the dashboard, what each control does, the Mac sleep caveat, stopping and uninstalling, and that live trading is not part of this.

- [ ] **Step 1: Write failing tests:**
  - `test_plist_restarts_only_on_crash`
  - `test_plist_paths_absolute_and_no_secrets` (no key in the plist)
  - `test_install_prints_not_runs_launchctl`
  - `test_paper_subcommands_wired`
  - `test_status_without_state_is_clean_message`
- [ ] **Steps 2–4: Red, then green.** Run the full suite once. Expected: all pass, with no new warnings.
- [ ] **Step 5: Commit.** Message: `feat(paper): CLI, launchd install helpers and runbook`.

---

### Task 10: Live smoke check against Coinbase's public API

**Files:** none. Add code only if the smoke check exposes a bug; in that case stop and report BLOCKED with the diagnosis.

- [ ] **Step 1: Verify products and funding.** Run a throwaway script in `$TMPDIR` that imports `CoinbasePublic`. It calls `verify_products(PAPER_PRODUCTS)`, fetches 2 days of 15-minute candles and 400 daily candles for each product, and calls `funding` for each. The command needs `api.coinbase.com` in allowed domains. Record:
  - row counts;
  - the latest candle time;
  - whether funding is available;
  - whether the daily history covers at least 211 days.
- [ ] **Step 2: Run a short paper session.** Point the store at a temp directory (not `cryptobt/paper/`) and run `run_once` on the current boundary with `keep_awake=False`. Confirm that a snapshot is written with sane fields and that no order or authenticated endpoint was called.
- [ ] **Step 3: Write the report** with the facts above and any surprises. For example: Coinbase funding unavailable, or no in-progress candle returned. Commit nothing.
