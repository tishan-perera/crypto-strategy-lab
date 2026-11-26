import io
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from cryptobt.config import DEV, HOLDOUT
from cryptobt.data import binance
from cryptobt.data.load import (
    align_funding,
    load_bars,
    load_funding,
    slice_period,
)

KLINE_COLS = "open_time,open,high,low,close,volume,close_time,quote_volume,count,taker_buy_volume,taker_buy_quote_volume,ignore"


def ms(s: str, unit: str = "ms") -> int:
    t = pd.Timestamp(s, tz="UTC")
    return int(t.timestamp() * (1000 if unit == "ms" else 1_000_000))


def zip_bytes(name: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, text)
    return buf.getvalue()


def kline_row(ts: str, o, h, l, c, v=1.0, unit="ms") -> str:
    return f"{ms(ts, unit)},{o},{h},{l},{c},{v},0,0,0,0,0,0"


def write_klines(cache: Path, sym: str, y: int, m: int, rows: list[str], header=False):
    d = cache / "klines" / sym
    d.mkdir(parents=True, exist_ok=True)
    name = f"{sym}-15m-{y}-{m:02d}"
    text = ("\n".join(([KLINE_COLS] if header else []) + rows)) + "\n"
    (d / f"{name}.zip").write_bytes(zip_bytes(name + ".csv", text))


class FakeResp:
    def __init__(self, status_code=200, content=b""):
        self.status_code = status_code
        self.content = content

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def fake_get(monkeypatch):
    calls = []
    responses = []

    def get(url, **kw):
        calls.append(url)
        return responses.pop(0)

    monkeypatch.setattr(binance.requests, "get", get)
    return calls, responses


def test_download_skips_cached(tmp_path, fake_get):
    calls, responses = fake_get
    good = zip_bytes("x.csv", "1,2\n")
    responses.append(FakeResp(200, good))
    p1 = binance.download_month("klines", "BTCUSDT", 2021, 1, tmp_path)
    p2 = binance.download_month("klines", "BTCUSDT", 2021, 1, tmp_path)
    assert p1 == p2 and p1.exists()
    assert len(calls) == 1
    assert calls[0].endswith("/klines/BTCUSDT/15m/BTCUSDT-15m-2021-01.zip")


def test_funding_url(tmp_path, fake_get):
    calls, responses = fake_get
    responses.append(FakeResp(200, zip_bytes("x.csv", "1,2\n")))
    binance.download_month("funding", "ETHUSDT", 2022, 3, tmp_path)
    assert calls[0].endswith("/fundingRate/ETHUSDT/ETHUSDT-fundingRate-2022-03.zip")


def test_corrupt_zip_redownloaded_once(tmp_path, fake_get):
    calls, responses = fake_get
    responses.append(FakeResp(200, b"not a zip"))
    responses.append(FakeResp(200, zip_bytes("x.csv", "1,2\n")))
    p = binance.download_month("klines", "BTCUSDT", 2021, 1, tmp_path)
    assert len(calls) == 2
    with zipfile.ZipFile(p) as z:
        assert z.testzip() is None


def test_corrupt_zip_twice_raises(tmp_path, fake_get):
    calls, responses = fake_get
    responses.extend([FakeResp(200, b"bad"), FakeResp(200, b"bad")])
    with pytest.raises(binance.CorruptDownload):
        binance.download_month("klines", "BTCUSDT", 2021, 1, tmp_path)
    assert len(calls) == 2
    assert not list(tmp_path.rglob("*.zip"))


def test_404_month_writes_empty_marker(tmp_path, fake_get):
    calls, responses = fake_get
    responses.append(FakeResp(404))
    p = binance.download_month("klines", "SOLUSDT", 2020, 1, tmp_path)
    assert p.exists() and p.stat().st_size == 0
    binance.download_month("klines", "SOLUSDT", 2020, 1, tmp_path)
    assert len(calls) == 1


def test_download_all_covers_months(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        binance, "download_month",
        lambda kind, sym, y, m, cd: seen.append((kind, sym, y, m)),
    )
    binance.download_all(
        ["BTCUSDT"], pd.Timestamp("2021-11-15", tz="UTC"),
        pd.Timestamp("2022-01-02", tz="UTC"), tmp_path,
    )
    assert seen == [
        ("klines", "BTCUSDT", 2021, 11), ("funding", "BTCUSDT", 2021, 11),
        ("klines", "BTCUSDT", 2021, 12), ("funding", "BTCUSDT", 2021, 12),
        ("klines", "BTCUSDT", 2022, 1), ("funding", "BTCUSDT", 2022, 1),
    ]


def test_gaps_reindexed_and_flagged(tmp_path):
    write_klines(tmp_path, "BTCUSDT", 2021, 1, [
        kline_row("2021-01-01 10:00", 1, 2, 0.5, 1.5, 10),
        kline_row("2021-01-01 10:15", 1.5, 3, 1, 2.5, 20),
        kline_row("2021-01-01 10:45", 2.5, 4, 2, 3.5, 30),
    ])
    df = load_bars(["BTCUSDT"], "15min", tmp_path)["BTCUSDT"]
    assert str(df.index.tz) == "UTC"
    t = pd.Timestamp("2021-01-01 10:30", tz="UTC")
    assert df.loc[t, "close"] == 2.5
    assert bool(df.loc[t, "stale"]) is True
    assert df.loc[t, "volume"] == 0
    assert list(df["stale"]) == [False, False, True, False]
    assert list(df.columns) == ["open", "high", "low", "close", "volume", "stale"]
    assert df["stale"].dtype == bool


def test_late_listing_is_nan_not_error(tmp_path):
    write_klines(tmp_path, "BTCUSDT", 2021, 2, [
        kline_row("2021-02-28 23:45", 1, 1, 1, 1),
    ])
    write_klines(tmp_path, "BTCUSDT", 2021, 3, [
        kline_row("2021-03-01 00:00", 1, 1, 1, 1),
        kline_row("2021-03-01 00:15", 1, 1, 1, 1),
    ])
    write_klines(tmp_path, "SOLUSDT", 2021, 3, [
        kline_row("2021-03-01 00:15", 5, 5, 5, 5),
    ])
    out = load_bars(["BTCUSDT", "SOLUSDT"], "15min", tmp_path)
    btc, sol = out["BTCUSDT"], out["SOLUSDT"]
    assert btc.index.equals(sol.index)
    pre = sol[sol.index < pd.Timestamp("2021-03-01 00:15", tz="UTC")]
    assert len(pre) == 2 and pre["close"].isna().all()
    assert not pre["stale"].any()
    assert sol["close"].iloc[-1] == 5


def test_no_forward_fill_after_last_bar(tmp_path):
    write_klines(tmp_path, "BTCUSDT", 2021, 3, [
        kline_row("2021-03-01 00:00", 1, 1, 1, 1),
        kline_row("2021-03-01 00:15", 1, 1, 1, 1),
        kline_row("2021-03-01 00:30", 1, 1, 1, 1),
    ])
    write_klines(tmp_path, "ETHUSDT", 2021, 3, [
        kline_row("2021-03-01 00:00", 2, 2, 2, 2),
    ])
    eth = load_bars(["BTCUSDT", "ETHUSDT"], "15min", tmp_path)["ETHUSDT"]
    assert eth["close"].isna().tolist() == [False, True, True]


def test_header_and_microsecond_timestamps(tmp_path):
    write_klines(tmp_path, "BTCUSDT", 2021, 1, [
        kline_row("2021-01-01 00:00", 1, 2, 0.5, 1.5, unit="us"),
        kline_row("2021-01-01 00:15", 1.5, 2, 1, 1.75, unit="us"),
    ], header=True)
    df = load_bars(["BTCUSDT"], "15min", tmp_path)["BTCUSDT"]
    assert df.index[0] == pd.Timestamp("2021-01-01 00:00", tz="UTC")
    assert len(df) == 2 and df["close"].iloc[1] == 1.75


def test_empty_marker_is_ignored(tmp_path):
    write_klines(tmp_path, "BTCUSDT", 2021, 1, [kline_row("2021-01-01 00:00", 1, 1, 1, 1)])
    (tmp_path / "klines" / "BTCUSDT" / "BTCUSDT-15m-2020-12.zip").write_bytes(b"")
    assert len(load_bars(["BTCUSDT"], "15min", tmp_path)["BTCUSDT"]) == 1


def test_resample_1h_ohlc(tmp_path):
    rows = [
        kline_row("2021-01-01 00:00", 10, 12, 9, 11, 1),
        kline_row("2021-01-01 00:15", 11, 15, 10, 14, 2),
        kline_row("2021-01-01 00:30", 14, 14, 8, 9, 3),
        kline_row("2021-01-01 00:45", 9, 10, 9, 10, 4),
        kline_row("2021-01-01 01:00", 10, 11, 10, 11, 5),
        # 01:15 .. 01:45 missing: stale
        kline_row("2021-01-01 02:00", 11, 11, 11, 11, 6),
    ]
    write_klines(tmp_path, "BTCUSDT", 2021, 1, rows)
    df = load_bars(["BTCUSDT"], "1h", tmp_path)["BTCUSDT"]
    h0 = df.iloc[0]
    assert (h0["open"], h0["high"], h0["low"], h0["close"], h0["volume"]) == (10, 15, 8, 10, 10)
    assert not h0["stale"]
    assert not df.iloc[1]["stale"]  # one real bar, rest stale: not "all"
    assert df.index.freqstr in ("h", "H", "1h")
    d = load_bars(["BTCUSDT"], "1D", tmp_path)["BTCUSDT"]
    assert len(d) == 1 and d.iloc[0]["open"] == 10 and d.iloc[0]["volume"] == 21


def test_resample_all_stale_hour(tmp_path):
    write_klines(tmp_path, "BTCUSDT", 2021, 1, [
        kline_row("2021-01-01 00:00", 10, 10, 10, 10),
        kline_row("2021-01-01 02:00", 10, 10, 10, 10),
    ])
    df = load_bars(["BTCUSDT"], "1h", tmp_path)["BTCUSDT"]
    assert bool(df.iloc[1]["stale"]) is True


def test_funding_loading_header_optional(tmp_path):
    d = tmp_path / "funding" / "BTCUSDT"
    d.mkdir(parents=True)
    n1 = "BTCUSDT-fundingRate-2021-01"
    n2 = "BTCUSDT-fundingRate-2021-02"
    (d / f"{n1}.zip").write_bytes(zip_bytes(
        n1 + ".csv",
        "calc_time,funding_interval_hours,last_funding_rate\n"
        f"{ms('2021-01-01 08:00')+4},8,0.0001\n",
    ))
    (d / f"{n2}.zip").write_bytes(zip_bytes(
        n2 + ".csv", f"{ms('2021-02-01 00:00')+3},8,-0.0002\n"))
    s = load_funding(["BTCUSDT"], tmp_path)["BTCUSDT"]
    assert s.tolist() == [0.0001, -0.0002]
    assert str(s.index.tz) == "UTC"


def test_funding_assigned_to_containing_bar():
    idx = pd.date_range("2021-01-01 07:00", periods=8, freq="1h", tz="UTC")
    t = pd.Timestamp("2021-01-01 08:00:00.004", tz="UTC")
    rates = pd.Series([0.0001, 0.0002], index=[t, t + pd.Timedelta(minutes=1)])
    out = align_funding(rates, idx)
    assert out.index.equals(idx)
    assert out[pd.Timestamp("2021-01-01 08:00", tz="UTC")] == pytest.approx(0.0003)
    assert out.sum() == pytest.approx(0.0003)
    assert (out.drop(pd.Timestamp("2021-01-01 08:00", tz="UTC")) == 0.0).all()


def test_funding_outside_index_dropped():
    idx = pd.date_range("2021-01-01", periods=4, freq="15min", tz="UTC")
    rates = pd.Series([1.0, 2.0], index=[
        pd.Timestamp("2020-12-31 23:59", tz="UTC"),
        pd.Timestamp("2021-01-01 01:00", tz="UTC")])
    assert align_funding(rates, idx).sum() == 0.0


def test_slice_period_inclusive_end():
    idx = pd.date_range("2023-12-30", "2024-01-02", freq="15min", tz="UTC")
    df = pd.DataFrame({"close": range(len(idx))}, index=idx)
    out = slice_period(df, DEV)
    assert out.index[-1] == pd.Timestamp("2023-12-31 23:45", tz="UTC")
    assert out.index[0] == idx[0]
    assert DEV.end_exclusive == pd.Timestamp("2024-01-01", tz="UTC")
    s = slice_period(df["close"], DEV)
    assert len(s) == len(out)


def test_slice_period_open_ended_holdout():
    idx = pd.date_range("2024-12-31", "2025-01-03", freq="1D", tz="UTC")
    s = pd.Series(range(len(idx)), index=idx)
    assert HOLDOUT.end_exclusive is None
    assert len(slice_period(s, HOLDOUT)) == 3


# ---- parked review items (task 14) ----

def test_corrupt_cached_zip_redownloaded(tmp_path, fake_get):
    calls, responses = fake_get
    p = binance.cache_path("klines", "BTCUSDT", 2021, 1, tmp_path)
    p.parent.mkdir(parents=True)
    p.write_bytes(b"truncated garbage")
    good = zip_bytes("x.csv", "1,2\n")
    responses.append(FakeResp(200, good))
    out = binance.download_month("klines", "BTCUSDT", 2021, 1, tmp_path)
    assert len(calls) == 1
    assert out.read_bytes() == good


def test_valid_cached_zip_not_redownloaded(tmp_path, fake_get):
    calls, _ = fake_get
    p = binance.cache_path("klines", "BTCUSDT", 2021, 1, tmp_path)
    p.parent.mkdir(parents=True)
    p.write_bytes(zip_bytes("x.csv", "1,2\n"))
    binance.download_month("klines", "BTCUSDT", 2021, 1, tmp_path)
    assert calls == []


def test_zip_written_atomically(tmp_path, fake_get, monkeypatch):
    calls, responses = fake_get
    responses.append(FakeResp(200, zip_bytes("x.csv", "1,2\n")))
    replaced = []
    real_replace = binance.os.replace

    def spy(src, dst):
        replaced.append((Path(src), Path(dst)))
        real_replace(src, dst)

    monkeypatch.setattr(binance.os, "replace", spy)
    p = binance.download_month("klines", "BTCUSDT", 2021, 1, tmp_path)
    assert len(replaced) == 1 and replaced[0][1] == p
    assert replaced[0][0] != p and not replaced[0][0].exists()
    assert [f.name for f in p.parent.iterdir()] == [p.name]  # no temp leftovers


def test_download_all_skips_current_and_future_months(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(binance, "download_month",
                        lambda kind, sym, y, m, cd: seen.append((y, m)))
    now = pd.Timestamp.now(tz="UTC")
    cur = pd.Period(now.tz_localize(None), freq="M")
    prev = cur - 1
    binance.download_all(["BTCUSDT"], (prev - 1).to_timestamp().tz_localize("UTC"),
                         (cur + 2).to_timestamp().tz_localize("UTC"), tmp_path)
    months = sorted(set(seen))
    assert months == [((prev - 1).year, (prev - 1).month), (prev.year, prev.month)]


def test_load_bars_missing_symbol_raises_value_error(tmp_path):
    write_klines(tmp_path, "BTCUSDT", 2021, 1, [kline_row("2021-01-01 00:00", 1, 1, 1, 1)])
    with pytest.raises(ValueError, match="no cached data for ETHUSDT"):
        load_bars(["BTCUSDT", "ETHUSDT"], "15min", tmp_path)


def test_load_bars_only_markers_raises_value_error(tmp_path):
    d = tmp_path / "klines" / "SOLUSDT"
    d.mkdir(parents=True)
    (d / "SOLUSDT-15m-2020-01.zip").write_bytes(b"")
    with pytest.raises(ValueError, match="no cached data for SOLUSDT"):
        load_bars(["SOLUSDT"], "15min", tmp_path)
