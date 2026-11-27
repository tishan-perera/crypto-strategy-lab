#!/usr/bin/env bash
# Rebuild the bot on a fresh Mac: venv, package, data, tests, setup check.
# Usage: scripts/bootstrap.sh [--skip-data] [--skip-tests] [--dry-run]
# --dry-run runs only read-only detection and prints the rest as "DRY: <cmd>".
set -euo pipefail

SKIP_DATA=0
SKIP_TESTS=0
DRY=0
for arg in "$@"; do
  case "$arg" in
    --skip-data) SKIP_DATA=1 ;;
    --skip-tests) SKIP_TESTS=1 ;;
    --dry-run) DRY=1 ;;
    *) echo "Unknown option: $arg" >&2
       echo "Usage: $0 [--skip-data] [--skip-tests] [--dry-run]" >&2
       exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="${BOOTSTRAP_ROOT:-$(dirname "$SCRIPT_DIR")}"
cd "$ROOT"

step() { echo "==> $1"; }
ok() { echo "ok${1:+ ($1)}"; }
fail() { echo "FAILED: $1"; exit 1; }

# run "<display>" cmd args... : print DRY line in dry-run, else run the command.
run() {
  local disp="$1"
  shift
  if [ "$DRY" -eq 1 ]; then
    echo "DRY: $disp"
  else
    "$@"
  fi
}

# Run a command from the cryptobt/ package directory.
in_pkg() { (cd "$ROOT/cryptobt" && "$@"); }

PYBIN=".venv/bin/python"

# 1. macOS only
step "Check macOS"
if [ "$(uname)" != "Darwin" ]; then
  fail "this script supports macOS only"
fi
ok

# 2. Find Python 3.12 (first match wins)
step "Find Python 3.12"
MODE=""
if [ -x "$PYBIN" ] && "$PYBIN" -V 2>&1 | grep -q '^Python 3\.12\.'; then
  MODE="reuse"
elif command -v uv >/dev/null 2>&1; then
  MODE="uv"
elif command -v python3.12 >/dev/null 2>&1; then
  MODE="venv"
else
  fail "Install uv: brew install uv (or https://docs.astral.sh/uv/)"
fi
ok "$MODE"

# 3. Create the venv unless reusing
step "Create venv"
case "$MODE" in
  reuse) ok "reusing .venv" ;;
  uv)
    run "uv venv -p 3.12 .venv" uv venv -p 3.12 .venv || fail "uv could not create .venv"
    ok ;;
  venv)
    run "python3.12 -m venv .venv" python3.12 -m venv .venv || fail "python3.12 could not create .venv"
    ok ;;
esac

# 4. Install the package (also on reuse; picks up new dependencies)
step "Install package"
CONSTRAINT=""
CONSTRAINT_DISP=""
if [ -f cryptobt/requirements.lock ]; then
  CONSTRAINT="-c cryptobt/requirements.lock"
  CONSTRAINT_DISP=" -c cryptobt/requirements.lock"
fi
if command -v uv >/dev/null 2>&1; then
  # shellcheck disable=SC2086
  run "uv pip install --python .venv/bin/python -e \"cryptobt[dev]\"$CONSTRAINT_DISP" \
    uv pip install --python "$PYBIN" -e "cryptobt[dev]" $CONSTRAINT || fail "package install failed"
else
  # shellcheck disable=SC2086
  run ".venv/bin/python -m pip install -e \"cryptobt[dev]\"$CONSTRAINT_DISP" \
    "$PYBIN" -m pip install -e "cryptobt[dev]" $CONSTRAINT || fail "package install failed"
fi
ok

# 5. Data (incremental; skips cached months)
step "Download data"
if [ "$SKIP_DATA" -eq 1 ]; then
  ok "skipped"
else
  run "cd cryptobt && ../.venv/bin/python -m cryptobt download" \
    in_pkg ../.venv/bin/python -m cryptobt download || fail "data download failed; rerun the script to resume"
  ok
fi

# 6. Tests
step "Run tests"
if [ "$SKIP_TESTS" -eq 1 ]; then
  ok "skipped"
else
  run "cd cryptobt && ../.venv/bin/python -m pytest -q" \
    in_pkg ../.venv/bin/python -m pytest -q || fail "tests failed"
  ok
fi

# 7. Final pass/fail check
step "Setup check"
if [ "$SKIP_DATA" -eq 1 ]; then
  run "cd cryptobt && ../.venv/bin/python -m cryptobt setup check --no-data" \
    in_pkg ../.venv/bin/python -m cryptobt setup check --no-data || fail "setup check reported a failing item"
else
  run "cd cryptobt && ../.venv/bin/python -m cryptobt setup check" \
    in_pkg ../.venv/bin/python -m cryptobt setup check || fail "setup check reported a failing item"
fi
ok

echo "Bootstrap complete. Next: see docs/setup.md"
