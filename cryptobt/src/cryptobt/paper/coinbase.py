"""Public, read-only Coinbase market-data client.

This is the only module in the paper package that touches the network. It uses
three public GET endpoints under ``{COINBASE}/market/`` and nothing else.
"""
from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from typing import Any, Literal

import pandas as pd
import requests

from cryptobt.pipeline import COINBASE, _find_perp

Granularity = Literal["FIFTEEN_MINUTE", "ONE_DAY"]

_BAR_SECONDS = {"FIFTEEN_MINUTE": 15 * 60, "ONE_DAY": 24 * 3600}
_MAX_ROWS = 300
_BACKOFF = (1, 2, 4)
_COLUMNS = ["open", "high", "low", "close", "volume"]
_PRODUCT_ID = re.compile(r"^[A-Z0-9-]+$")


def _check_product_id(product_id: str) -> None:
    if not isinstance(product_id, str) or not _PRODUCT_ID.match(product_id):
        raise ValueError(f"invalid product id: {product_id!r}")


class MarketDataError(Exception):
    """A market-data request failed (after retries where retrying makes sense)."""


class CoinbasePublic:
    def __init__(self, session: Any = None, base: str = COINBASE,
                 sleep: Callable[[float], None] = time.sleep):
        if session is None:
            session = requests.Session()
            # Never pick up ~/.netrc credentials or proxy env vars: public data only.
            session.trust_env = False
        self.session = session
        self.base = base
        self._sleep = sleep

    def _get(self, path: str, params: dict | None = None) -> dict:
        url = f"{self.base}{path}"
        last = "no attempt"
        for attempt in range(len(_BACKOFF) + 1):
            if attempt:
                self._sleep(_BACKOFF[attempt - 1])
            try:
                resp = self.session.get(url, params=params, timeout=30)
            except requests.RequestException as e:
                last = f"{type(e).__name__}: {e}"
                continue
            code = resp.status_code
            if code == 429 or code >= 500:
                last = f"HTTP {code}"
                continue
            if code >= 400:
                raise MarketDataError(f"GET {url} failed: HTTP {code}")
            try:
                data = resp.json()
            except ValueError as e:
                raise MarketDataError(f"GET {url} returned invalid JSON: {e}") from e
            if not isinstance(data, dict):
                raise MarketDataError(f"GET {url} returned {type(data).__name__}, expected an object")
            return data
        raise MarketDataError(f"GET {url} failed after {len(_BACKOFF)} retries: {last}")

    def verify_products(self, expected: dict[str, str]) -> dict[str, str]:
        products = self._get("/market/products", {"product_type": "FUTURE"}).get("products") or []
        if not isinstance(products, list):
            raise MarketDataError("products payload is not a list")
        by_id = {str(p.get("product_id")): p for p in products if isinstance(p, dict)}
        problems = []
        for symbol, pid in expected.items():
            prod = by_id.get(pid)
            if prod is None:
                problems.append(f"{symbol}: product {pid} not found")
                continue
            root = symbol.removesuffix("USDT")
            if _find_perp([prod], root) != pid:
                problems.append(f"{symbol}: product {pid} is not perpetual-style")
        if problems:
            raise RuntimeError("product verification failed: " + "; ".join(problems))
        return dict(expected)

    def candles(self, product_id: str, granularity: Granularity,
                start: pd.Timestamp, end: pd.Timestamp) -> pd.DataFrame:
        # Unknown granularity is a programming error: ValueError at call time.
        if granularity not in _BAR_SECONDS:
            raise ValueError(f"unknown granularity {granularity!r}")
        _check_product_id(product_id)
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("start and end must be timezone-aware")
        step = _BAR_SECONDS[granularity]
        span = pd.Timedelta(seconds=step * _MAX_ROWS)
        rows: dict[pd.Timestamp, list[float]] = {}
        t = start
        while t < end:
            t2 = min(t + span, end)
            data = self._get(f"/market/products/{product_id}/candles",
                             {"start": str(int(t.timestamp())), "end": str(int(t2.timestamp())),
                              "granularity": granularity})
            try:
                for c in data.get("candles") or []:
                    key = pd.Timestamp(int(c["start"]), unit="s", tz="UTC")
                    rows[key] = [float(c[k]) for k in _COLUMNS]
            except (KeyError, TypeError, ValueError, OverflowError) as e:
                raise MarketDataError(f"malformed candle row for {product_id}: {type(e).__name__}: {e}") from e
            t = t2
        df = pd.DataFrame.from_dict(rows, orient="index", columns=_COLUMNS, dtype="float64")
        df.index = pd.DatetimeIndex(df.index, tz="UTC") if df.empty else df.index
        df.index.name = None
        return df.sort_index()

    def funding(self, product_id: str) -> tuple[float, pd.Timestamp, float | None] | None:
        """``(rate, last_funding_time, interval_seconds)`` or None when the rate or time is
        missing, unparsable or non-finite.

        Coinbase puts ``funding_rate``, ``funding_time`` and ``funding_interval`` (e.g.
        "3600s") directly on ``future_product_details``; ``perpetual_details`` is read only as
        a fallback for a field missing there. ``funding_time`` is the LAST settlement time,
        not the next one. The interval is optional (None when absent or unparsable)."""
        _check_product_id(product_id)
        data = self._get(f"/market/products/{product_id}")
        fpd = data.get("future_product_details")
        fpd = fpd if isinstance(fpd, dict) else {}
        perp = fpd.get("perpetual_details")
        perp = perp if isinstance(perp, dict) else {}

        def field(name: str):
            for src in (fpd, perp):
                v = src.get(name)
                if v is not None and v != "":
                    return v
            return None

        try:
            rate = float(field("funding_rate"))
            when = pd.Timestamp(field("funding_time"))
        except (TypeError, ValueError):
            return None
        if not math.isfinite(rate) or pd.isna(when):
            return None
        when = when.tz_localize("UTC") if when.tzinfo is None else when.tz_convert("UTC")
        return rate, when, _interval_seconds(field("funding_interval"))


def _interval_seconds(raw) -> float | None:
    """ "3600s" (or a bare number of seconds) -> 3600.0; anything else -> None."""
    if raw is None:
        return None
    text = str(raw).strip()
    text = text[:-1] if text.endswith("s") else text
    try:
        sec = float(text)
    except ValueError:
        return None
    return sec if math.isfinite(sec) and sec > 0 else None
