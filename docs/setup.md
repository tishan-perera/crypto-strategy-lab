# Setup: rebuild the bot, or move it to another Mac

This is the runbook for getting the project working on a Mac. There are two jobs:

- **A. Fresh rebuild.** A new clone becomes a working, tested install.
- **B. Move the paper bot.** The live paper record goes from the old Mac to the new one, so day N stays day N.

Section C lists the checks that only you can run, because they need the network.

The quickest route is to open Claude Code in the cloned folder, paste the repo link and say "set this up". The `rebuild-crypto-bot` skill follows this page and stops at every step that needs you. Everything below also works by hand.

All `python -m cryptobt` commands run from the `cryptobt/` folder with the project's own Python, `../.venv/bin/python`.

## A. Fresh rebuild

### What you need first

- **macOS.** The bot runs under launchd, so it is Mac only.
- **Homebrew and `uv`.** If Homebrew is missing, install it from https://brew.sh, or install `uv` without Homebrew with `curl -LsSf https://astral.sh/uv/install.sh | sh`. Then `brew install uv`. The script falls back to `python3.12 -m venv` if `uv` is missing, and stops with a clear message if neither exists.
- **Chrome is optional.** Nothing in the rebuild or the bot uses a browser except the dashboard, which any browser can open. `paper open` opens it in Google Chrome, or your default browser if Chrome is missing.
- **The `gh` login.** The repo is private, so `gh` must be signed in to your GitHub account. Run `brew install gh`, then `gh auth login`. Check with `gh auth status`. If it has expired, run `gh auth login` (or `gh auth refresh -h github.com`).
- **Python 3.12 download.** `uv venv -p 3.12` may download Python (from github.com), so the first run needs internet.
- **Internet access** to PyPI (packages), data.binance.vision (research data) and api.coinbase.com (live prices for the paper bot).

### 1. Clone

```
gh repo clone tishan-perera/crypto-strategy-lab ~/Crypto-Bot
cd ~/Crypto-Bot
```

The repo is private, so run `gh auth login` first if this Mac is not signed in to GitHub.

### 2. Run the bootstrap script

```
scripts/bootstrap.sh
```

It is safe to run again. It prints one line per step and stops at the first failure with a hint:

1. Checks it is on macOS.
2. Finds Python 3.12 (`uv` first).
3. Creates `.venv`.
4. Installs the package with `pip install -e "cryptobt[dev]"`, pinned to the versions in `cryptobt/requirements.lock` (a constraint file, so rebuilds get the same dependencies).
5. Downloads the research data (`python -m cryptobt download`, about 38 MB, about 5 minutes). It skips months it already has.
6. Runs the test suite.
7. Runs `setup check`.

It ends with "Bootstrap complete. Next: see docs/setup.md".

Options:

- `--skip-data` skips the download, and the final check then runs with `--no-data`.
- `--skip-tests` skips the test suite.
- `--dry-run` prints the commands it would run and changes nothing.

The script never runs `launchctl`, never touches `cryptobt/paper/` and never pushes.

### 3. Check the result

```
cd cryptobt
../.venv/bin/python -m cryptobt setup check
```

It is read-only and prints PASS or FAIL for each item. These must pass:

- the venv and package import;
- the frozen strategy: `state/freeze.json` matches its recorded sha256;
- `state/holdout_verdicts.json` shows `s1_hp_trend` as a pass;
- the data cache is present (waived with `--no-data`);
- the paper-test protocol: `paper_protocol.json` matches `paper_protocol.sha256`, so the 8-week test's rules are the ones fixed in advance.

These are for information and never fail the check: the launch agents are installed, a paper record exists, and port 8791 is free or held by the dashboard.

The rebuild never re-runs `freeze` or `holdout`. The frozen settings that passed the holdout come from git, and the check proves they are untouched.

To start paper trading from day 1 on this Mac, follow [paper-trading.md](paper-trading.md). To carry an existing paper record across, use section B instead.

## B. Move the paper bot

> **Never run the bot on two Macs.** Two Macs trading the same record would split it into two different histories. Stop the old Mac's bot before you export, and keep it stopped.

### On the old Mac

1. **Stop the bot.** In Terminal:

   ```
   cd ~/Crypto-Bot/cryptobt
   ../.venv/bin/python -m cryptobt paper uninstall
   ```

   It prints commands and runs none of them. Run the two `launchctl bootout` lines it prints, then the two `rm` lines. This stops the bot and the dashboard, and frees the bot's lock (`paper/bot.lock`).

2. **Export the record.**

   ```
   ../.venv/bin/python -m cryptobt paper export
   ```

   It writes `~/Desktop/cryptobt-paper-<UTC time>.tar.gz`, or the path you give with `--out FILE`. It refuses if the bot is still running, or if a dashboard command is still waiting in `paper/commands/inbox/`. The file holds the whole record except the dashboard key, the lock, the plain-text logs and `alerts.json` (the notifications this Mac already showed; the new Mac shows the open ones again). `logs/events.jsonl` is kept. It records the git commit too.

3. **Copy the file** to the new Mac with AirDrop or a USB drive.

### On the new Mac

1. **Do the rebuild** in section A.

2. **Import the record.** From `~/Crypto-Bot/cryptobt`:

   ```
   ../.venv/bin/python -m cryptobt paper import ~/Downloads/cryptobt-paper-<UTC time>.tar.gz
   ```

   It checks every file's checksum and test-loads the saved state before it writes anything. It refuses, and changes nothing, when:

   - a paper bot is already running on this Mac;
   - a checksum does not match;
   - the saved state cannot be loaded by this code;
   - a record already exists here (add `--replace` to keep the old one aside as `paper.bak-<UTC time>` and import);
   - this clone does not contain the commit the record was exported from. Pull the latest code first. If you are sure the code is compatible, add `--allow-commit-mismatch`.

   Anything already in `cryptobt/paper/` (an old record with `--replace`, or leftovers such as an old key or logs) is first moved to `cryptobt/paper.bak-<UTC time>`. Nothing is deleted. This Mac keeps its own dashboard key, so a bookmarked dashboard link keeps working.

3. **Start the bot.**

   ```
   ../.venv/bin/python -m cryptobt paper install
   ```

   It writes the two launch agent files and prints two `launchctl bootstrap` lines. Run those two lines yourself. The bot starts at once and logs the gap since the last processed bar as downtime.

4. **Open the dashboard.**

   ```
   ../.venv/bin/python -m cryptobt paper open
   ```

   It opens the dashboard in Google Chrome (or your default browser), already logged in with this Mac's key. If you'd rather copy the link yourself, `../.venv/bin/python -m cryptobt paper url` prints it. Don't paste the link anywhere else.

5. **Check everything.**

   ```
   ../.venv/bin/python -m cryptobt setup check
   ```

   The launch agents and the paper record should now show as present.

### If an import is interrupted

Import never deletes anything. If it stopped partway, or you used `--replace` and want the old record back, the earlier contents are in `cryptobt/paper.bak-<UTC time>`. Restore them in your own Terminal, in this order:

1. **Stop the bot first, if it is running.** A restore must never happen under a running bot.

   ```
   cd ~/Crypto-Bot/cryptobt
   ../.venv/bin/python -m cryptobt paper uninstall
   ```

   Run the two `launchctl bootout` lines it prints. You can skip its `rm` lines here, because step 4 rewrites those files anyway.

2. **Put the old record back.**

   ```
   mv paper paper.failed-import
   mv paper.bak-<UTC time> paper
   ```

   Use the exact folder name that `ls -d paper.bak-*` shows. If there is no `paper` folder, skip the first `mv`.

3. **Confirm it.**

   ```
   ../.venv/bin/python -m cryptobt paper status
   ../.venv/bin/python -m cryptobt setup check
   ```

   `paper status` should show the day and equity you expect.

4. **Start the bot again.** Run `../.venv/bin/python -m cryptobt paper install` and the two `launchctl bootstrap` lines it prints.

An import that was hard-killed (for example, the Mac lost power) can leave a hidden temp folder named `cryptobt/.paper-import-<random>`. It holds only unpacked copies from the archive, never your record. Once nothing is running, you can remove it by hand (`ls -a` shows it). Claude never removes it.

## C. Manual checks

The sandbox in Claude Code blocks PyPI and Binance, so these two checks are for you to run in your own Terminal.

1. **The real data download.**

   ```
   cd ~/Crypto-Bot/cryptobt
   ../.venv/bin/python -m cryptobt download
   ../.venv/bin/python -m cryptobt setup check
   ```

   The download should finish with "download complete", and the data cache item should pass.

2. **One fresh-clone run in a temp folder.** This proves a clean clone rebuilds without anything left over from this Mac.

   ```
   cd "$(mktemp -d)"
   gh repo clone tishan-perera/crypto-strategy-lab kit-test
   cd kit-test
   scripts/bootstrap.sh --skip-data
   ```

   It should end with "Bootstrap complete". Delete the temp folder afterwards. It holds no paper record.

For running the paper bot day to day (the dashboard, Stop, logs, keeping the Mac awake), see [paper-trading.md](paper-trading.md).
