# What's next: from replay to paper trading

*Stage 3 result for `s1_hp_trend` (frozen params `lamb=100000`, `window=180`), replayed on 15-minute Binance data through the bot loop and a simulated Coinbase nano-futures exchange. Periods: development 2021–2023, validation 2024, holdout 2025-01 to 2026-10.*

## The short version

- **The bot loop matches the research harness.** At $1,000,000, where contract rounding doesn't matter, the replay tracks the harness in every period. Holdout: replay +41.6%, Sharpe 1.34, compared with the harness's +41.7%, Sharpe 1.35. Daily returns correlate at 1.00 and annual returns differ by 0.1 points. The largest gap is in development, at 1.0 point a year (5.0% vs 6.0%), and almost all of it is fees (see below).
- **$500 is not workable for this strategy as designed.** It passes the 20% drawdown check, but only because it barely trades. At $500 the target rounds to zero contracts on most days: 695 of 1,095 days in development, all 366 days in 2024 (it never placed a trade that year), and 608 of 669 days in the holdout. What it ran was a different strategy, not this one at a smaller size.
- **The minimum capital is $5,000.** That's the smallest amount on the tested grid at which the replay tracks the harness in all three periods. "Tracks" means daily returns correlate at 0.95 or higher and annual returns differ by no more than 3 points.

## The numbers by capital (replay, whole contracts, real per-contract fees)

| Capital | Dev return / worst drop | 2024 return / worst drop | Holdout return / Sharpe / worst drop | Tracks? |
|---|---|---|---|---|
| $500 | +10.8% / 15.7% | 0.0% / 0.0% (no trades) | +23.8% / 1.77 / 4.1% | No |
| $1,000 | −8.5% / **29.4%** | +8.1% / 10.1% | +24.6% / 1.33 / 7.2% | No |
| $2,000 | +17.6% / 19.1% | −1.8% / **21.5%** | +56.3% / 1.64 / 10.2% | No |
| $3,000 | +13.8% / 18.5% | +1.9% / 19.2% | +31.4% / 1.01 / 11.1% | No (holdout) |
| **$5,000** | **+19.6% / 17.7%** | **+4.1% / 16.6%** | **+44.0% / 1.40 / 9.2%** | **Yes** |
| $10,000 | +15.3% / 18.5% | +3.4% / 17.8% | +43.9% / 1.40 / 9.4% | Yes |

Below $5,000, returns jump around because one contract more or less changes the whole position. At $1,000 and $2,000 the worst drop broke the 20% limit in one period. The drawdown re-check is formally required only at $500, but it matters here. For context, buying and holding BTC over the holdout lost 17.4%. At 2x costs the harness still made +37.2%.

**Why development is 1.0 point behind the harness.** Coinbase charges a minimum fee per contract. In 2021–2023 coins were cheaper, so that floor was a bigger share of each trade. With fees switched off in both models, the replay and the harness differ by only 0.15 points a year (7.20% vs 7.35%). The rest of the gap is fees: about 2.2 points a year in the replay, against 1.35 points a year in the harness. The 3% daily loss limit fired on 4 days in development, 1 day in 2024 and 1 day in the holdout.

## What paper trading needs

1. **Coinbase Advanced Trade API keys with futures access.** Keep them view-and-trade only. No withdrawal permission.
2. **Futures enabled on your Coinbase account.** This is still unconfirmed.
3. **Confirmed contract details from a real order preview.** The tick sizes and your fee tier are taken from published specs and haven't been checked against a live order. Preview one order per coin, without placing it, and compare the numbers with `config.py`.
4. **A real `Exchange` connector.** It sits behind the same interface as the simulated exchange, so the strategy code doesn't change. It doesn't exist yet. The first version should only log the orders it would place.
5. **Position sizing at your chosen capital.** The bot works in whole contracts: BTC 0.01, ETH 0.1. Whatever capital you choose, check the replay row for that amount (or the closest one) above, since that's what the strategy will actually do at that size.
6. **A forward paper-trading period, treated as the real second test.** The holdout has now been used. Paper trading on live prices the bot has never seen is the only remaining honest test. Decide in advance how long it runs and what result counts as a pass, and don't change the strategy while it runs.
7. **New York residency.** You're moving back to New York, so before going live, confirm that Coinbase's futures product accepts New York residents and complete any residency checks it asks for.

## The decision that's yours

The numbers say this strategy behaves as designed from about $5,000. At $500 to $3,000 it mostly sits out or behaves erratically. Your options are to add capital, to paper trade at $5,000 or more only to learn how it behaves, or to wait. This note isn't investment advice, and the choice is yours.
