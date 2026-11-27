from pathlib import Path

import re

import pandas as pd
import pytest
import requests

from cryptobt import paper
from cryptobt.paper.coinbase import CoinbasePublic, MarketDataError
from cryptobt.pipeline import COINBASE

BTC = "BIP-20DEC30-CDE"
ETH = "ETP-20DEC30-CDE"


def ts(s):
    return pd.Timestamp(s, tz="UTC")


class _Resp:
    def __init__(self, payload=None, status=200):
        self._payload, self.status_code = payload, status

    def json(self):
        return self._payload


class _Session:
    """Fake session: ``handler(url, params)`` returns a _Resp or raises."""

    def __init__(self, handler):
        self.handler, self.calls = handler, []

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, dict(params or {}), timeout))
        return self.handler(url, params or {})


def _client(handler, sleeps=None):
    sess = _Session(handler)
    sl = sleeps if sleeps is not None else []
    return CoinbasePublic(session=sess, sleep=sl.append), sess


def _candle(t, close=100.0):
    return {"start": str(int(t.timestamp())), "low": str(close - 1), "high": str(close + 1),
            "open": str(close - 0.5), "close": str(close), "volume": "7"}


def test_candles_paginates_and_sorts():
    start = ts("2026-01-01")
    end = start + pd.Timedelta(minutes=15 * 450)  # 450 bars -> 2 chunks

    def handler(url, params):
        s, e = int(params["start"]), int(params["end"])
        assert (e - s) <= 300 * 900
        bars = [pd.Timestamp(x, unit="s", tz="UTC") for x in range(s, e, 900)]
        rows = [_candle(b, 100 + (b - start).total_seconds() / 900) for b in bars]
        if s == int(start.timestamp()):
            rows.append(rows[0])  # duplicate row
        return _Resp({"candles": rows[::-1]})  # newest first

    cb, sess = _client(handler)
    df = cb.candles(BTC, "FIFTEEN_MINUTE", start, end)
    assert len(sess.calls) == 2
    assert all(c[1]["granularity"] == "FIFTEEN_MINUTE" and c[2] == 30 for c in sess.calls)
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    assert df.index.is_monotonic_increasing and df.index.is_unique
    assert df.index.tz is not None and str(df.index.tz) == "UTC"
    assert len(df) == 450
    assert df.index[0] == start and df.index[-1] == end - pd.Timedelta(minutes=15)
    assert all(dt == "float64" for dt in df.dtypes.astype(str))
    assert df["close"].iloc[0] == 100.0


def test_candles_daily_chunk_is_300_days():
    start = ts("2024-01-01")
    cb, sess = _client(lambda u, p: _Resp({"candles": []}))
    df = cb.candles(BTC, "ONE_DAY", start, start + pd.Timedelta(days=301))
    assert len(sess.calls) == 2 and df.empty
    assert list(df.columns) == ["open", "high", "low", "close", "volume"]
    s, e = int(sess.calls[0][1]["start"]), int(sess.calls[0][1]["end"])
    assert e - s == 300 * 86400


def _products():
    return {"products": [
        {"product_id": BTC, "display_name": "BTC PERP", "base_currency_id": "BTC",
         "future_product_details": {"contract_root_unit": "BTC", "contract_expiry_type": "PERPETUAL"}},
        {"product_id": ETH, "display_name": "ETH Perp Style", "base_currency_id": "ETH",
         "future_product_details": {"contract_root_unit": "ETH", "contract_expiry_type": "EXPIRING",
                                    "group_description": "Nano Ether Perp-style"}},
        {"product_id": "BIT-27MAR26-CDE", "display_name": "BTC 27 Mar", "base_currency_id": "BTC",
         "future_product_details": {"contract_root_unit": "BTC", "contract_expiry_type": "EXPIRING"}},
    ]}


def test_verify_products_ok():
    cb, sess = _client(lambda u, p: _Resp(_products()))
    assert cb.verify_products({"BTCUSDT": BTC, "ETHUSDT": ETH}) == {"BTCUSDT": BTC, "ETHUSDT": ETH}
    assert sess.calls[0][0] == f"{COINBASE}/market/products"
    assert sess.calls[0][1] == {"product_type": "FUTURE"}


def test_verify_products_rejects_non_perp():
    cb, _ = _client(lambda u, p: _Resp(_products()))
    with pytest.raises(RuntimeError, match="BIT-27MAR26-CDE"):
        cb.verify_products({"BTCUSDT": "BIT-27MAR26-CDE"})
    with pytest.raises(RuntimeError, match="NOPE-1"):
        cb.verify_products({"BTCUSDT": BTC, "ETHUSDT": "NOPE-1"})


def _detail(perp):
    return _Resp({"product_id": BTC, "future_product_details": {"perpetual_details": perp}})


def test_funding_parses():
    cb, sess = _client(lambda u, p: _detail({"funding_rate": "0.000125",
                                             "funding_time": "2026-11-26T16:00:00Z"}))
    rate, when, interval = cb.funding(BTC)
    assert rate == pytest.approx(0.000125) and when == ts("2026-11-26T16:00:00")
    assert interval is None
    assert sess.calls[0][0] == f"{COINBASE}/market/products/{BTC}"


def test_funding_reads_future_product_details_shape():
    # the live shape (task 10): values sit on future_product_details, perpetual_details is empty
    payload = {"product_id": BTC, "future_product_details": {
        "contract_expiry_type": "EXPIRING",
        "funding_rate": "0.000011",
        "funding_time": "2026-11-27T00:00:00Z",
        "funding_interval": "3600s",
        "perpetual_details": {"open_interest": "", "funding_rate": "", "funding_time": None,
                              "max_leverage": ""},
    }}
    cb, _ = _client(lambda u, p: _Resp(payload))
    rate, when, interval = cb.funding(BTC)
    assert rate == pytest.approx(0.000011)
    assert when == ts("2026-11-27T00:00:00")
    assert interval == 3600.0


def test_funding_falls_back_to_perpetual_details():
    cb, _ = _client(lambda u, p: _detail({"funding_rate": "0.0002",
                                          "funding_time": "2026-11-27T01:00:00Z",
                                          "funding_interval": "3600s"}))
    assert cb.funding(BTC) == (pytest.approx(0.0002), ts("2026-11-27T01:00:00"), 3600.0)


@pytest.mark.parametrize("interval", [None, "", "abc", "-5s", "infs"])
def test_funding_bad_interval_is_none(interval):
    cb, _ = _client(lambda u, p: _Resp({"future_product_details": {
        "funding_rate": "0.0001", "funding_time": "2026-11-27T00:00:00Z",
        "funding_interval": interval}}))
    rate, when, got = cb.funding(BTC)
    assert rate == pytest.approx(0.0001) and got is None


@pytest.mark.parametrize("perp", [
    None, {}, {"funding_rate": "0.1"}, {"funding_time": "2026-11-26T16:00:00Z"},
    {"funding_rate": "abc", "funding_time": "2026-11-26T16:00:00Z"},
    {"funding_rate": "0.1", "funding_time": "not a time"},
])
def test_funding_absent_returns_none(perp):
    cb, _ = _client(lambda u, p: _detail(perp))
    assert cb.funding(BTC) is None


def test_funding_no_future_details_returns_none():
    cb, _ = _client(lambda u, p: _Resp({"product_id": BTC}))
    assert cb.funding(BTC) is None


def test_http_error_retries_then_raises():
    sleeps = []
    cb, sess = _client(lambda u, p: _Resp({}, 503), sleeps)
    with pytest.raises(MarketDataError):
        cb.funding(BTC)
    assert sleeps == [1, 2, 4]
    assert len(sess.calls) == 4


def test_retries_429_and_connection_errors_then_succeeds():
    sleeps, n = [], {"i": 0}

    def handler(url, params):
        n["i"] += 1
        if n["i"] == 1:
            return _Resp({}, 429)
        if n["i"] == 2:
            raise requests.ConnectionError("boom")
        return _detail({"funding_rate": "0.1", "funding_time": "2026-11-26T16:00:00Z"})

    cb, _ = _client(handler, sleeps)
    assert cb.funding(BTC)[0] == 0.1
    assert sleeps == [1, 2]


def test_connection_error_exhausts_retries():
    sleeps = []

    def handler(url, params):
        raise requests.ConnectionError("down")

    cb, sess = _client(handler, sleeps)
    with pytest.raises(MarketDataError):
        cb.funding(BTC)
    assert sleeps == [1, 2, 4] and len(sess.calls) == 4


def test_other_4xx_raises_immediately():
    sleeps = []
    cb, sess = _client(lambda u, p: _Resp({}, 404), sleeps)
    with pytest.raises(MarketDataError):
        cb.funding(BTC)
    assert sleeps == [] and len(sess.calls) == 1


def test_only_public_market_endpoints():
    def handler(url, params):
        if url.endswith("/candles"):
            return _Resp({"candles": []})
        if url.endswith("/market/products"):
            return _Resp(_products())
        return _detail({})

    cb, sess = _client(handler)
    cb.verify_products({"BTCUSDT": BTC})
    cb.candles(BTC, "ONE_DAY", ts("2026-01-01"), ts("2026-01-05"))
    cb.funding(BTC)
    assert len(sess.calls) == 3
    assert all(u.startswith("https://api.coinbase.com/api/v3/brokerage/market/") for u, _, _ in sess.calls)


def test_paper_has_single_network_module():
    pkg = Path(paper.__file__).parent
    files = sorted(pkg.rglob("*.py"))
    assert (pkg / "coinbase.py") in files
    net = [r"\brequests\b", r"urllib", r"http\.client", r"socket", r"http://", r"https://"]
    banned = ["/orders", "api_key", "api_secret", "Authorization"]
    for f in files:
        text = f.read_text()
        if f.name != "coinbase.py":
            for needle in net:
                assert not re.search(needle, text), f"{f.name} contains {needle!r}"
        for needle in banned:
            assert needle not in text, f"{f.name} contains {needle!r}"


def test_default_session_ignores_env():
    assert CoinbasePublic().session.trust_env is False


def test_malformed_payloads_raise_market_data_error():
    start, end = ts("2026-01-01"), ts("2026-01-02")
    for rows in ([{"start": "1"}], [{"start": "x", "open": "1", "high": "1", "low": "1",
                                      "close": "1", "volume": "1"}],
                 [{"start": "1", "open": "nan?", "high": "1", "low": "1", "close": "1", "volume": "1"}],
                 ["notadict"]):
        cb, _ = _client(lambda u, p, rows=rows: _Resp({"candles": rows}))
        with pytest.raises(MarketDataError):
            cb.candles(BTC, "ONE_DAY", start, end)
    for payload in ([], "x", None, 3):
        cb, _ = _client(lambda u, p, payload=payload: _Resp(payload))
        with pytest.raises(MarketDataError):
            cb.funding(BTC)
        with pytest.raises(MarketDataError):
            cb.candles(BTC, "ONE_DAY", start, end)
        with pytest.raises(MarketDataError):
            cb.verify_products({"BTCUSDT": BTC})


def test_unknown_granularity_raises_value_error():
    cb, sess = _client(lambda u, p: _Resp({"candles": []}))
    with pytest.raises(ValueError):
        cb.candles(BTC, "ONE_HOUR", ts("2026-01-01"), ts("2026-01-02"))
    assert sess.calls == []


@pytest.mark.parametrize("pid", ["btc", "BTC/../x", "BIP 20", "", "A?b=1"])
def test_bad_product_id_raises_value_error(pid):
    cb, sess = _client(lambda u, p: _Resp({}))
    with pytest.raises(ValueError):
        cb.funding(pid)
    with pytest.raises(ValueError):
        cb.candles(pid, "ONE_DAY", ts("2026-01-01"), ts("2026-01-02"))
    assert sess.calls == []


def test_naive_timestamps_rejected():
    cb, sess = _client(lambda u, p: _Resp({"candles": []}))
    with pytest.raises(ValueError):
        cb.candles(BTC, "ONE_DAY", pd.Timestamp("2026-01-01"), ts("2026-01-02"))
    with pytest.raises(ValueError):
        cb.candles(BTC, "ONE_DAY", ts("2026-01-01"), pd.Timestamp("2026-01-02"))
    assert sess.calls == []


@pytest.mark.parametrize("rate", ["inf", "-inf", "nan"])
def test_funding_non_finite_rate_returns_none(rate):
    cb, _ = _client(lambda u, p: _detail({"funding_rate": rate, "funding_time": "2026-11-26T16:00:00Z"}))
    assert cb.funding(BTC) is None


def test_guard_regex_catches_import_variants():
    for line in ("from requests import get", "import requests as r", "import requests"):
        assert re.search(r"\brequests\b", line)
