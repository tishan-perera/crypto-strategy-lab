"""Load cached Binance archives into aligned UTC bar frames and funding series."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Sequence, TypeVar

import numpy as np
import pandas as pd

from cryptobt.config import Period

BASE_FREQ = "15min"
_KLINE_COLS = [
    "open_time", "open", "high", "low", "close", "volume", "close_time",
    "quote_volume", "count", "taker_buy_volume", "taker_buy_quote_volume", "ignore",
]
_FUNDING_COLS = ["calc_time", "funding_interval_hours", "last_funding_rate"]
_OHLCV = ["open", "high", "low", "close", "volume"]

T = TypeVar("T", pd.DataFrame, pd.Series)


def _read_csvs(paths: Sequence[Path], names: list[str]) -> pd.DataFrame:
    """Read zipped CSVs; header row is optional (detected by a non-numeric first cell)."""
    frames = []
    for p in paths:
        if p.stat().st_size == 0:  # 404 marker
            continue
        with zipfile.ZipFile(p) as z:
            for member in z.namelist():
                raw = z.read(member).decode()
                first = raw.split(",", 1)[0].strip()
                header = None if first.lstrip("-").isdigit() else 0
                frames.append(pd.read_csv(io.StringIO(raw), header=header, names=names if header is None else None,
                                          usecols=range(len(names)) if header is None else None))
    if not frames:
        return pd.DataFrame(columns=names)
    df = pd.concat(frames, ignore_index=True)
    df.columns = names
    return df


def _to_utc(ts: pd.Series) -> pd.DatetimeIndex:
    """Epoch ms or µs (by digit count) to a UTC DatetimeIndex."""
    v = ts.astype("int64").to_numpy()
    ns = np.where(np.abs(v) >= 10**15, v * 1_000, v * 1_000_000)
    return pd.DatetimeIndex(ns.astype("datetime64[ns]"), tz="UTC")


def _files(cache_dir: Path, kind: str, symbol: str) -> list[Path]:
    return sorted((Path(cache_dir) / kind / symbol).glob("*.zip"))


def _raw_bars(symbol: str, cache_dir: Path) -> pd.DataFrame:
    df = _read_csvs(_files(cache_dir, "klines", symbol), _KLINE_COLS)
    if df.empty:
        raise ValueError(f"no cached data for {symbol}")
    df.index = _to_utc(df["open_time"])
    df = df[_OHLCV].astype(float)
    return df[~df.index.duplicated(keep="last")].sort_index()


def _fill_own_span(df: pd.DataFrame) -> pd.DataFrame:
    """Reindex to a full 15m grid between the symbol's first and last bar; gaps become stale."""
    grid = pd.date_range(df.index[0], df.index[-1], freq=BASE_FREQ, tz="UTC")
    out = df.reindex(grid)
    stale = out["close"].isna()
    out["close"] = out["close"].ffill()
    for col in ("open", "high", "low"):
        out[col] = out[col].fillna(out["close"])
    out["volume"] = out["volume"].fillna(0.0)
    out["stale"] = stale
    return out


def _resample(df: pd.DataFrame, freq: str) -> pd.DataFrame:
    r = df.resample(freq, label="left", closed="left")
    out = pd.DataFrame({
        "open": r["open"].first(), "high": r["high"].max(), "low": r["low"].min(),
        "close": r["close"].last(), "volume": r["volume"].sum(min_count=1),
        # all 15m bars stale; NaN (unlisted) bars count as not stale
        "stale": r["stale"].min().astype(bool),
    })
    return out


def load_bars(symbols: Sequence[str], freq: str, cache_dir: Path) -> dict[str, pd.DataFrame]:
    """Bars per symbol on one shared UTC grid of bar open times.

    freq is "15min", "1h" or "1D". Before a symbol's first bar (and after its last)
    values are NaN and stale is False; gaps inside its span are forward-filled
    with stale=True.
    """
    own = {s: _fill_own_span(_raw_bars(s, cache_dir)) for s in symbols}
    grid = pd.date_range(min(d.index[0] for d in own.values()),
                         max(d.index[-1] for d in own.values()), freq=BASE_FREQ, tz="UTC")
    out = {}
    for s, d in own.items():
        full = d.reindex(grid)
        full["stale"] = full["stale"].fillna(False).astype(bool)
        out[s] = full if freq == BASE_FREQ else _resample(full, freq)
    return out


def load_funding(symbols: Sequence[str], cache_dir: Path) -> dict[str, pd.Series]:
    """Raw funding rates per symbol, indexed by settlement time (UTC)."""
    out = {}
    for s in symbols:
        df = _read_csvs(_files(cache_dir, "funding", s), _FUNDING_COLS)
        ser = pd.Series(df["last_funding_rate"].astype(float).to_numpy(),
                        index=_to_utc(df["calc_time"]), name=s)
        out[s] = ser[~ser.index.duplicated(keep="last")].sort_index()
    return out


def align_funding(rates: pd.Series, index: pd.DatetimeIndex) -> pd.Series:
    """Sum rates into the bar whose [open, next_open) contains each timestamp; 0.0 elsewhere."""
    out = pd.Series(0.0, index=index)
    if len(rates) == 0 or len(index) < 2:
        return out
    pos = index.searchsorted(rates.index, side="right") - 1
    end = index[-1] + (index[-1] - index[-2])
    ok = (pos >= 0) & (rates.index < end)
    sums = rates[ok].groupby(pos[ok]).sum()
    out.iloc[sums.index.to_numpy()] = sums.to_numpy()
    return out


def slice_period(obj: T, period: Period) -> T:
    """Rows with start <= index < period.end_exclusive (open-ended when end is None)."""
    mask = obj.index >= period.start
    if period.end_exclusive is not None:
        mask &= obj.index < period.end_exclusive
    return obj[mask]
