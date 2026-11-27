# What's next: from replay to paper trading

*Stage 3 result for `s1_hp_trend` (frozen params `lamb=100000`, `window=180`), replayed on 15-minute Binance data through the bot loop and a simulated Coinbase nano-futures exchange. Periods: development 2021–2023, validation 2024, holdout 2025-01 to 2026-10.*

**Terms used below**
- **Holdout:** the final stretch of data, kept unseen until the strategy was frozen.
- **Sharpe:** return divided by how bumpy the ride was. Higher is better, and above 1 is good.
- **Worst drawdown:** the largest fall from a previous high, as a percentage of the account.

## The short version

- **The bot loop matches the research backtest.** At $1,000,000, where contract rounding doesn't matter, the replay tracks the backtest in every period.
  - Holdout: the replay made +41.6% with a Sharpe of 1.34. The backtest made +41.7% with a Sharpe of 1.35.
  - The largest gap is in development: 5.0% a year against 6.0%, about 1.0 point a year. The reason is explained below.
- **$500 doesn't work for this strategy as designed.** It passes the 20% worst-drawdown check, but only because it barely trades. At $500 the target rounds to zero contracts on most days:
  - 695 of 1,095 days in development;
  - all 366 days in 2024 (it placed no trades that year);
  - 608 of 669 days in the holdout.

  What ran at $500 was in effect a different strategy, not this one at a smaller size.
- **The minimum capital is $5,000.** That's the smallest amount on the tested grid at which the replay tracks the backtest in all three periods. "Tracks" means daily returns correlate at 0.95 or higher, and annual returns differ by no more than 3 points.

## The numbers by capital

These come from the replay, with whole contracts and Coinbase's published per-contract fees.

| Capital | Development: return / worst drawdown | 2024: return / worst drawdown | Holdout: return / Sharpe / worst drawdown | Tracks? |
|---|---|---|---|---|
| $500 | +10.8% / 15.7% | 0.0% / 0.0% (no trades) | +23.8% / 1.77 / 4.1% | No |
| $1,000 | −8.5% / **29.4%** | +8.1% / 10.1% | +24.6% / 1.33 / 7.2% | No |
| $2,000 | +17.6% / 19.1% | −1.8% / **21.5%** | +56.3% / 1.64 / 10.2% | No |
| $3,000 | +13.8% / 18.5% | +1.9% / 19.2% | +31.4% / 1.01 / 11.1% | No (holdout) |
| **$5,000** | **+19.6% / 17.7%** | **+4.1% / 16.6%** | **+44.0% / 1.40 / 9.2%** | **Yes** |
| $10,000 | +15.3% / 18.5% | +3.4% / 17.8% | +43.9% / 1.40 / 9.4% | Yes |

- **Below $5,000, results jump around.** One contract more or less changes the whole position. At $1,000 and $2,000, the worst drawdown broke the 20% limit in one period.
- **At $5,000 the margin is thin.** The worst drawdown in 2021–23 was 17.7%, which leaves little room under the 20% limit.
- **For context:** buying and holding BTC over the holdout lost 17.4%. At double costs, the backtest still made +37.2%.

**Why development is about 1.0 point a year behind the backtest.** The two models charge fees differently:
- The replay charges the published per-contract costs at each trade's price: the $0.15 minimum commission plus the $0.10 exchange fee. Those fixed dollar costs weigh more when coins are cheaper, as they were in 2021–23.
- The backtest charged fixed rates set at 2026 prices.

In the $1,000,000 reference run, the 3% daily loss limit also fired on 4 days in development, 1 day in 2024 and 1 day in the holdout. The run didn't measure that effect separately.

## Why only HP trend was replayed

The frozen `combination` also passed the holdout (+6.0%, Sharpe 0.38). It holds `s1_hp_trend` at a weight of 0.51 and `s4_pairs_xrp_btc` at 0.49. Tishan chose to replay HP trend alone, because half the combination is the XRP/BTC pairs leg, which failed its own holdout test. Replaying the combination later would need the pairs leg run through the bot, with 500-XRP contracts.

## What paper trading needs

1. **Coinbase Advanced Trade API keys with futures access.** Allow viewing and trading only, with no withdrawal permission.
2. **Futures enabled on the Coinbase account.** This is still unconfirmed.
3. **Contract details confirmed from a real order preview.** The tick sizes and the fee tier come from published specs and haven't been checked against a live order. Preview one order per coin without placing it, and compare the figures with `config.py`.
4. **A real `Exchange` connector.** It plugs into the same interface as the simulated exchange, so the strategy code doesn't change. It doesn't exist yet. The first version should only log the orders it would place.
5. **Position sizing at the chosen capital.** The bot trades whole contracts (BTC 0.01, ETH 0.1). Whatever capital is chosen, the table row for that amount, or the nearest one, shows what the strategy actually does at that size.
6. **A forward paper-trading period, treated as the real second test.** The holdout has now been used. Paper trading on live prices the bot has never seen is the only honest test left. Fix how long it runs and what counts as a pass before it starts, and don't change the strategy while it runs. Fixed on paper day 1 in `cryptobt/paper_protocol.json`: 56 days from 2026-11-27, with the checks listed in `docs/paper-trading.md`.
7. **Residency eligibility.** Coinbase checks residency before granting futures access. Before going live, confirm the account is eligible in the state you'll trade from. Eligibility varies by state.
8. **A loss-limit flatten that doesn't wait for data.** A live connector must still flatten on a loss-limit breach even if the latest bar is stale or missing. The replay defers that flatten to the next bar's open to stay identical to the backtest.

## The capital decision

This note isn't investment advice. It reports the replay numbers and the trade-offs. How much capital to use, if any, is your decision.
