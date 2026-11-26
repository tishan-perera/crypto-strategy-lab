import json

import numpy as np
import pandas as pd

from cryptobt.engine.variants import VariantLog
from cryptobt.engine.walkforward import walk_forward


def _data(n=200, start="2021-01-01", seed=0):
    idx = pd.date_range(start, periods=n, freq="D", tz="UTC")
    rng = np.random.default_rng(seed)
    X = pd.DataFrame({"a": rng.normal(size=n), "b": rng.normal(size=n)}, index=idx)
    y = pd.Series(rng.normal(size=n), index=idx)
    return X, y


def test_training_rows_strictly_before_retrain_date():
    X, y = _data()
    horizon = 3
    calls = []

    def spy(Xtr, ytr, Xte):
        calls.append((Xtr.index.max(), Xtr.index.min(), Xte.index.min(), len(Xtr)))
        assert len(Xtr) == len(ytr)
        return np.zeros(len(Xte))

    walk_forward(spy, X, y, label_horizon_bars=horizon, min_train_bars=30)
    assert calls
    for tr_max, _, te_min, _ in calls:
        assert tr_max < te_min - pd.Timedelta(days=horizon)


def test_monthly_retrain_count():
    X, y = _data(n=200)  # 2021-01-01 .. 2021-07-19
    calls = []

    def spy(Xtr, ytr, Xte):
        calls.append(Xte.index.min())
        return np.ones(len(Xte))

    pred = walk_forward(spy, X, y, label_horizon_bars=1, min_train_bars=30)
    # month starts Jan..Jul; Jan has no history, Feb has 31-1=30 rows -> first
    assert [d.strftime("%Y-%m-%d") for d in calls] == [
        "2021-02-01", "2021-03-01", "2021-04-01", "2021-05-01", "2021-06-01", "2021-07-01",
    ]
    assert pred.index.equals(X.index)
    assert pred[: "2021-01-31"].isna().all()
    assert pred["2021-02-01":].notna().all()


def test_prediction_unchanged_when_future_altered():
    X, y = _data()

    def fp(Xtr, ytr, Xte):
        beta = np.linalg.lstsq(Xtr.values, ytr.values, rcond=None)[0]
        return Xte.values @ beta

    base = walk_forward(fp, X, y, label_horizon_bars=2, min_train_bars=30)
    t = pd.Timestamp("2021-04-10", tz="UTC")
    y2 = y.copy()
    y2[y2.index >= pd.Timestamp("2021-05-01", tz="UTC")] += 100.0
    alt = walk_forward(fp, X, y2, label_horizon_bars=2, min_train_bars=30)
    assert base[t] == alt[t]
    assert base[: "2021-04-30"].equals(alt[: "2021-04-30"])
    assert base["2021-06-01":].iloc[0] != alt["2021-06-01":].iloc[0]


def test_nan_handling():
    X, y = _data()
    X.iloc[100, 0] = np.nan  # test row in April
    y.iloc[40] = np.nan  # training row
    seen = {}

    def fp(Xtr, ytr, Xte):
        assert not Xtr.isna().any().any() and not ytr.isna().any()
        assert not Xte.isna().any().any()
        seen[Xte.index.min()] = len(Xtr)
        return np.zeros(len(Xte))

    pred = walk_forward(fp, X, y, label_horizon_bars=1, min_train_bars=30)
    assert np.isnan(pred.iloc[100])
    assert pred.iloc[99] == 0.0 and pred.iloc[101] == 0.0


def test_variant_log_count_and_sharpes(tmp_path):
    log = VariantLog(tmp_path / "sub" / "variants.jsonl")
    assert log.count("knn") == 0 and log.sharpes("knn") == []
    log.record("knn", {"k": 5}, "2021-2023", {"sharpe": 1.2})
    log.record("knn", {"k": 9}, "2021-2023", {"sharpe": 0.4})
    log.record("knn", {"k": 3}, "2021-2023", {"total": 0.1})
    log.record("mlp", {"h": 8}, "2021-2023", {"sharpe": 2.0})
    assert log.count("knn") == 3
    assert log.count("mlp") == 1
    assert log.sharpes("knn") == [1.2, 0.4]
    rows = [json.loads(l) for l in (tmp_path / "sub" / "variants.jsonl").read_text().splitlines()]
    assert len(rows) == 4
    assert set(rows[0]) == {"ts", "strategy", "params", "period", "metrics"}
    assert pd.Timestamp(rows[0]["ts"]).tzinfo is not None


def test_variant_log_rows_in_order(tmp_path):
    from cryptobt.engine.variants import VariantLog
    log = VariantLog(tmp_path / "v.jsonl")
    log.record("a", {"k": 1}, "development", {"sharpe": 1.0})
    log.record("b", {"k": 9}, "development", {"sharpe": 0.0})
    log.record("a", {"k": 2}, "development", {"sharpe": 2.0})
    assert [r["params"]["k"] for r in log.rows("a")] == [1, 2]
