# Crypto Strategy Backtest: Stage 3 (Coinbase Bot Replay) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replay the real bot loop for the one holdout survivor, `s1_hp_trend`, against a simulated Coinbase exchange. Run it at $500 with whole contracts, find the minimum capital at which it tracks the research harness, and re-check the 20% drawdown limit at $500.

**Architecture:** A new `cryptobt.bot` package holds the live loop and everything it talks to through interfaces.
- The loop runs on 15-minute bars: fetch data, check freshness, apply the daily loss limit, compute targets, cap leverage, diff against positions, place orders, wait for the next candle.
- `ReplayFeed` and `SimulatedExchange` stand in for the live data feed and the Coinbase connector.
- Daily targets come from the strategy's own `signals` plus the shared `size_weights`, computed on trailing data each day. These are the same calls the harness makes.
- A comparison step runs the frozen harness on the same periods, searches a capital grid, and writes a branded HTML report.

**Tech Stack:** Python 3.11+, pandas, numpy, pytest. This is the existing `cryptobt` package; no new dependencies.

**Spec:** `docs/specs/2026-11-25-crypto-strategy-backtest-design.md` (section 7 is binding; sections 3, 5 and 8 also apply).

**Branch:** create `feat/stage3-replay` from `feat/stage1-backtest` HEAD before Task 1.

## Global Constraints

- Strategy under test: `s1_hp_trend` only. Read its params from `state/freeze.json` (`manifest["s1_hp_trend"]["params"]`, currently `{"lamb": 100000.0, "window": 180}`). Never re-tune.
- Venue model: Coinbase US perpetual-style nano futures.
  - Contract sizes come from `config.COINBASE_CONTRACTS`: BTC 0.01, ETH 0.1, SOL 5, XRP 500.
  - Fees are charged in dollars per contract per side: `max(0.02% × contract notional, $0.15) + $0.10`. Use `config.COMMISSION_BPS`, `COMMISSION_MIN_USD` and `EXCHANGE_FEE_USD`.
  - Slippage is `config.SLIPPAGE_BPS` (3 bps), applied adversely to the fill price.
  - Funding uses Binance rates as the proxy. A long pays when the rate is positive, the same as the harness.
- Whole contracts only, minimum order 1 contract, venue leverage cap 10x. The research gross cap of 2.0x of equity (`config.GROSS_CAP`) must hold after rounding.
- Daily loss limit 3% (`config.DAILY_LOSS_LIMIT`). It is checked on every 15-minute bar. On breach, flatten at the next bar's open and stay flat until 00:00 UTC.
- Periods: development and validation, as the spec requires. The holdout is opened, so a third replay over `HOLDOUT` is allowed. That replay is the only one at today's contract prices, and it goes through `HoldoutGuard.is_open`.
- Starting capital $500 (`REPLAY_CAPITAL`). Capital grid for the minimum-capital search: 500, 1000, 2000, 3000, 5000, 7500, 10000, 20000, 50000, 100000. The reference run uses 1,000,000.
- "Tracks closely" (the builder's definition, stated in the report): daily-return correlation with the harness ≥ 0.95, and the absolute difference in annualized return ≤ 3 percentage points, in every replayed period.
- No code in `cryptobt.bot` may make network calls or place real orders. The only `Exchange` implementation is `SimulatedExchange`.
- The report follows Tishan's brand. Read `~/.claude/brand/dashboard-style.md` before writing it, and reuse the fonts already copied into `cryptobt/report/assets/`. Never link to `~/.claude/` paths. Amber is reserved for "needs a human"; use it only for a failed $500 drawdown re-check.

## Review Focus

1. **A target that rounds to zero contracts at $500.** A typical 15%-vol weight on BTC is worth about $150, under one $775 contract. The bot must hold 0 contracts, record the day as "target not tradable", and not error. Pinned in Task 1 (`test_small_target_rounds_to_zero`) and Task 5 (`test_untradable_days_counted`).
2. **Rounding up pushes gross leverage over 2x.** Contracts are removed from the largest-notional coin until gross ≤ 2.0 × equity. Pinned in Task 1 (`test_rounding_respects_gross_cap`).
3. **The intraday loss limit, which the daily harness could never trigger.** It must fire on 15-minute marks and resume at 00:00 UTC. Pinned in Task 5 (`test_loss_limit_fires_intraday_and_resumes`).
4. **A stale or missing 15-minute bar at the daily rebalance.** No orders for that coin on that bar. Retry on the next fresh bar the same day. Pinned in Task 5 (`test_stale_bar_defers_order`).
5. **Look-ahead through the feed.** Asking `ReplayFeed` for data after the current time raises an error, and altering future bars leaves every earlier fill unchanged. Pinned in Task 3 (`test_feed_refuses_future`) and Task 5 (`test_replay_no_lookahead`).

---

## File Structure

```
cryptobt/src/cryptobt/
  config.py                 + COINBASE_TICKS, VENUE_LEVERAGE_CAP, REPLAY_CAPITAL, CAPITAL_GRID,
                              REFERENCE_CAPITAL, TRACK_MIN_CORR, TRACK_MAX_ANN_DIFF
  bot/__init__.py
  bot/contracts.py          ContractSpec, fee_usd, round_to_tick, target_contracts
  bot/exchange.py           Exchange protocol, Fill, SimulatedExchange
  bot/feed.py               ReplayFeed (15m + funding, no future access)
  bot/targets.py            daily_target (strategy.signals + size_weights on trailing data)
  bot/loop.py               BotLoop, ReplayResult, replay()
  bot/compare.py            tracking(), min_capital()
  report/replay_html.py     branded replay report
  pipeline.py               + replay() step
  __main__.py               + `replay` command
cryptobt/tests/
  test_bot_contracts.py  test_bot_exchange.py  test_bot_feed.py  test_bot_targets.py
  test_bot_loop.py  test_bot_compare.py  test_replay_pipeline.py
docs/whats-next.md          paper-trading handover note (Task 8)
```

---

### Task 1: Contract specs, dollar fees and whole-contract rounding

**Files:**
- Modify: `cryptobt/src/cryptobt/config.py`
- Create: `cryptobt/src/cryptobt/bot/__init__.py`, `cryptobt/src/cryptobt/bot/contracts.py`
- Test: `cryptobt/tests/test_bot_contracts.py`

**Interfaces:**
- Consumes: `config.COINBASE_CONTRACTS`, `COMMISSION_BPS`, `COMMISSION_MIN_USD`, `EXCHANGE_FEE_USD`, `GROSS_CAP`.
- Produces:
  - `ContractSpec(symbol: str, size: float, tick: float)`, frozen dataclass, and `spec_for(symbol) -> ContractSpec`.
  - `fee_usd(spec, contracts: int, price: float) -> float`.
  - `round_to_tick(price, tick) -> float`.
  - `target_contracts(weights: dict[str, float], equity: float, prices: dict[str, float], gross_cap: float = GROSS_CAP) -> dict[str, int]`.

Config additions:
- `COINBASE_TICKS = {"BTCUSDT": 5.0, "ETHUSDT": 0.5, "SOLUSDT": 0.01, "XRPUSDT": 0.0001}` (per contract specs; verify before live).
- `VENUE_LEVERAGE_CAP = 10.0`, `REPLAY_CAPITAL = 500.0`, `CAPITAL_GRID = (500, 1000, 2000, 3000, 5000, 7500, 10000, 20000, 50000, 100000)`.
- `REFERENCE_CAPITAL = 1_000_000.0`, `TRACK_MIN_CORR = 0.95`, `TRACK_MAX_ANN_DIFF = 0.03`.

- [ ] **Step 1: Write the failing tests**

```python
def test_fee_usd_minimum_and_rate():
    btc = spec_for("BTCUSDT")  # 0.01 BTC
    assert fee_usd(btc, 1, 77522.6) == pytest.approx(max(775.226 * 2e-4, 0.15) + 0.10)
    assert fee_usd(btc, -3, 77522.6) == pytest.approx(3 * (max(775.226 * 2e-4, 0.15) + 0.10))
    assert fee_usd(spec_for("ETHUSDT"), 2, 2254.54) == pytest.approx(2 * 0.25)
    assert fee_usd(btc, 0, 77522.6) == 0.0

def test_round_to_tick():
    assert round_to_tick(77522.6, 5.0) == 77525.0
    assert round_to_tick(1.25137, 0.0001) == pytest.approx(1.2514)

def test_small_target_rounds_to_zero():
    # 0.3 x $500 = $150 of BTC, under one $775 contract -> 0
    assert target_contracts({"BTCUSDT": 0.3}, 500.0, {"BTCUSDT": 77522.6}) == {"BTCUSDT": 0}

def test_rounds_to_nearest_contract():
    # 0.9 x $1000 = $900 = 1.16 contracts -> 1; -1.4 x $1000 = -$1400 = -1.81 -> -2 ($1550 gross, under 2x)
    assert target_contracts({"BTCUSDT": 0.9}, 1000.0, {"BTCUSDT": 77522.6}) == {"BTCUSDT": 1}
    assert target_contracts({"BTCUSDT": -1.4}, 1000.0, {"BTCUSDT": 77522.6}) == {"BTCUSDT": -2}

def test_rounding_respects_gross_cap():
    # 0.9 BTC + 0.9 ETH of $500 ($450 each) rounds to 1 BTC ($775) + 2 ETH ($451) = 2.45x > 2x;
    # drop from the largest notional (BTC)
    out = target_contracts({"BTCUSDT": 0.9, "ETHUSDT": 0.9}, 500.0,
                           {"BTCUSDT": 77522.6, "ETHUSDT": 2254.54})
    gross = abs(out["BTCUSDT"]) * 775.226 + abs(out["ETHUSDT"]) * 225.454
    assert gross <= 2.0 * 500.0
    assert out == {"BTCUSDT": 0, "ETHUSDT": 2}

def test_nan_weight_or_price_is_zero():
    assert target_contracts({"BTCUSDT": float("nan")}, 1e6, {"BTCUSDT": 77522.6}) == {"BTCUSDT": 0}
    assert target_contracts({"BTCUSDT": 0.5}, 1e6, {"BTCUSDT": float("nan")}) == {"BTCUSDT": 0}
```

- [ ] **Step 2: Run them to make sure they fail**

Run: `../.venv/bin/python -m pytest tests/test_bot_contracts.py -v` (from `cryptobt/`). Expected: FAIL, module `cryptobt.bot` not found.

- [ ] **Step 3: Implement `cryptobt/bot/contracts.py` and the config constants**

`target_contracts` rounds `w × equity / (size × price)` to the nearest integer, with ties away from zero. While gross notional exceeds `gross_cap × equity`, it removes one contract from the coin with the largest absolute notional.

- [ ] **Step 4: Run the tests and make sure they pass**

Run: `../.venv/bin/python -m pytest tests/test_bot_contracts.py tests/test_config.py -v`. Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add cryptobt/src/cryptobt/config.py cryptobt/src/cryptobt/bot cryptobt/tests/test_bot_contracts.py
git commit -m "feat(bot): Coinbase nano contract specs, dollar fees, whole-contract rounding"
```

---

### Task 2: Exchange interface and SimulatedExchange

**Files:**
- Create: `cryptobt/src/cryptobt/bot/exchange.py`
- Test: `cryptobt/tests/test_bot_exchange.py`

**Interfaces:**
- Consumes: Task 1 (`ContractSpec`, `spec_for`, `fee_usd`, `round_to_tick`), `config.SLIPPAGE_BPS`, `VENUE_LEVERAGE_CAP`.
- Produces:
  - `Fill(ts: pd.Timestamp, symbol: str, contracts: int, price: float, fee: float)`, frozen dataclass.
  - `class OrderRejected(Exception)`.
  - `Exchange` (typing Protocol), with these methods:
    - `positions() -> dict[str, int]`
    - `equity() -> float`
    - `mark(prices: dict[str, float]) -> None`
    - `apply_funding(rates: dict[str, float]) -> float`
    - `place_market_order(ts, symbol, contracts: int, ref_price: float) -> Fill`
  - `SimulatedExchange(cash: float, symbols: Sequence[str], slippage_bps: float = SLIPPAGE_BPS, charge_fees: bool = True)` implements `Exchange`. Its attributes `fills: list[Fill]`, `fees_paid: float` and `funding_paid: float` are public.

Accounting rules:
- Equity = cash + Σ contracts × size × (mark − entry).
- Realized PnL moves to cash on reduce or flip, using a weighted average entry price.
- The fill price is `round_to_tick(ref × (1 ± slippage))`: adverse, so buys pay up.
- The fee is debited from cash.
- Funding is debited as Σ contracts × size × mark × rate. A long pays a positive rate.
- An order is rejected if post-trade gross notional > `VENUE_LEVERAGE_CAP × equity`.

- [ ] **Step 1: Write the failing tests**

```python
def test_buy_then_sell_round_trip_costs_fees_and_slippage():
    ex = SimulatedExchange(1000.0, ["BTCUSDT"])
    ex.place_market_order(T0, "BTCUSDT", 1, 50_000.0)
    ex.mark({"BTCUSDT": 50_000.0})
    ex.place_market_order(T1, "BTCUSDT", -1, 50_000.0)
    assert ex.positions() == {"BTCUSDT": 0}
    fees = 2 * (max(500 * 2e-4, 0.15) + 0.10)
    slip = 0.01 * (round_to_tick(50_015.0, 5.0) - round_to_tick(49_985.0, 5.0))
    assert ex.equity() == pytest.approx(1000.0 - fees - slip)
    assert ex.fees_paid == pytest.approx(fees)

def test_mark_to_market_long_and_short():
    ex = SimulatedExchange(1000.0, ["ETHUSDT"], slippage_bps=0.0)
    ex.place_market_order(T0, "ETHUSDT", -2, 2000.0)
    ex.mark({"ETHUSDT": 1900.0})
    assert ex.equity() == pytest.approx(1000.0 - 2 * 0.25 + 2 * 0.1 * 100.0)

def test_flip_realizes_pnl_at_average_entry():
    ex = SimulatedExchange(10_000.0, ["SOLUSDT"], slippage_bps=0.0)
    ex.place_market_order(T0, "SOLUSDT", 2, 100.0)
    ex.place_market_order(T1, "SOLUSDT", -3, 110.0)  # close 2 at +10, open 1 short at 110
    ex.mark({"SOLUSDT": 110.0})
    assert ex.positions() == {"SOLUSDT": -1}
    assert ex.equity() == pytest.approx(10_000.0 + 2 * 5 * 10.0 - ex.fees_paid)

def test_funding_long_pays_positive_rate():
    ex = SimulatedExchange(1000.0, ["BTCUSDT"], slippage_bps=0.0)
    ex.place_market_order(T0, "BTCUSDT", 1, 50_000.0)
    ex.mark({"BTCUSDT": 50_000.0})
    paid = ex.apply_funding({"BTCUSDT": 0.0001})
    assert paid == pytest.approx(500.0 * 0.0001)
    assert ex.funding_paid == pytest.approx(paid)

def test_order_over_venue_leverage_rejected():
    ex = SimulatedExchange(100.0, ["BTCUSDT"])
    with pytest.raises(OrderRejected):
        ex.place_market_order(T0, "BTCUSDT", 3, 50_000.0)  # $1500 > 10 x $100
    assert ex.positions() == {"BTCUSDT": 0} and ex.fills == []

def test_simulated_exchange_satisfies_protocol():
    assert isinstance(SimulatedExchange(1.0, ["BTCUSDT"]), Exchange)
```

`T0`/`T1` are module-level UTC timestamps. `Exchange` is decorated `@runtime_checkable`.

- [ ] **Step 2: Run them to make sure they fail.** Run: `../.venv/bin/python -m pytest tests/test_bot_exchange.py -v`. Expected: FAIL (import error).
- [ ] **Step 3: Implement `cryptobt/bot/exchange.py`** per the interfaces and rules above.
- [ ] **Step 4: Run the tests and make sure they pass.** Same command. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add cryptobt/src/cryptobt/bot/exchange.py cryptobt/tests/test_bot_exchange.py
git commit -m "feat(bot): Exchange interface and simulated Coinbase exchange"
```

---

### Task 3: ReplayFeed

**Files:**
- Create: `cryptobt/src/cryptobt/bot/feed.py`
- Test: `cryptobt/tests/test_bot_feed.py`

**Interfaces:**
- Consumes: bars in the `load_bars` format (columns `open, high, low, close, volume, stale` on a shared UTC 15-minute grid) and the `load_funding` format.
- Produces:
  - `class FutureDataRequested(Exception)`.
  - `ReplayFeed(bars15: dict[str, pd.DataFrame], funding: dict[str, pd.Series])`, with attribute `index: pd.DatetimeIndex` (the 15-minute grid) and these methods:
    - `set_time(t: pd.Timestamp)` sets the current bar.
    - `history(until: pd.Timestamp) -> dict[str, pd.DataFrame]` returns 15-minute bars with index ≤ `until`. It raises `FutureDataRequested` if `until` > current time.
    - `daily_history() -> dict[str, pd.DataFrame]` returns complete daily bars only: a day appears once its last 15-minute bar is strictly before the current bar. It is resampled with the same rules as `data.load._resample`; reuse that function, don't copy it.
    - `bar(t) -> dict[str, pd.Series]` returns the 15-minute row at `t ≤ now`.
    - `funding_due(t) -> dict[str, float]` returns `align_funding` values for bar `t`.
    - `daily_funding() -> dict[str, pd.Series]` returns raw funding stamped before the current time.

- [ ] **Step 1: Write the failing tests**, using `synthetic.make_bars(["BTCUSDT","ETHUSDT"], "15min", 96*5)`:
  - `test_feed_refuses_future`: after `set_time(index[100])`, calling `history(index[101])` raises `FutureDataRequested`. `history(index[100])` has 101 rows.
  - `test_daily_history_only_complete_days`: at `index[96*2 + 10]` the daily frame has exactly 2 rows. At `index[96*3 - 1]` (the last bar of day 3) it has 2. At `index[96*3]` it has 3, and day 3's `close` equals 15-minute `close` at `index[96*3-1]`.
  - `test_daily_history_matches_load_resample`: at the final bar, `daily_history()` equals `data.load._resample(full_bars, "1D")` minus the last (incomplete) day.
  - `test_funding_due_matches_align_funding`: Σ over all bars of `funding_due` equals Σ of `align_funding(rates, index)`.
- [ ] **Step 2: Run them to make sure they fail.** Run: `../.venv/bin/python -m pytest tests/test_bot_feed.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `cryptobt/bot/feed.py`.** Precompute the daily frame once. `daily_history` slices it by the day boundary of the current time, so it stays fast.
- [ ] **Step 4: Run the tests and make sure they pass.** Same command. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add cryptobt/src/cryptobt/bot/feed.py cryptobt/tests/test_bot_feed.py
git commit -m "feat(bot): replay data feed that refuses future data"
```

---

### Task 4: Live daily target computation

**Files:**
- Create: `cryptobt/src/cryptobt/bot/targets.py`
- Test: `cryptobt/tests/test_bot_targets.py`

**Interfaces:**
- Consumes: `Strategy` from `strategies.base`, and `pipeline.size_weights(strategy, signals, bars)` (import it; don't copy it).
- Produces:
  - `TRAILING_DAYS = 400`.
  - `daily_target(strategy, daily_bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> dict[str, float]` returns the target weight row for the last complete daily bar. It computes from only the last `TRAILING_DAYS` daily bars, the way the live bot would. NaN maps to 0.0.
  - `trailing_days_needed(strategy) -> int` returns `window + 31`, the HP window plus the 30-day vol lookback plus 1 for `diff`. `daily_target` raises `ValueError` if `TRAILING_DAYS` is less than that.

- [ ] **Step 1: Write the failing tests**
  - `test_live_target_equals_harness_weights`: use `HPTrend(lamb=1e5, window=60)` on `make_bars(["BTCUSDT","ETHUSDT"], "1D", 600)`. Compute the harness weights once over the full history: `size_weights(s, s.signals(bars, {}), bars)`. For every day d from 200 to 599, `daily_target` called on bars truncated to `[:d+1]` must equal harness row d, to 1e-12.
  - `test_target_zero_before_warmup`: with fewer than `window + 31` days, every weight is 0.0.
  - `test_trailing_too_short_raises`: `HPTrend(window=380)` raises `ValueError`.
- [ ] **Step 2: Run them to make sure they fail.** Run: `../.venv/bin/python -m pytest tests/test_bot_targets.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `cryptobt/bot/targets.py`.**
- [ ] **Step 4: Run the tests and make sure they pass.** Same command. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add cryptobt/src/cryptobt/bot/targets.py cryptobt/tests/test_bot_targets.py
git commit -m "feat(bot): live daily targets from the strategy's own signal and sizing code"
```

---

### Task 5: The bot loop and replay

**Files:**
- Create: `cryptobt/src/cryptobt/bot/loop.py`
- Test: `cryptobt/tests/test_bot_loop.py`

**Interfaces:**
- Consumes:
  - Task 1: `target_contracts`, `spec_for`.
  - Task 2: `Exchange`, `SimulatedExchange`, `OrderRejected`.
  - Task 3: `ReplayFeed`.
  - Task 4: `daily_target`.
  - Config: `DAILY_LOSS_LIMIT`, `GROSS_CAP`.
- Produces:
  - `ReplayResult` dataclass with these fields:
    - `equity: pd.Series` (15-minute marks, dollars)
    - `daily_returns: pd.Series` (UTC-day close-to-close)
    - `fills: list[Fill]`
    - `fees_paid: float`, `funding_paid: float`
    - `contracts: pd.DataFrame` (contracts held per 15-minute bar)
    - `intended_gross: pd.Series`, `actual_gross: pd.Series` (daily, as multiples of equity)
    - `untradable_days: int` (days with a non-zero target weight but 0 contracts in every coin)
    - `loss_limit_days: int`
    - `rejected_orders: int`
  - `BotLoop(strategy, feed: ReplayFeed, exchange: Exchange)` with method `step(t: pd.Timestamp) -> None`.
  - `replay(strategy, bars15, funding, capital: float, start: pd.Timestamp, end_exclusive: pd.Timestamp | None, targets: dict[pd.Timestamp, dict[str, float]] | None = None, exchange_factory=SimulatedExchange) -> ReplayResult`. Pass `targets` to reuse the daily targets recorded by an earlier run. They do not depend on capital, so the capital sweep reuses them.
  - `record_targets(strategy, bars15, funding, start, end_exclusive) -> dict[pd.Timestamp, dict[str, float]]` (day → target).

`BotLoop.step(t)` runs these steps for each 15-minute bar, in the skeleton order:
1. Mark the exchange at bar t's open, then apply `funding_due(t)`.
2. If the UTC day changed: reset the day's start equity and unlock trading. If a new complete daily bar exists, get today's target from `daily_target` or from the recorded targets, and set `pending = True`.
3. If locked by the loss limit, the desired position is all zeros. Otherwise, while pending, the desired position is `target_contracts(target, equity, opens)`.
4. Freshness: skip a coin whose bar t is stale or has a NaN open. Its order stays pending for the next bar.
5. Diff desired against `positions()` and place market orders at bar t's open, the same next-bar-open fill as the harness. Clear `pending` once every coin is filled. Count each `OrderRejected` and carry on.
6. Mark at bar t's close. If the day's return is ≤ −`DAILY_LOSS_LIMIT`, lock until 00:00 UTC and flatten on the next bar.

- [ ] **Step 1: Write the failing tests** on synthetic 15-minute bars. `make_bars` gives `stale`; build deterministic price paths where noted.
  - `test_whole_contracts_only`: every value in `res.contracts` is an integer, and every `Fill.contracts` is a non-zero int.
  - `test_orders_only_on_change`: with a constant target over 5 days at constant prices, there is exactly one fill per coin.
  - `test_untradable_days_counted`: at $500 with a BTC target weight of 0.1, no contracts are ever held and `untradable_days` equals the number of target days.
  - `test_loss_limit_fires_intraday_and_resumes`: hold 1 BTC on $1000, with price falling 5% between 10:00 and 10:15 UTC on day 2. The position is flat from 10:30 to 23:45. It is re-entered at the first fresh bar of day 3. `loss_limit_days == 1`.
  - `test_stale_bar_defers_order`: if the 00:00 bar on rebalance day is stale for ETH, the ETH fill happens at 00:15 and BTC's at 00:00.
  - `test_gross_cap_after_rounding`: `actual_gross` ≤ 2.0 + 1e-9 on every day.
  - `test_replay_no_lookahead`: replace every 15-minute bar after time T with random data. Every fill with `ts ≤ T` and the equity at or before T must be unchanged.
  - `test_recorded_targets_reused`: `replay(..., targets=record_targets(...))` gives the same result as `replay(...)` without them.
  - `test_large_capital_tracks_harness`: on `make_bars(["BTCUSDT","ETHUSDT"], "15min", 96*500, seed=3)` with `HPTrend(window=60)` at $1e9, take the replay's daily returns and the harness `run_backtest` on the 1D bars with zero costs and zero funding. Both runs have zero fees and slippage, and the loss limit is off in both. `replay` takes an `exchange_factory` keyword for tests (default `SimulatedExchange`). Pass `lambda cash, syms: SimulatedExchange(cash, syms, slippage_bps=0, charge_fees=False)`. Monkeypatch `cryptobt.bot.loop.DAILY_LOSS_LIMIT` to 1.0 and pass `daily_loss_limit=1.0` to `run_backtest`. Over days 200 to 499, the daily-return correlation should be ≥ 0.99.
- [ ] **Step 2: Run them to make sure they fail.** Run: `../.venv/bin/python -m pytest tests/test_bot_loop.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `cryptobt/bot/loop.py`.**
- [ ] **Step 4: Run the tests and make sure they pass.** Same command. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add cryptobt/src/cryptobt/bot/loop.py cryptobt/tests/test_bot_loop.py
git commit -m "feat(bot): 15-minute bot loop with loss limit, freshness check and replay"
```

---

### Task 6: Tracking metrics and minimum-capital search

**Files:**
- Create: `cryptobt/src/cryptobt/bot/compare.py`
- Test: `cryptobt/tests/test_bot_compare.py`

**Interfaces:**
- Consumes: `engine.metrics.daily_returns`, `max_drawdown`, `total_return`, `daily_sharpe`; config `TRACK_MIN_CORR`, `TRACK_MAX_ANN_DIFF`, `CAPITAL_GRID`.
- Produces:
  - `Tracking(corr: float, ann_return_replay: float, ann_return_harness: float, ann_diff: float, tracks: bool)`, a dataclass.
  - `tracking(replay_daily: pd.Series, harness_daily: pd.Series) -> Tracking` aligns the two on common days and annualizes with 365 days.
  - `min_capital(results: dict[float, dict[str, Tracking]]) -> float | None` returns the smallest capital where every period tracks. It returns None if none do.

- [ ] **Step 1: Write the failing tests**
  - `test_identical_series_track`: corr 1.0, ann_diff 0, `tracks=True`.
  - `test_low_correlation_fails`: a series against independent noise gives `tracks=False`.
  - `test_return_gap_fails`: the same series plus a constant +0.02%/day (about 7.6% a year) gives `ann_diff > 0.03` and `tracks=False`.
  - `test_min_capital_picks_smallest_all_periods`: given {500: {dev: F, val: T}, 1000: {dev: T, val: T}, 2000: {dev: T, val: T}}, the result is 1000. All False gives None.
- [ ] **Step 2: Run them to make sure they fail.** Run: `../.venv/bin/python -m pytest tests/test_bot_compare.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement `cryptobt/bot/compare.py`.**
- [ ] **Step 4: Run the tests and make sure they pass.** Same command. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add cryptobt/src/cryptobt/bot/compare.py cryptobt/tests/test_bot_compare.py
git commit -m "feat(bot): replay-vs-harness tracking and minimum-capital search"
```

---

### Task 7: `replay` pipeline step, CLI and branded report

**Files:**
- Modify: `cryptobt/src/cryptobt/pipeline.py` (add `replay`, add `Paths.replay`), `cryptobt/src/cryptobt/__main__.py`
- Create: `cryptobt/src/cryptobt/report/replay_html.py`
- Test: `cryptobt/tests/test_replay_pipeline.py`

**Interfaces:**
- Consumes:
  - Tasks 1–6.
  - From the pipeline: `HoldoutGuard`, `_build`, `evaluate(strategy, period, _one_x(), guard, cache)` for the harness reference, `load_bars(symbols, "15min", cache)`, `load_funding`.
  - From the report: `report/html.py` helpers (`_font_css`, `_line_chart`, `_esc`, `_pct`, `_num`), imported and not copied.
- Produces:
  - `pipeline.replay(root: Path, strategy_name: str = "s1_hp_trend", git_info=None) -> dict`, which writes `state/replay.json` and `reports/replay/report.html`.
  - CLI: `python -m cryptobt replay [--strategy NAME]`.
  - `write_replay_report(data: ReplayReport, out_dir: Path) -> Path`, plus a `ReplayReport` dataclass holding the fields the report shows.

Behaviour of `replay`:
- **Refusals.** It refuses with a `PipelineError` if:
  - `state/freeze.json` is missing ("freeze first"), or the freeze is tampered with (use `HoldoutGuard`'s check);
  - the strategy did not pass the holdout (`holdout_verdicts.json` label ≠ "pass");
  - the strategy is not in the freeze manifest.
- **Periods.** It replays DEV and VALIDATION, plus HOLDOUT only if `guard.is_open`.
- **Targets.** It records targets once per period with `record_targets`, then replays at `REFERENCE_CAPITAL` and at each `CAPITAL_GRID` value.
- **Per run, it reports:**
  - total return, daily Sharpe and max drawdown;
  - fees and funding paid in dollars;
  - untradable days;
  - mean intended and actual gross;
  - loss-limit days;
  - rejected orders;
  - `Tracking` against the harness for the same period.
- **`state/replay.json` keys:**
  - `strategy`, `params`, `periods`, `runs`, `min_capital`;
  - `reference_tracks`;
  - `drawdown_500_ok` (max drawdown ≤ `MAX_DRAWDOWN_LIMIT` in every period at $500);
  - `commit`.
- **Report contents:**
  - a headline: $500 drawdown pass or fail, the minimum capital, and whether the reference run tracks;
  - a table of capital against period;
  - equity curves for $500, the minimum capital and the harness, per period;
  - the "tracks closely" definition, quoted;
  - notes: tick sizes to verify against Coinbase, the funding proxy, the fee rule, and that daily targets were recomputed live each day.
- **Amber.** The amber banner appears only when `drawdown_500_ok` is False.
- **Reference gap.** If the reference run does not track, the report says "replay and harness disagree at large capital: explain before paper trading". It uses the neutral style, not amber.

- [ ] **Step 1: Write the failing tests**, using the existing pipeline test fixtures (synthetic `data_cache`, `fake_git`) and a short capital grid monkeypatched to `(500, 1e5)`:
  - `test_replay_refused_before_freeze`: exit code 1, the error message contains "freeze first", and no `replay.json` is written.
  - `test_replay_refused_for_non_survivor`: when the holdout verdict is "fail", the error contains "did not pass the holdout".
  - `test_replay_writes_state_and_report`: after a full synthetic run (develop, select, validate, combine, freeze, holdout, with the s1 verdict forced to "pass"), `replay.json` has a run for each grid capital and each period, and `min_capital` is either a grid value or null. The report contains "$500", "Minimum capital", the tracking definition text, and the font CSS. It contains no `~/.claude` string.
  - `test_amber_only_on_failed_drawdown`: the report has the amber class iff `drawdown_500_ok` is False. Toggle it with a monkeypatched `MAX_DRAWDOWN_LIMIT`.
  - `test_bot_package_has_no_network`: no file under `cryptobt/bot/` contains the strings `requests`, `urllib`, `http`, `socket` or `api.coinbase`.
- [ ] **Step 2: Run them to make sure they fail.** Run: `../.venv/bin/python -m pytest tests/test_replay_pipeline.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `pipeline.replay`, the CLI command and `report/replay_html.py`. Read `~/.claude/brand/dashboard-style.md` first.
- [ ] **Step 4: Run the full suite.** Run: `../.venv/bin/python -m pytest -q`. Expected: all pass, with no warnings other than the known `OMP` line.
- [ ] **Step 5: Commit**

```bash
git add cryptobt/src/cryptobt/pipeline.py cryptobt/src/cryptobt/__main__.py cryptobt/src/cryptobt/report/replay_html.py cryptobt/tests/test_replay_pipeline.py
git commit -m "feat: replay command compares the bot loop with the harness and finds minimum capital"
```

---

### Task 8: Real-data replay and the paper-trading handover note

**Files:**
- Create: `docs/whats-next.md`
- No code changes. If the real run exposes a bug, stop and report it. Don't patch it in this task.

- [ ] **Step 1: Run the replay on real data.** From `cryptobt/`, run `../.venv/bin/python -m cryptobt replay`. Expected: it prints the minimum capital, the $500 drawdown result and the reference tracking result, then writes `reports/replay/report.html`.
- [ ] **Step 2: Check the reference run.** If `reference_tracks` is false, find which period and why: loss-limit days, untradable days, funding or fees. Write that up in the task report. This is the spec's "large gap must be explained before paper trading".
- [ ] **Step 3: Write `docs/whats-next.md`** (one page, plain language). It covers:
  - the $500 result and the minimum capital, with the replay numbers;
  - what paper trading needs: Coinbase Advanced Trade API keys with futures access, futures enabled on the account, confirmed tick sizes and the fee tier from a real order preview, and a real `Exchange` connector behind the same interface;
  - position sizing at the user's chosen capital;
  - the forward paper-trading period as the true second unseen test;
  - a reminder that the venue requires NY residency checks before going live.
  
  Use only numbers produced by the run. Invent nothing.
- [ ] **Step 4: Commit**

```bash
git add docs/whats-next.md
git commit -m "docs: stage 3 replay results and paper-trading handover"
```
