"""Download and cache Binance USD-M futures monthly archives (data.binance.vision)."""
from __future__ import annotations

import io
import os
import zipfile
from pathlib import Path
from typing import Literal, Sequence

import pandas as pd
import requests

BASE = "https://data.binance.vision/data/futures/um/monthly"
Kind = Literal["klines", "funding"]


class CorruptDownload(RuntimeError):
    """An archive was still not a valid zip after one retry."""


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


def _atomic_write(path: Path, content: bytes) -> None:
    """Write via a temp file in the same directory and os.replace, so a crash never
    leaves a partial zip under the final name."""
    tmp = path.with_name(path.name + f".part{os.getpid()}")
    try:
        tmp.write_bytes(content)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def download_month(kind: Kind, symbol: str, year: int, month: int, cache_dir: Path) -> Path:
    """Fetch one monthly archive into the cache and return its path.

    Valid cached months are skipped. A cached non-empty file that is not a valid zip
    is deleted and fetched again. A 404 (month before listing) writes a zero-byte
    marker so it is not requested again. A corrupt download is fetched one more time.
    Files are written atomically.
    """
    path = cache_path(kind, symbol, year, month, cache_dir)
    if path.exists():
        if path.stat().st_size == 0 or _zip_ok(path.read_bytes()):
            return path
        path.unlink()  # corrupt cached archive: re-download below
    path.parent.mkdir(parents=True, exist_ok=True)
    url = _url(kind, symbol, year, month)
    for _ in range(2):
        resp = requests.get(url, timeout=60)
        if resp.status_code == 404:
            _atomic_write(path, b"")
            return path
        resp.raise_for_status()
        if _zip_ok(resp.content):
            _atomic_write(path, resp.content)
            return path
    raise CorruptDownload(f"corrupt zip after retry: {url}")


def download_all(symbols: Sequence[str], start: pd.Timestamp, end: pd.Timestamp, cache_dir: Path) -> None:
    """Download klines and funding for every month touching [start, end].

    Only months strictly before the current UTC month are requested: Binance
    publishes a monthly archive after the month ends, and a 404 for the current
    month would otherwise leave a marker that hides it forever.

    404 markers (zero-byte files) are permanent: a month that 404s is never asked
    for again. Delete the marker file to retry it.
    """
    def naive(t: pd.Timestamp) -> pd.Timestamp:
        return t.tz_convert("UTC").tz_localize(None) if t.tzinfo else t

    current = pd.Timestamp.now(tz="UTC").tz_localize(None).to_period("M")
    months = [p for p in pd.period_range(naive(start), naive(end), freq="M") if p < current]
    for sym in symbols:
        for p in months:
            for kind in ("klines", "funding"):
                download_month(kind, sym, p.year, p.month, cache_dir)
