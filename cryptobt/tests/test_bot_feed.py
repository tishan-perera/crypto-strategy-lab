import pandas as pd
import pytest

from cryptobt.bot.feed import FutureDataRequested, ReplayFeed
from cryptobt.data.load import _resample, align_funding
from synthetic import make_bars, make_funding

SYMS = ["BTCUSDT", "ETHUSDT"]


@pytest.fixture
def bars():
    return make_bars(SYMS, "15min", 96 * 5)


@pytest.fixture
def feed(bars):
    idx = bars[SYMS[0]].index
    return ReplayFeed(bars, make_funding(SYMS, idx))


def test_feed_refuses_future(feed):
    idx = feed.index
    feed.set_time(idx[100])
    with pytest.raises(FutureDataRequested):
        feed.history(idx[101])
    with pytest.raises(FutureDataRequested):
        feed.bar(idx[101])
    with pytest.raises(FutureDataRequested):
        feed.funding_due(idx[101])
    h = feed.history(idx[100])
    assert all(len(df) == 101 for df in h.values())


def test_accessors_raise_before_set_time(feed):
    idx = feed.index
    for call in (lambda: feed.history(idx[0]), feed.daily_history, feed.daily_funding,
                 lambda: feed.bar(idx[0]), lambda: feed.funding_due(idx[0])):
        with pytest.raises(RuntimeError):
            call()


def test_daily_history_only_complete_days(feed):
    idx = feed.index
    feed.set_time(idx[96 * 2 + 10])
    assert all(len(d) == 2 for d in feed.daily_history().values())
    feed.set_time(idx[96 * 3 - 1])
    assert all(len(d) == 2 for d in feed.daily_history().values())
    feed.set_time(idx[96 * 3])
    daily = feed.daily_history()
    for s, d in daily.items():
        assert len(d) == 3
        assert d["close"].iloc[-1] == feed._bars[s]["close"].iloc[96 * 3 - 1]


def test_daily_history_matches_load_resample(bars, feed):
    feed.set_time(feed.index[-1])
    for s, d in feed.daily_history().items():
        expected = _resample(bars[s], "1D").iloc[:-1]
        pd.testing.assert_frame_equal(d, expected)


def test_funding_due_matches_align_funding(bars):
    idx = bars[SYMS[0]].index
    funding = make_funding(SYMS, idx)
    f = ReplayFeed(bars, funding)
    total = {s: 0.0 for s in SYMS}
    for t in idx:
        f.set_time(t)
        for s, v in f.funding_due(t).items():
            total[s] += v
    for s in SYMS:
        assert total[s] == pytest.approx(align_funding(funding[s], idx).sum())


def test_bar_returns_row(feed):
    t = feed.index[7]
    feed.set_time(feed.index[10])
    b = feed.bar(t)
    assert set(b) == set(SYMS)
    assert b["BTCUSDT"]["close"] == feed._bars["BTCUSDT"]["close"].iloc[7]


def test_daily_funding_strictly_before_now(feed):
    t = pd.Timestamp("2021-01-02 08:00", tz="UTC")
    feed.set_time(t)
    for s in SYMS:
        r = feed.daily_funding()[s]
        assert len(r) > 0 and r.index.max() < t
        assert r.index.max() == pd.Timestamp("2021-01-02 00:00", tz="UTC")
