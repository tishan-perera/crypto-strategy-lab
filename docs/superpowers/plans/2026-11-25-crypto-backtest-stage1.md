# Crypto Strategy Backtest: Stage 1 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Python research harness that tests five crypto strategies and two baselines on free Binance data. It applies Coinbase-like costs and monthly retraining, then gives a single, final pass/fail verdict on a holdout period that is opened once.

**Architecture:** Each strategy turns bars into raw signals in [-1, 1], decided at bar close. A shared layer converts signals into volatility-targeted weights. A shared engine fills at the next bar's open and applies fees, slippage, funding and a 3% daily loss limit. Gates, a holdout guard, signal combination and a branded HTML report sit on top. Stage 3 (replaying the Coinbase bot) is **out of scope** and gets its own plan after the verdict.

**Tech Stack:** Python 3.11+, pandas, numpy, scipy, statsmodels (HP filter), scikit-learn (kNN, naive helpers), PyTorch CPU (S3), requests, pytest. Packaged with `pyproject.toml` (src layout), run with `python -m cryptobt`.

**Spec:** `docs/specs/2026-11-25-crypto-strategy-backtest-design.md`

## Global Constraints

- Symbols: `BTCUSDT`, `ETHUSDT`, `SOLUSDT`, `XRPUSDT` (Binance USDT-margined perpetuals). These stand in for Coinbase's BTC/ETH/SOL/XRP perpetual-style futures.
- Data source: `https://data.binance.vision/data/futures/um/monthly/` (`klines/{SYM}/15m/` and `fundingRate/{SYM}/`), from 2021-01 to the latest complete month. Free data only.
- Periods: development 2021-01-01 → 2023-12-31; validation 2024-01-01 → 2024-12-31; holdout 2025-01-01 → latest data.
- Regimes: Bull 2021-01-01 → 2021-11-30; Bear 2021-12-01 → 2022-12-31; Recovery/chop 2023-01-01 → 2024-12-31.
- Sizing: 15% annualized volatility target per strategy, equal risk per coin, trailing volatility from past data only, 2.0x gross cap. Never tuned per strategy.
- Daily loss limit 3%: once the UTC-day return reaches -3%, go flat for the rest of that UTC day.
- Fills: signal decided at the close of bar t, position held from the open of t+1.
- Costs: taker fee and slippage in basis points, plus funding. Re-run every strategy at 2x costs.
- Retraining: monthly walk-forward. Train only on data strictly before the retrain date. Normalize using training-window statistics only.
- Pass bar: drawdown at most 20%; profitable after costs on holdout; Sharpe above BTC buy-and-hold and above the MA baseline on holdout; still profitable without its best month; profitable in at least 2 of 3 regimes; passes at 2x costs (otherwise "fragile", not passed); variant count and deflated Sharpe reported.
- Validation gate: unprofitable after costs on 2024, or drawdown above 20% → killed. No retries.
- Holdout: opened once for all strategies plus the combination, after a freeze. A re-run is allowed only as "holdout re-run after fix" with a logged reason.
- No code in this plan places orders or needs exchange API keys.
- Report styling follows Tishan's brand: read `~/.claude/brand/dashboard-style.md` before writing the report. **Copy** the fonts and any assets into `cryptobt/report/assets/`, and never link to `~/.claude/` paths.

## Review Focus

1. **Missing bars from Binance outages.** Gaps must be reindexed onto the full bar grid with prices forward-filled, flagged as stale, and no new trades placed on stale bars. Pinned in Task 2 (`test_gaps_reindexed_and_flagged`) and Task 4 (`test_no_trade_on_stale_bar`).
2. **Coins listed after 2021 (shorter SOL/XRP history).** Before listing, values are NaN, giving a zero position and no error. Pinned in Task 2 (`test_late_listing_is_nan_not_error`) and Task 4 (`test_nan_prices_mean_zero_position`).
3. **Funding timestamps that don't sit on the bar grid** (Binance settles at 00/08/16 UTC, sometimes a few ms off). They're assigned to the bar containing the timestamp. Pinned in Task 2 (`test_funding_assigned_to_containing_bar`).
4. **Loss limit hit mid-day.** Flat for the rest of the UTC day, normal trading again at 00:00 UTC. Pinned in Task 4 (`test_loss_limit_resumes_next_utc_day`).
5. **A second, accidental holdout run.** Refused unless it's an explicit re-run after a fix with a reason. Pinned in Task 11 (`test_second_open_refused`).

---

## File Structure

All task paths below are relative to the `cryptobt/` project root.

```
pyproject.toml
cryptobt/                      # src package root (src/cryptobt)
  src/cryptobt/
    __main__.py                # CLI entry (Task 14)
    config.py                  # periods, regimes, symbols, costs, sizing constants (Task 1)
    data/binance.py            # download + cache monthly zips (Task 2)
    data/load.py               # load_bars, load_funding, align_funding, resample (Task 2)
    engine/sizing.py           # vol_target_weights (Task 4)
    engine/backtest.py         # CostModel, BacktestResult, run_backtest (Task 4)
    engine/metrics.py          # sharpe, max_drawdown, etc. (Task 3)
    engine/walkforward.py      # walk_forward (Task 5)
    engine/variants.py         # VariantLog (Task 5)
    strategies/base.py         # Strategy protocol, registry (Task 6)
    strategies/baselines.py    # BuyHoldBTC, MovingAverageBTC (Task 6)
    strategies/hp_trend.py     # S1 (Task 7)
    strategies/funding.py      # S5 (Task 7)
    strategies/pairs.py        # S4 (Task 8)
    strategies/knn.py          # S2 (Task 9)
    strategies/nn_quantile.py  # S3 (Task 10)
    evaluate/gates.py          # validation_gate, pass_bar (Task 11)
    evaluate/holdout.py        # HoldoutGuard (Task 11)
    combine/kakushadze_yu.py   # kakushadze_yu_weights (Task 12)
    report/html.py, report/assets/   # write_report (Task 13)
    pipeline.py                # evaluate(), stage commands (Task 14)
  tests/  (one test file per module, plus tests/test_lookahead.py)
```

---

### Task 1: Project scaffold and config

**Files:**
- Create: `cryptobt/pyproject.toml`, `cryptobt/src/cryptobt/__init__.py`, `cryptobt/src/cryptobt/config.py`, `cryptobt/.gitignore` (ignores `data_cache/`, `state/`, `reports/`, `.venv/`)
- Test: `cryptobt/tests/test_config.py`

**Interfaces:**
- Produces:
  - `Period(name: str, start: pd.Timestamp, end: pd.Timestamp | None)`, a frozen dataclass. `end=None` means "latest data".
  - `DEV`, `VALIDATION`, `HOLDOUT: Period`; `REGIMES: tuple[Period, ...]`
  - `SYMBOLS: tuple[str, ...]`
  - `TARGET_VOL = 0.15`, `GROSS_CAP = 2.0`, `DAILY_LOSS_LIMIT = 0.03`, `MAX_DRAWDOWN_LIMIT = 0.20`
  - `TAKER_FEE_BPS: float`, `MAKER_FEE_BPS: float`, `SLIPPAGE_BPS: float`, `COST_STRESS_MULTIPLIER = 2.0`
  - `BARS_PER_YEAR: dict[str, float]` mapping `"15min"`, `"1h"` and `"1D"` to the bar count of a 24/7 year

- [ ] **Step 1: Initialise git and the virtualenv.** Run `git init` in `cryptobt/`, create `.venv`, then `pip install -e ".[dev]"`. Expected: `python -c "import cryptobt"` exits 0.
- [ ] **Step 2: Write the failing test `test_config.py`.** Assert that the periods equal the Global Constraints dates exactly; `DEV.end < VALIDATION.start`, `VALIDATION.end < HOLDOUT.start`; regimes are contiguous and together cover DEV ∪ VALIDATION; `TARGET_VOL == 0.15`, `GROSS_CAP == 2.0`, `DAILY_LOSS_LIMIT == 0.03`, `MAX_DRAWDOWN_LIMIT == 0.20`; `BARS_PER_YEAR["15min"] == 365*96`.
- [ ] **Step 3: Run `pytest tests/test_config.py -v`.** Expected: FAIL (module missing).
- [ ] **Step 4: Implement `config.py`.** Set the fee constants to **conservative placeholders** (`TAKER_FEE_BPS = 6.0`, `MAKER_FEE_BPS = 2.0`, `SLIPPAGE_BPS = 3.0`), each with a comment saying "replace with Coinbase US futures published schedule before freeze". Task 14's freeze step refuses to run while a `PLACEHOLDER_FEES = True` flag remains set.
- [ ] **Step 5: Run the tests.** Expected: PASS.
- [ ] **Step 6: Commit** `feat: scaffold project and config`.

### Task 2: Binance data download, cache and loading

**Files:**
- Create: `src/cryptobt/data/binance.py`, `src/cryptobt/data/load.py`
- Test: `tests/test_data.py`. Uses small CSV fixtures in `tests/fixtures/` and never touches the network; download tests monkeypatch `requests.get`.

**Interfaces:**
- Consumes: `SYMBOLS`, `Period` from Task 1.
- Produces:
  - `download_month(kind: Literal["klines","funding"], symbol: str, year: int, month: int, cache_dir: Path) -> Path`. Skips months already cached. Checks the zip with `zipfile.testzip()` and, on failure, deletes it and downloads once more. A 404 (month before listing) returns a sentinel empty marker file, not an error.
  - `download_all(symbols, start: pd.Timestamp, end: pd.Timestamp, cache_dir: Path) -> None`
  - `load_bars(symbols: Sequence[str], freq: str, cache_dir: Path) -> dict[str, pd.DataFrame]`. Columns are `open, high, low, close, volume, stale` (bool). The index is a UTC DatetimeIndex of bar **open** times on a complete grid shared by all symbols. 15-minute data is resampled to `"1h"` or `"1D"` (open=first, high=max, low=min, close=last, volume=sum, stale=all).
  - `load_funding(symbols, cache_dir) -> dict[str, pd.Series]`, with raw rates indexed by settlement time.
  - `align_funding(rates: pd.Series, index: pd.DatetimeIndex) -> pd.Series`. Sums the rates per bar, assigned to the bar whose `[open, next_open)` contains the timestamp, and 0.0 elsewhere.
  - `slice_period(df_or_series, period: Period)`

- [ ] **Step 1: Write the failing tests.**
  - `test_download_skips_cached`
  - `test_corrupt_zip_redownloaded_once`
  - `test_404_month_writes_empty_marker`
  - `test_gaps_reindexed_and_flagged`: fixture with bars 10:00, 10:15, 10:45. The loaded frame has 10:30 with `close` equal to 10:15's close and `stale=True`.
  - `test_late_listing_is_nan_not_error`: SOL fixture starting 2021-03. Loading alongside BTC gives NaN closes before 2021-03 and no exception.
  - `test_resample_1h_ohlc`
  - `test_funding_assigned_to_containing_bar`: rate stamped `08:00:00.004` lands on the 08:00 bar.
  - `test_slice_period_inclusive_end`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement `binance.py` and `load.py`.** URL pattern: `{BASE}/klines/{SYM}/15m/{SYM}-15m-{YYYY}-{MM}.zip` and `{BASE}/fundingRate/{SYM}/{SYM}-fundingRate-{YYYY}-{MM}.zip`. Some archive CSVs have a header row and older ones don't. Detect this by checking whether the first cell is numeric. Kline timestamps can be in ms or µs, so detect by digit count.
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: binance data download and loading`.

### Task 3: Metrics

**Files:** Create `src/cryptobt/engine/metrics.py`; Test `tests/test_metrics.py`

**Interfaces:**
- Produces:
  - `sharpe(returns: pd.Series, bars_per_year: float) -> float`. Annualized, risk-free rate 0, and 0.0 when the standard deviation is 0.
  - `max_drawdown(equity: pd.Series) -> float`, a positive fraction (0.25 means -25%).
  - `total_return(returns: pd.Series) -> float`, compounded.
  - `total_without_best_month(returns: pd.Series) -> float`
  - `regime_totals(returns: pd.Series, regimes: Sequence[Period]) -> dict[str, float]`
  - `deflated_sharpe(sr: float, n_trials: int, n_obs: int, skew: float, kurtosis: float, sr_trials_std: float) -> float`. Implements Bailey & López de Prado (2014) and returns a probability in [0, 1]. Expected max SR: `sr0 = sr_trials_std * ((1-γ)·Φ⁻¹(1-1/N) + γ·Φ⁻¹(1-1/(N·e)))`, with γ = 0.5772 (Euler–Mascheroni). Then `DSR = Φ((sr - sr0)·√(n_obs-1) / √(1 - skew·sr + (kurtosis-1)/4·sr²))`. Uses per-bar (non-annualized) SR.

- [ ] **Step 1: Write the failing tests.**
  - `test_sharpe_known_series`: constant 0.001 daily plus alternating ±0.01. Compare against a hand-computed value.
  - `test_max_drawdown_simple`: equity [1, 1.2, 0.9, 1.3] gives 0.25.
  - `test_total_without_best_month`
  - `test_regime_totals_keys_match_regimes`
  - `test_deflated_sharpe_single_trial_equals_psr`: N=1 reduces to the probabilistic Sharpe ratio against 0.
  - `test_deflated_sharpe_decreases_with_trials`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement `metrics.py`.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: performance metrics`.

### Task 4: Sizing and backtest engine

**Files:** Create `src/cryptobt/engine/sizing.py`, `src/cryptobt/engine/backtest.py`; Test `tests/test_engine.py`

**Interfaces:**
- Consumes: config constants (Task 1), the bars/funding shapes (Task 2), `max_drawdown` (Task 3).
- Produces:
  - `vol_target_weights(signals: pd.DataFrame, returns: pd.DataFrame, bars_per_year: float, target_vol: float = TARGET_VOL, gross_cap: float = GROSS_CAP, lookback_bars: int) -> pd.DataFrame`.
    - Each coin gets risk budget `target_vol / n_active_coins`.
    - Weight is `signal × budget / trailing_vol`. Trailing vol is the rolling std of returns up to and including bar t, annualized.
    - The row is then scaled down so that Σ|w| ≤ gross_cap.
    - NaN signal or NaN vol gives 0.
    - `lookback_bars` defaults to 30 days of bars.
  - `CostModel(taker_bps: float, slippage_bps: float, multiplier: float = 1.0)`, a frozen dataclass with `.rate -> float = (taker_bps + slippage_bps) * multiplier / 1e4`.
  - `BacktestResult`, a dataclass with: `returns: pd.Series` (per-bar net), `equity: pd.Series`, `weights: pd.DataFrame` (held), `turnover: pd.Series`, `costs: pd.Series`, `funding: pd.Series`, `freq: str`.
  - `run_backtest(target_weights: pd.DataFrame, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series], costs: CostModel, freq: str, daily_loss_limit: float = DAILY_LOSS_LIMIT) -> BacktestResult`

  Engine algorithm (sequential loop over bars, numpy arrays):
  ```
  r_open[t]  = open[t+1]/open[t] - 1  per coin  (return of holding from open t to open t+1)
  for each bar t (position decided at close t-1 is held during bar t):
      desired = target_weights[t-1]
      if stale[t] for a coin: desired[coin] = held[coin]       # no new trades on stale bars
      if NaN price for a coin: desired[coin] = 0
      if day_locked (UTC day of t): desired = 0
      trade = |desired - held|; cost = trade.sum() * costs.rate
      held = desired
      pnl = (held * r_open[t]).sum() - cost - (held * funding_aligned[t]).sum()
      day_return = (1+day_return)*(1+pnl)-1, reset at UTC midnight (unlock too)
      if day_return <= -daily_loss_limit: day_locked = True (flatten applied from next bar, flatten cost charged then)
  ```
  Funding sign: a long position pays when the rate is positive.

- [ ] **Step 1: Write the failing tests.**
  - `test_next_bar_open_fill`: a signal that flips at close t has no effect on bar t's PnL.
  - `test_costs_charged_on_change_only`: constant weight 1.0 with costs at 10 bps total gives exactly one cost charge.
  - `test_cost_multiplier_doubles_costs`
  - `test_funding_long_pays_positive_rate`
  - `test_loss_limit_resumes_next_utc_day`: a -4% bar at 10:00 gives zero weights from 10:15 to 23:45 and non-zero again at 00:00.
  - `test_no_trade_on_stale_bar`
  - `test_nan_prices_mean_zero_position`
  - `test_vol_target_hits_target_on_synthetic_gbm`: GBM at 60% annualized vol, constant signal 1 gives realized vol within ±3 points of 15%.
  - `test_gross_cap_enforced`: two coins at 5% vol give Σ|w| = 2.0.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement `sizing.py` and `backtest.py`.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: vol-target sizing and backtest engine`.

### Task 5: Walk-forward retraining and variant log

**Files:** Create `src/cryptobt/engine/walkforward.py`, `src/cryptobt/engine/variants.py`; Test `tests/test_walkforward.py`

**Interfaces:**
- Produces:
  - `walk_forward(fit_predict: Callable[[pd.DataFrame, pd.Series, pd.DataFrame], np.ndarray], X: pd.DataFrame, y: pd.Series, label_horizon_bars: int, min_train_bars: int, retrain_freq: str = "MS") -> pd.Series`
    - At each retrain date d (month start), the training set is rows with index < d minus `label_horizon_bars` (purges labels that overlap the test month). The test set is rows in [d, next d).
    - `fit_predict` receives the raw training X. Normalization belongs inside `fit_predict`, fit on the training data only.
    - Rows before `min_train_bars` of history give NaN.
  - `VariantLog(path: Path)` with `.record(strategy: str, params: dict, period: str, metrics: dict) -> None` (appends JSONL with a UTC timestamp), `.count(strategy: str) -> int`, and `.sharpes(strategy: str) -> list[float]`.

- [ ] **Step 1: Write the failing tests.**
  - `test_training_rows_strictly_before_retrain_date`: a spy `fit_predict` records max(train index) < d - horizon for every call.
  - `test_monthly_retrain_count`
  - `test_prediction_unchanged_when_future_altered`: altering y after the month of t leaves the prediction at t unchanged.
  - `test_variant_log_count_and_sharpes`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement `walkforward.py` and `variants.py`.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: walk-forward retraining and variant log`.

### Task 6: Strategy interface, baselines and the look-ahead test harness

**Files:** Create `src/cryptobt/strategies/base.py`, `src/cryptobt/strategies/baselines.py`; Test `tests/test_lookahead.py`, `tests/test_baselines.py`

**Interfaces:**
- Produces:
  - ```python
    class Strategy(Protocol):
        name: str
        symbols: tuple[str, ...]
        freq: str                 # "15min" | "1h" | "1D"
        params: dict
        sized: bool               # False → engine uses signals as weights directly (baselines)
        def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame
        # index = bar open times, columns = symbols, values in [-1, 1], decided using data up to bar close
    ```
  - `REGISTRY: dict[str, Callable[[], Strategy]]` and `register(factory)`.
  - `BuyHoldBTC()`: freq `"1D"`, `sized=False`, weight 1.0 on BTCUSDT always.
  - `MovingAverageBTC(fast: int = 50, slow: int = 200)`: freq `"1D"`, `sized=True`, signal +1 when fast SMA > slow SMA, else 0.
- `tests/test_lookahead.py`: one parametrized test, `test_no_lookahead[strategy]`, run over every entry in `REGISTRY`. It builds synthetic bars and funding (seeded GBM, 4 symbols, 800 days of the strategy's freq), computes signals, multiplies every price after bar T by 1.5, recomputes, and asserts the signals at index ≤ T are identical (NaN-equal). Every later strategy task registers its strategy, so this test covers it automatically. ML strategies get a `fast=True` param for the test (fewer epochs).

- [ ] **Step 1: Write the failing tests.** `test_no_lookahead` plus `test_buyhold_weight_one`, `test_ma_signal_cross`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement `base.py` and `baselines.py`.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: strategy interface, baselines, look-ahead test`.

### Task 7: S1 HP trend and S5 funding signal

**Files:** Create `src/cryptobt/strategies/hp_trend.py`, `src/cryptobt/strategies/funding.py`; Test `tests/test_s1_s5.py`

**Interfaces:**
- Consumes: `Strategy`, `register` (Task 6).
- Produces:
  - `HPTrend(lamb: float, window: int, symbols=("BTCUSDT","ETHUSDT"))`, freq `"1D"`.
    - **One-sided filter:** at each day t, run `statsmodels.tsa.filters.hp_filter.hpfilter` on log close over the trailing `window` days ending at t and keep only the last trend value.
    - Signal is `sign(trend[t] - trend[t-1])`.
    - Defaults are picked on development data in Task 14.
  - `FundingContrarian(z_window: int, z_entry: float, symbols=SYMBOLS)`, freq `"1h"`.
    - Takes the aligned funding per bar and its rolling z-score over the trailing `z_window` bars.
    - Enter -1 when z rises above z_entry, or +1 when z falls below -z_entry.
    - Hold that position until z crosses back through 0, then go to 0.
    - When flat and |z| ≤ z_entry, stay at 0.

- [ ] **Step 1: Write the failing tests.**
  - `test_hp_one_sided_differs_from_two_sided`: on a synthetic series, the one-sided trend at t ≠ the full-sample two-sided trend at t.
  - `test_hp_signal_up_on_rising_series`
  - `test_funding_short_when_crowded_long`
  - `test_funding_flat_when_normal`
  - Both strategies also appear in `test_no_lookahead` via the registry.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement both and register them.**
- [ ] **Step 4: Run `pytest tests/test_s1_s5.py tests/test_lookahead.py -v`.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: S1 HP trend and S5 funding contrarian`.

### Task 8: S4 pairs trade

**Files:** Create `src/cryptobt/strategies/pairs.py`; Test `tests/test_s4.py`

**Interfaces:**
- Produces: `PairsMeanReversion(leg_a: str, leg_b: str, beta_window: int, z_window: int, z_entry: float, z_exit: float)`, freq `"1h"`. Default pair is ETHUSDT/BTCUSDT. Also registers secondary pairs SOL/BTC and XRP/BTC as separate registry entries.
  - Hedge ratio β = rolling OLS of log(a) on log(b) over the trailing `beta_window`.
  - Spread = log a − β·log b, with z-score over `z_window`.
  - Enter short a / long b (signals −1 and +β, scaled so max |signal| = 1) when z > z_entry; the mirror when z < −z_entry.
  - Exit when |z| < z_exit.
- The signal is market-neutral by construction. Sizing (Task 4) then risk-weights each leg, which is accepted.

- [ ] **Step 1: Write the failing tests.**
  - `test_enters_on_wide_spread`
  - `test_exits_on_reversion`
  - `test_legs_have_opposite_sign`
  - It's also covered by `test_no_lookahead`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement it and register it.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: S4 pairs mean reversion`.

### Task 9: S2 kNN

**Files:** Create `src/cryptobt/strategies/knn.py`; Test `tests/test_s2.py`

**Interfaces:**
- Consumes: `walk_forward` (Task 5).
- Produces: `KNNDirection(k: int, lags: tuple[int, ...] = (1, 2, 4, 8, 24), symbols=("BTCUSDT","ETHUSDT"))`, freq `"1h"`.
  - Features are trailing log returns over each lag plus 24-bar realized vol.
  - The label is the sign of the next bar's open-to-open return, so `label_horizon_bars = 1`.
  - `fit_predict` standardizes with training mean and std, fits `KNeighborsClassifier(k)`, and returns `P(up) − P(down)` as a signal in [-1, 1].
  - `min_train_bars` = 180 days of bars.

- [ ] **Step 1: Write the failing tests.**
  - `test_knn_learns_trivial_pattern`: on a synthetic series where the next return equals the sign of the last return, the out-of-sample hit rate is above 0.9.
  - `test_knn_uses_walk_forward` (spy).
  - It's also covered by `test_no_lookahead`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement it and register it.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: S2 kNN direction`.

### Task 10: S3 neural-net quantile model

**Files:** Create `src/cryptobt/strategies/nn_quantile.py`; Test `tests/test_s3.py`

**Interfaces:**
- Consumes: `walk_forward` (Task 5).
- Produces: `NNQuantile(n_buckets: int = 5, hidden: int = 32, epochs: int = 20, fast: bool = False, seed: int = 0, symbols=("BTCUSDT","ETHUSDT"))`, freq `"15min"`.
  - Features are lagged 15-minute log returns (1..16), 16-bar realized vol, and hour-of-day as sin/cos.
  - The label is the bucket of the next return. Bucket edges are training-window quantiles, computed inside `fit_predict`.
  - The model is an MLP (2 hidden layers, ReLU) trained with cross-entropy, CPU only, with a fixed `torch.manual_seed(seed)`.
  - Signal is +1 if the most likely bucket is the top one, −1 if it's the bottom one, otherwise 0.
  - `fast=True` sets epochs=2 and hidden=8 for tests.

- [ ] **Step 1: Write the failing tests.**
  - `test_bucket_edges_from_training_only`: changing the test-month data doesn't move the edges.
  - `test_deterministic_with_seed`
  - `test_trades_only_outer_buckets`
  - It's also covered by `test_no_lookahead` with `fast=True`.
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement it and register it.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: S3 neural-net quantile model`.

### Task 11: Gates and the holdout guard

**Files:** Create `src/cryptobt/evaluate/gates.py`, `src/cryptobt/evaluate/holdout.py`; Test `tests/test_gates.py`, `tests/test_holdout.py`

**Interfaces:**
- Consumes: `BacktestResult` (Task 4), metrics (Task 3), `REGIMES`, `MAX_DRAWDOWN_LIMIT` (Task 1).
- Produces:
  - `GateResult(passed: bool, checks: dict[str, bool], values: dict[str, float], label: str)`. `label` is one of `"pass"`, `"fail"`, `"fragile"`, `"killed_at_validation"`.
  - `validation_gate(res: BacktestResult) -> GateResult`. The checks are `profitable` (total_return > 0) and `drawdown_ok` (max_drawdown ≤ 0.20).
  - `pass_bar(holdout: BacktestResult, holdout_2x: BacktestResult, dev_val: BacktestResult, btc_bh_holdout: BacktestResult, ma_holdout: BacktestResult, n_trials: int, trial_sharpes: list[float]) -> GateResult`.
    - Checks: `holdout_profitable`; `beats_buyhold_sharpe`; `beats_ma_sharpe`; `drawdown_ok` (max of the dev_val and holdout drawdowns ≤ 0.20); `ex_best_month_profitable` (on dev_val + holdout returns combined); `regimes_ok` (≥ 2 of 3 regimes > 0 on dev_val); `survives_2x`.
    - `values` includes `deflated_sharpe`.
    - All checks except `survives_2x` pass, and `survives_2x` fails → label `"fragile"`, `passed=False`.
  - `HoldoutGuard(state_dir: Path)`:
    - `.freeze(manifest: dict) -> str` writes `state/freeze.json` with the manifest, the git commit hash and a SHA-256 of the manifest. It refuses if the worktree is dirty.
    - `.open(rerun_reason: str | None = None) -> Period` requires a freeze and refuses if `freeze.json` changed since it was written. On the first call it writes `state/holdout_opened.json`. On later calls it raises `HoldoutAlreadyOpened` unless `rerun_reason` is given. Re-runs are appended to `holdout_opened.json["reruns"]` and the label "holdout re-run after fix" is applied.
    - `.is_open -> bool`
  - `pipeline.evaluate(...)` (Task 14) is the only path to holdout-period results. It must check `guard.is_open` before returning any result that overlaps HOLDOUT, and raise otherwise.

- [ ] **Step 1: Write the failing tests.**
  - `test_validation_gate_kills_unprofitable`
  - `test_validation_gate_kills_deep_drawdown`: 0.21 fails, 0.20 passes.
  - `test_pass_bar_fragile_label`
  - `test_pass_bar_regimes_two_of_three`
  - `test_open_requires_freeze`
  - `test_second_open_refused`
  - `test_rerun_with_reason_logged`
  - `test_open_refused_if_freeze_tampered`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement `gates.py` and `holdout.py`.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: pass-bar gates and holdout guard`.

### Task 12: Kakushadze–Yu combination

**Files:** Create `src/cryptobt/combine/kakushadze_yu.py`; Test `tests/test_combine.py`

**Interfaces:**
- Produces: `kakushadze_yu_weights(alpha_returns: pd.DataFrame) -> pd.Series`. Columns are strategies, rows are daily net returns, and the weights' absolute values sum to 1. With N ≥ 2 strategies it follows "How to Combine a Billion Alphas" (2017):
  ```
  1. X = daily returns (T x N), drop rows with any NaN.
  2. R = X - X.mean()                       # serially demeaned
  3. σ = R.std(ddof=1)
  4. Y = R / σ                              # normalized
  5. Λ = Y.sub(Y.mean(axis=1), axis=0)      # cross-sectionally demeaned
  6. keep Λ rows 0..T-2 (drop last), K = min(T-1, N-1) columns of its transpose as factors
  7. E = expected returns = X.mean() (use mean over last d=60 days per paper); E_norm = E / σ
  8. regress E_norm on Λᵀ (N x (T-1)) without intercept → residuals ε (N,)
  9. w = ε / σ;  w = w / |w|.sum()
  ```
  With N == 1, return weight 1.0. With N == 2 the cross-sectional demeaning makes the regression degenerate. In that case fall back to inverse-volatility weights restricted to strategies with positive E, and log the fallback.
- The combined strategy's per-bar returns are Σ wᵢ · returnsᵢ, after resampling all strategies to daily bars. The weights are fit on dev+validation daily returns only, inside the pipeline (Task 14).

- [ ] **Step 1: Write the failing tests.**
  - `test_weights_abs_sum_to_one`
  - `test_single_alpha_weight_one`
  - `test_two_alpha_fallback_inverse_vol`
  - `test_negative_expected_alpha_gets_nonpositive_weight` (N = 4 synthetic).
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement it.**
- [ ] **Step 4: Run the tests.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: Kakushadze-Yu alpha combination`.

### Task 13: Branded HTML report

**Files:** Create `src/cryptobt/report/html.py`, `src/cryptobt/report/assets/` (copied fonts and CSS); Test `tests/test_report.py`

**Interfaces:**
- Consumes: `BacktestResult`, `GateResult`, `VariantLog`.
- Produces:
  - `ReportData(stage: Literal["development","validation","holdout"], rows: list[StrategyRow], equity: dict[str, pd.Series], drawdown: dict[str, pd.Series], notes: list[str])`
  - `StrategyRow(name, total_return, sharpe, max_drawdown, ex_best_month, regimes: dict, sharpe_2x, n_variants, deflated_sharpe, verdict_label, history_start)`
  - `write_report(data: ReportData, out_dir: Path) -> Path`, which writes a self-contained `report.html`. Charts are inline SVG generated in Python, with no CDN. Fonts are embedded from `assets/`.
- Before writing the CSS, read `~/.claude/brand/dashboard-style.md` and follow its tokens: paper background, navy text, teal accents, amber only for "needs a human". Use Inter for text and JetBrains Mono with tabular numbers for figures. White cards, thin borders, 12px radius, 8px grid. Copy font files into `assets/`.
- The verdict column uses plain words: "Pass", "Fail", "Fragile (fails at 2x costs)", "Killed at validation". A holdout re-run shows a visible "holdout re-run after fix" banner.

- [ ] **Step 1: Write the failing tests.**
  - `test_report_writes_file_with_all_rows`
  - `test_report_has_no_external_urls`: no `http` in `src=` or `href=` attributes.
  - `test_rerun_banner_shown`
  - `test_no_claude_paths_in_output`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement it.**
- [ ] **Step 4: Run the tests.** Expected: PASS. Also open a sample report in the browser pane and check that it reads correctly at desktop and phone width.
- [ ] **Step 5: Commit** `feat: branded HTML report`.

### Task 14: Pipeline and CLI, end to end

**Files:** Create `src/cryptobt/pipeline.py`, `src/cryptobt/__main__.py`; Test `tests/test_pipeline.py` (synthetic data, end to end)

**Interfaces:**
- Consumes: everything above.
- Produces these CLI commands (`python -m cryptobt <cmd>`). State lives in `state/`, reports in `reports/<stage>/`.
  - `download` → `download_all(SYMBOLS, 2021-01, latest complete month)`.
  - `develop --strategy NAME --param k=v ...` runs one variant on DEV at 1x costs, logs it to the `VariantLog`, and prints metrics. This is where defaults are chosen. Each call counts as a trial.
  - `select --strategy NAME --variant-id ID` records the chosen params in `state/selected.json`.
  - `validate` runs every selected strategy and both baselines on VALIDATION and applies `validation_gate`. It writes `reports/validation/` and marks killed strategies in `state/selected.json`. It refuses to re-validate a strategy already validated, so there are no retries. A bug-fix re-run needs `--rerun-reason`, which is logged.
  - `combine` fits Kakushadze–Yu weights on DEV+VALIDATION daily returns of the survivors and stores them in `state/selected.json`.
  - `freeze` refuses if `PLACEHOLDER_FEES` is still True or the git worktree is dirty, then calls `HoldoutGuard.freeze(selected.json contents)`.
  - `holdout [--rerun-reason TEXT]` calls `guard.open()`. It then runs each survivor, the combination and both baselines on HOLDOUT at 1x and 2x costs, plus a maker-fee scenario (`CostModel(MAKER_FEE_BPS, SLIPPAGE_BPS)`) that is shown in the report but not used by the gates. It applies `pass_bar` and writes `reports/holdout/`. The report notes also say that funding uses Binance rates as a proxy for Coinbase funding.
  - `basis` (venue gap check) fetches Coinbase public futures candles for BTC and ETH perpetual-style products for the overlap since 2025-07. The product IDs come from Coinbase Advanced Trade's public products endpoint, filtered to `product_type=FUTURE`, and the request needs no key. It reports the mean and p95 absolute close-price difference vs Binance in bps, written into the next report's notes. If the endpoint needs auth or returns nothing, log "basis check unavailable" and continue. Never block the pipeline on it.
- `evaluate(strategy: Strategy, period: Period, costs: CostModel, guard: HoldoutGuard) -> BacktestResult`. Loads data at the strategy's freq, computes signals over the full history **up to the period end** (warm-up uses earlier data), sizes them (unless `sized=False`), runs the backtest, then slices the result to the period.

- [ ] **Step 1: Write the failing tests.**
  - `test_full_pipeline_on_synthetic`: fixture cache with 4 synthetic symbols. Runs develop → select → validate → combine → freeze → holdout, and checks that report files exist and every strategy has a verdict.
  - `test_freeze_refused_with_placeholder_fees`
  - `test_validate_twice_refused`
  - `test_evaluate_holdout_requires_open_guard`
  - `test_basis_unavailable_does_not_fail`
- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement `pipeline.py` and `__main__.py`.**
- [ ] **Step 4: Run the full suite with `pytest -v`.** Expected: all PASS.
- [ ] **Step 5: Commit** `feat: end-to-end pipeline and CLI`.
- [ ] **Step 6: Real-data run up to the freeze (no holdout).**
  - Run `python -m cryptobt download`, then run `develop` sweeps for each strategy. Keep the sweeps small: at most about 20 variants per strategy, all logged.
  - Then run `select`, then `validate`, then `combine`.
  - Expected: `reports/validation/report.html` exists.
  - **Stop here.** Freezing needs the real Coinbase fees (Tishan to confirm), and the holdout gets opened only after Tishan has seen the validation report.

---

## Out of scope (separate plans later)

- Stage 3: the Coinbase bot loop, the simulated exchange with contract rounding, the $500 run and the minimum-capital search. Plan it after the holdout verdict, for survivors only.
- Paper and live trading.
- The spec's "what's next" note, which covers paper-trading needs, futures access and sizing for $500. Write it with the stage 3 plan, once the survivors are known.
