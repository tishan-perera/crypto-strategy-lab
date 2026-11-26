"""Download and cache Binance USD-M futures monthly archives (data.binance.vision)."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path
from typing import Literal, Sequence

import pandas as pd
import requests

BASE = "https://data.binance.vision/data/futures/um/monthly"
Kind = Literal["klines", "funding"]


def _url(kind: Kind, symbol: str, year: int, month: int) -> str:
    ym = f"{year}-{month:02d}"
    if kind == "klines":
        return f"{BASE}/klines/{symbol}/15m/{symbol}-15m-{ym}.zip"
    return f"{BASE}/fundingRate/{symbol}/{symbol}-fundingRate-{ym}.zip"


def cache_path(kind: Kind, symbol: str, year: int, month: int, cache_dir: Path) -> Path:
    name = f"{symbol}-15m-{year}-{month:02d}" if kind == "klines" else f"{symbol}-fundingRate-{year}-{month:02d}"
    return Path(cache_dir) / kind / symbol / f"{name}.zip"


def _zip_ok(content: bytes) -> bool:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            return z.testzip() is None
    except zipfile.BadZipFile:
        return False


def download_month(kind: Kind, symbol: str, year: int, month: int, cache_dir: Path) -> Path:
    """Fetch one monthly archive into the cache and return its path.

    Cached months are skipped. A 404 (month before listing) writes a zero-byte
    marker so it is not requested again. A corrupt zip is fetched one more time.
    """
    path = cache_path(kind, symbol, year, month, cache_dir)
    if path.exists():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    url = _url(kind, symbol, year, month)
    for _ in range(2):
        resp = requests.get(url, timeout=60)
        if resp.status_code == 404:
            path.write_bytes(b"")
            return path
        resp.raise_for_status()
        if _zip_ok(resp.content):
            path.write_bytes(resp.content)
            return path
    raise RuntimeError(f"corrupt zip after retry: {url}")


def download_all(symbols: Sequence[str], start: pd.Timestamp, end: pd.Timestamp, cache_dir: Path) -> None:
    """Download klines and funding for every month touching [start, end]."""
    months = pd.period_range(start.tz_localize(None) if start.tzinfo else start,
                             end.tz_localize(None) if end.tzinfo else end, freq="M")
    for sym in symbols:
        for p in months:
            for kind in ("klines", "funding"):
                download_month(kind, sym, p.year, p.month, cache_dir)
