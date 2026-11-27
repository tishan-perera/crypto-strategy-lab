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
../.venv/bin/python -m cryptobt paper dashboard
```

This prints one address, `http://127.0.0.1:8791/?key=...`. Open it in your browser. The page is only reachable from this Mac. The key is stored in `cryptobt/paper/dashboard.key`.

If you installed the agents, the dashboard is already running, so `paper dashboard` in a Terminal will fail because port 8791 is taken. Use this instead to print the address:

```
../.venv/bin/python -m cryptobt paper url
```

The key is never written to a log file. Only a Terminal window or `paper url` shows it.

To change the key (for example if the link was shared by mistake):

1. Delete `cryptobt/paper/dashboard.key`.
2. Restart the dashboard so it makes a new key: `launchctl kickstart -k gui/$(id -u)/com.cryptobt.paper-dashboard`
3. Print the new link with `../.venv/bin/python -m cryptobt paper url` and open it. The old link and any browser that used it stop working.

For a quick text summary instead: `../.venv/bin/python -m cryptobt paper status`. It shows the state, equity, day number, last check and anything that needs you.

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

This folder is not committed to git.

## Uninstall

```
../.venv/bin/python -m cryptobt paper uninstall
```

It prints `launchctl bootout` lines and `rm` lines. Run them yourself. It deletes nothing on its own. Your paper history in `cryptobt/paper/` stays until you delete that folder.

## What this is not

This is not live trading. No real money is involved, the bot has no way to place an order, and the dashboard has no switch to turn live trading on.
