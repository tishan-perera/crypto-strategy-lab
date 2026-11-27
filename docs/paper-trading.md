# Paper trading runbook

## What this is

The bot trades pretend money. It starts with $5,000 and follows the `s1_hp_trend` strategy, using the settings frozen in `cryptobt/state/freeze.json`. Prices are real, read from Coinbase's public market data for BTC and ETH futures. It places no orders, and it needs no API keys or Coinbase login.

The bot ignores HTTP proxy environment variables (`trust_env=False`), so it needs direct internet access to api.coinbase.com.

Paper day 1 is the day you first start it. Nothing is backfilled before that.

## One-time install

Run these from the `cryptobt/` folder, using the project's own Python:

```
cd ~/Crypto-Bot/cryptobt
../.venv/bin/python -m cryptobt paper install
```

It writes two small files into `~/Library/LaunchAgents/` (the bot and the dashboard) and prints two lines that start with `launchctl bootstrap`. Copy those two lines into Terminal and run them. The install command never runs them for you. If the files already exist, it overwrites them and says so.

The `launchctl bootstrap` lines start both programs straight away (they are set to run at load), so paper day 1 begins the moment you run them, not at your next login. Run them when you want the paper record to start.

After that, both start every time you log in. They restart on their own only if they crash. Only one copy of the bot can run at a time. A second `paper run` says so and exits.

## Open the dashboard

```
cd ~/Crypto-Bot/cryptobt
../.venv/bin/python -m cryptobt paper open
```

This opens the dashboard in Google Chrome, already logged in. Use `--browser "Safari"` (any macOS app name) for another browser. If no browser can be opened, it prints the link instead. The login lasts 30 days in that browser, so a browser restart doesn't log you out.

To copy the link instead, run `paper url`. Use it exactly as printed, with `127.0.0.1`: a login on `localhost` doesn't carry over. The page is served on 127.0.0.1:8791 and is only reachable from this Mac. The key is stored in `cryptobt/paper/dashboard.key`, and it is never written to a log file.

If you see "This browser isn't logged in", run `paper open` again.

`paper open` and `paper url` both use the key, so run them in your own Terminal. Claude Code never runs them; it gives you the line to run.

`paper dashboard` serves the page from a Terminal window, for when the login agent isn't installed. If the agent already runs it, `paper dashboard` says so and prints the link.

To change the key (for example if the link was shared by mistake):

1. Delete `cryptobt/paper/dashboard.key`.
2. Restart the dashboard so it makes a new key: `launchctl kickstart -k gui/$(id -u)/com.cryptobt.paper-dashboard`
3. Print the new link with `../.venv/bin/python -m cryptobt paper url` and open it. The old link and any browser that used it stop working.

For a quick text summary instead: `../.venv/bin/python -m cryptobt paper status`. It shows the state, equity, day number, last check, the code it runs and anything that needs you.

## Notifications

While the dashboard runs, it posts a macOS notification the first time each Needs you item appears: the bot stopped or not responding, missed checks, stale data, the loss limit, paper drifting from the replay, a target that differs from a fresh recomputation, code that needs a restart, and the end of the paper test. Each one is posted once; it is posted again only if it clears and comes back. Notifications are local banners: nothing leaves the Mac. If none appear, allow notifications for Script Editor in System Settings → Notifications.

## The paper test

`cryptobt/paper_protocol.json` fixes, in advance, how long the paper test runs and what it checks: 56 days from 2026-11-27 16:00 UTC (ending 2027-01-22), correlation with the replay of the same days of at least 0.90, worst drawdown under 20%, at least 95% of checks made on time, and no unexplained drift from the replay at the end. A sha256 file next to it flags any later edit, and git history shows when it was decided.

The Paper test card shows each check as pending until the end (a drawdown breach fails at once), then pass or fail. At the end, Needs you asks you to review the result. The bot keeps running until you stop it. What to do with the result is your decision.

## Checks the bot makes on itself

- **Replay comparison** (daily): re-runs the bot's own targets on its own stored bars. It catches accounting and fill bugs.
- **Target check** (daily, an hour after each new target): re-fetches Coinbase's daily candles and recomputes the target the research way. A different sign, or a gap above 0.01 of equity, shows under Needs you. It catches bad daily data and target-code bugs that the replay comparison can't see.
- **Funding**: an hourly settlement is charged at the bar it settles in. The bot waits up to 30 seconds for Coinbase to report it.

## Updating the code

The login agents run whatever is checked out in `~/Crypto-Bot`. After merging a change there, restart both programs so they run it:

```
launchctl kickstart -k gui/$(id -u)/com.cryptobt.paper-bot
launchctl kickstart -k gui/$(id -u)/com.cryptobt.paper-dashboard
```

The bot resumes from its saved state. Until both are restarted, Needs you shows "The code changed since … started", with the exact line to run.

## The controls

- **Pause**: no new orders. If the day's loss reaches the 3% limit, the book is still flattened. **Resume** undoes it.
- **Flatten now**: type `FLATTEN` to confirm. At the next 15-minute bar's open it closes every position, then pauses.
- **Stop bot**: type `STOP` to confirm. It saves its state and exits.

The bot checks for button presses every 5 seconds. Every press is logged.

## Stop stays stopped

After Stop, the bot stays stopped, including after you log in again or after a crash. To run it again:

```
../.venv/bin/python -m cryptobt paper start
```

That clears the stop and prints the command to restart the bot:

```
launchctl kickstart -k gui/$(id -u)/com.cryptobt.paper-bot
```

Run that line yourself. If you never installed the agents, `paper start` tells you to run `python -m cryptobt paper run` in a Terminal window instead.

## The Mac must stay awake

The bot only sees prices while the Mac is awake and online. Keep it plugged in with the lid open. While it runs, it asks macOS not to idle-sleep. If the Mac sleeps or the bot is down anyway, the missed checks are logged as downtime. They are never replayed afterwards, and the dashboard shows them under Needs you.

After the Mac wakes, the dashboard may show "Not responding" for up to 15 minutes. The bot is running, but it only records a check at the next 15-minute bar. The label clears after that check.

## Logs

Everything is in `cryptobt/paper/`:

- `logs/events.jsonl`: what the bot did, including pretend fills, downtime and every command.
- `logs/run.log` and `logs/dashboard.log`: what each program printed, including errors.
- `state.json`, `snapshot.json` and `bars/`: the saved state, the dashboard's data and the stored price bars.
- `alerts.json`: which Needs you notifications this Mac has already posted.

This folder is not committed to git.

## Moving to another Mac, or rebuilding

Follow [setup.md](setup.md): section A rebuilds the repo on a Mac, section B moves this paper record with `paper export` and `paper import`. Only one Mac runs the bot at a time, so stop it here first. The export carries the whole record except the dashboard key, the lock, `logs/run.log`, `logs/dashboard.log` and `alerts.json`; the new Mac makes its own key and posts any open Needs you items again. `../.venv/bin/python -m cryptobt setup check` then confirms the new Mac, including that `paper_protocol.json` still matches its sha256.

## Uninstall

```
../.venv/bin/python -m cryptobt paper uninstall
```

It prints `launchctl bootout` lines and `rm` lines. Run them yourself. It deletes nothing on its own. Your paper history in `cryptobt/paper/` stays until you delete that folder.

## What this is not

This is not live trading. No real money is involved, the bot has no way to place an order, and the dashboard has no switch to turn live trading on.
