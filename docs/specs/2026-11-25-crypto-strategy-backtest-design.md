# Crypto Strategy Backtest: Design

Date: 2026-11-25
Status: draft, awaiting approval (builder check done, answers folded in)

## 1. Intent and the why

Tishan wants **one crypto strategy, maybe two, worth running live with real money**. The candidates come from the article "A Former WorldQuant Director Published 151 Strategies for Free" (@sopersone, X, 2026-10-26), which turns five formulas from Kakushadze and Serur's *151 Trading Strategies* (2018) into crypto bots. Neither the book nor the article gives backtests. This project is the filter: test every candidate honestly, kill the ones that don't survive real costs and unseen data, and carry any survivor through to a bot that is ready for paper trading on Coinbase.

Most candidates are expected to fail. **"Nothing passed" is a valid and useful result.** The point is to find that out cheaply, before risking money.

Tishan already runs a SPY credit-spread bot and an Alpaca bot in Python, so Python fits his existing tooling.

## 2. Goals, non-goals, anti-goals

**Goals**
- A Python research harness that runs every strategy on the same data, with the same cost model and the same retraining setup, and produces one comparison report.
- A clear pass/fail verdict for each strategy against the pass bar in section 6.
- For survivors: a replay of the actual Coinbase bot loop over history (stage 3), so the code that gets tested is the code that would trade.
- A design that hands over cleanly to paper trading, then live trading at small size.

**Non-goals (for this project)**
- Placing live or paper orders on Coinbase. That comes next, once something has passed.
- Building a general-purpose backtesting framework for other people.
- Equities and options. The SPY and Alpaca bots are separate.
- Squeezing out every last bit of performance. We're filtering, not maximizing.

**Anti-goals: things that would make this a failure even if the code works**
- Any result that relies on future information: two-sided filters, normalizing with full-sample statistics, training on data from after the decision.
- Looking at or tuning on the holdout period before the final verdict.
- A strategy that "passes" only with zero or unrealistically low costs.
- Running many variants and reporting only the best one without accounting for that search.
- Depending on paid data, or on data we couldn't also get live.
- Any code path that could place a real order during this project.

## 3. Constraints

- **Venue: Coinbase US perpetual-style futures** (Coinbase Financial Markets, CFTC-regulated). Tishan has a Coinbase account. His legal residence is New York and he moves back there in about 4 months, which rules out Kraken Derivatives US (excludes NY) and offshore exchanges (exclude US residents). He still needs to confirm that Futures is enabled on his account.
- **Tradable coins: BTC, ETH, SOL, XRP** (the Coinbase US perpetual-style list per research on 2026-11-25; verify against Coinbase before relying on it). Leverage is capped at 10x by the venue. We'll cap far lower (section 5).
- **Data must be free.** Primary source: Binance's public archive (data.binance.vision), with USDT-margined perpetual 15-minute candles and funding-rate history from 2021-01 onward. Downloading it is allowed from the US; trading on Binance isn't.
- **Venue mismatch.** We test on Binance prices but would trade on Coinbase. Coinbase's US perpetual-style futures only date from mid-2025. Wherever Coinbase history exists, the builder should measure the gap between the two (price basis, funding differences) and report it.
- **Timeline:** about 2–3 months from now to paper trading, so that going live lines up with the move back to New York.
- **Risk tolerance:** worst drawdown of at most **20%** (Claude's call. Tishan can change it.)
- **Starting capital: $500** (Tishan). Coinbase futures trade in whole contracts. A nano BTC contract is about 0.01 BTC and a nano ETH contract about 0.1 ETH (verify current specs, and the SOL/XRP specs, against Coinbase). At $500 with a 2x cap, a BTC position is roughly all-or-nothing: one contract or none. The 15% volatility target usually works out to less than one BTC contract. A two-leg pairs trade may not fit at all.
- **How capital is handled (Claude's call):** the research stage (sections 5–6) judges strategy quality at fractional sizes, ignoring contract size, so the verdict reflects the idea, not the account size. Stage 3 then runs every survivor at **$500 with whole contracts**, and also reports the **minimum capital** each survivor needs to trade close to its intended size. Whether to go live at $500 or add capital is Tishan's decision after seeing those numbers.

## 4. Approaches considered

1. **Custom lightweight Python research harness.** Each strategy is a function from price history to target position. A shared engine handles costs, retraining and reporting. It's fast and transparent, which makes it easy to audit for look-ahead. Downside: it's simplified, with fills assumed at the next bar.
2. **Off-the-shelf framework (vectorbt, freqtrade).** Less code and built-in tooling, but neither supports the month-by-month retraining we need without workarounds, and Coinbase US futures support for live trading is unconfirmed.
3. **Event-driven replay of the live bot loop.** The most realistic option, since the tested code is the live code. Slow and awkward for comparing many strategies.

**Chosen: 1, then 3.** Screen everything quickly in the harness. Only survivors go through the event-driven replay of the real Coinbase bot loop, which catches what the harness hides: fill timing, minimum order sizes, contract rounding, and whether the loss limit actually fires.

## 5. What has been decided

### Data and time periods
- 15-minute candles for BTC, ETH, SOL, XRP perpetuals, plus funding-rate history. Daily and hourly bars are built from the 15-minute data.
- **Periods:** development 2021-01 to 2023-12 (bull run, 2022 crash, chop). Validation 2024. **Holdout 2025-01 to present, opened once, for the final verdict only.**
- SOL and XRP perpetual history starts later or is thinner than BTC/ETH. Strategies run on whatever history is available, and the report says how much each one had.
- **Market regimes** (fixed now, before any results; Claude's call): Bull 2021-01 → 2021-11, Bear 2021-12 → 2022-12, Recovery/chop 2023-01 → 2024-12. Validation (2024) sits inside the third regime.

### How the holdout is used (Claude's call)
- **One shared opening.** Every strategy *and* the combination are fully frozen first: code, parameters, sizing and combination weights, all chosen on development and validation data only. The holdout is then run once for all of them together, and the verdicts are final.
- **Combination weights** are fit on development and validation data, using the strategies that passed the gates there. The combination is not built from holdout winners.
- **No re-runs.** If a bug turns up after the holdout opens, it gets fixed, the fix is logged in the report, and the result is labelled "holdout re-run after fix". Parameters are never re-tuned.
- **Stage 3 replay doesn't need the holdout.** It's a check that the code is correct (replay vs harness on the same bars), so it runs on the development and validation periods. The true second unseen test is the forward paper-trading period after this project.

### Gates before the holdout (Claude's call)
- Parameters are chosen on development data. If validation doesn't confirm them (unprofitable after costs on 2024, or the drawdown limit breached), the strategy is **killed, with no retries**. One revision is allowed only to fix a bug, and it's logged.
- Every variant tried on development data is logged and counts toward the deflated-Sharpe correction.

### Cost model (applied identically to every strategy)
- Coinbase futures trading fees (taker rate as the default, with a maker-rate scenario). Rates are parameters, filled in from Coinbase's published fee schedule.
- Slippage in basis points per trade, as a parameter. Use a conservative default and run a sensitivity test.
- Funding paid or received on open positions. Binance funding is the proxy, adjusted by any measured Coinbase difference.
- **Stress test:** every strategy is re-run at 2x costs. Passing at 1x but not 2x gets flagged as fragile.

### Position and risk rules (shared engine)
- Target position per coin from -1 to +1 (as a fraction of allocated capital), held to a gross leverage cap of **2x** in research (Claude's call; the venue allows 10x).
- **Sizing is fixed, not tuned** (Claude's call): each strategy targets **15% annualized volatility**, with risk split equally across the coins it trades and scaled using trailing volatility from past data only, capped at 2x gross. Leverage is not a per-strategy knob. Changing the volatility target to get under the drawdown limit is not allowed.
- 3% daily loss limit, flattening for the rest of the day, as in the article's bot skeleton.
- Signals are computed on bar close and filled at the next bar's open (harness). The replay in stage 3 uses realistic order logic.

### Retraining for the machine-learning strategies
- Walk-forward: retrain monthly on data strictly before the retrain date, then trade the following month with frozen parameters.
- All feature normalization uses statistics from the training window only.
- Hyperparameters are chosen on development data and confirmed on validation. They never touch the holdout.

### Strategies
1. **Hodrick–Prescott trend (S1).** One-sided (causal) HP filter on BTC and ETH, trading the slope or deviation of the trend. The two-sided version is banned (look-ahead).
2. **k-nearest neighbors (S2).** kNN on recent return features, predicting the direction of the next bar. BTC and ETH.
3. **Neural network quantile model (S3).** A small network that predicts the quantile bucket of the next 15-minute return, trading only the outer buckets. BTC and ETH. This is the highest-turnover strategy, so costs matter most here.
4. **Pairs trade (S4).** A rework of the article's 10-coin stat arb, since Coinbase lists only four coins. A mean-reversion trade on the ETH/BTC spread, with SOL and XRP pairs as secondary tests. Market-neutral.
5. **Replacement for the tweet strategy (S5).** The article's naive-Bayes-on-tweets strategy is dropped, because historical tweet data is paid and patchy and the live feed needs a paid X API. It's replaced by a **funding-rate signal**: lean against extreme funding, i.e. crowded positioning. That data is free and available live. (Claude's proposal. Tishan didn't object.)
6. **Baselines** (always reported alongside): buy-and-hold BTC, and a simple moving-average trend rule on BTC. A strategy that can't beat these isn't worth the complexity.

### Combining signals
- Strategies that pass individually get combined using the Kakushadze–Yu (2017) alpha-combination method referenced in the article. The combination is judged against the same pass bar, using the same holdout.

## 6. Pass bar

A strategy (or the combination) goes forward to stage 3 only if **all** of these hold:
1. **Profitable after costs on the holdout** (2025-01 to present).
2. **Better risk-adjusted than buy-and-hold BTC** on the holdout (higher Sharpe ratio), and better than the moving-average baseline.
3. **Worst drawdown at most 20%** across all periods.
4. **Not carried by one lucky stretch:** still profitable after removing its single best month, and profitable in at least two of the three market regimes defined in section 5.
5. **Survives 2x costs.** A strategy that passes at 1x but fails at 2x is reported as "fragile" and does **not** go to stage 3 (Claude's call).
6. **Search is accounted for:** every variant tried gets logged, and the report shows how many were tried per strategy. With many variants, a deflated Sharpe ratio (or similar correction) is reported alongside.

## 7. Stage 3: replay of the live bot loop

For survivors only:
- Build the actual bot loop from the article's skeleton, targeting Coinbase US futures: fetch data, check freshness, apply the daily loss limit, compute targets, cap leverage, diff against current positions, place orders, wait for the next candle.
- Run it against historical data through a simulated exchange that models Coinbase's contract sizes, minimum order sizes, price and size rounding, fees and funding.
- Run each survivor at $500 starting capital with whole-contract rounding, and at increasing capital levels to find the minimum capital at which the replay tracks the harness closely (the builder defines "closely" and states it in the report). The 20% drawdown limit is re-checked at $500, since rounding up to one contract can mean far more leverage than intended.
- Compare the replay results with the harness results for the same period. A large gap is a bug or an unrealistic assumption, and must be explained before paper trading.
- The exchange connector stays behind an interface, so that the simulated and real connectors can be swapped without changing strategy code. Real order placement is not built in this project.

## 8. Deliverables

- The research harness and strategy implementations (Python).
- A data download and caching step that can be re-run.
- A results report: one comparison table plus equity curves and drawdowns for each strategy, the verdict against the pass bar, and the variant log. The report follows Tishan's brand style (paper background, navy text, teal accents, Inter and JetBrains Mono).
- The stage 3 replay bot and its comparison report, for any survivors.
- A short "what's next" note: what paper trading needs (Coinbase API keys, futures access confirmed, position sizing for his starting capital).

## 9. Left to the builder

- Package layout, libraries (pandas, numpy, scikit-learn and PyTorch or similar), and storage format for cached data.
- Exact feature sets and network architecture for S2 and S3, within the rules in section 5.
- Exact HP filter smoothing parameter, pairs-trade entry and exit thresholds, and funding-signal thresholds. Pick on development data, confirm on validation.
- Default slippage value and the exact deflated-Sharpe method.
- Report format (HTML is fine).
- Testing approach. At minimum: tests proving there's no look-ahead, i.e. results are unchanged when future bars are altered.
