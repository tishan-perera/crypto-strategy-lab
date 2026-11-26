"""S2: k-nearest-neighbors direction. Per symbol, walk-forward kNN on trailing log returns and
realized vol predicts the sign of the next held bar's open-to-open return; signal = P(up) - P(down)."""
from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.neighbors import KNeighborsClassifier

from cryptobt.engine.walkforward import walk_forward
from cryptobt.strategies.base import register

LABEL_HORIZON_BARS = 2  # row t's signal is held during bar t+1: open[t+1] -> open[t+2]
VOL_WINDOW = 24


def make_features_labels(bars: pd.DataFrame, lags: tuple[int, ...]) -> tuple[pd.DataFrame, pd.Series]:
    """Features at row t use data up to close[t]: log(close_t / close_{t-lag}) per lag, plus the std of
    1-bar log close returns over the trailing 24 bars. Label at row t is sign(open[t+2] / open[t+1] - 1)
    in {-1, 0, +1}; the last two rows are NaN."""
    logc = np.log(bars["close"])
    feats = {f"ret_{lag}": logc - logc.shift(lag) for lag in lags}
    feats[f"vol_{VOL_WINDOW}"] = logc.diff().rolling(VOL_WINDOW, min_periods=VOL_WINDOW).std()
    o = bars["open"]
    y = np.sign(o.shift(-2) / o.shift(-1) - 1.0)
    return pd.DataFrame(feats, index=bars.index), y.rename("label")


class KNNDirection:
    freq = "1h"
    sized = True

    def __init__(self, k: int = 50, lags: tuple[int, ...] = (1, 2, 4, 8, 24), min_train_bars: int = 4320,
                 symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT"), name: str = "s2_knn") -> None:
        if k < 1:
            raise ValueError("k must be >= 1")
        self.name = name
        self.symbols = tuple(symbols)
        self.params = {"k": k, "lags": tuple(lags), "min_train_bars": min_train_bars}

    def _fit_predict(self, X_train: pd.DataFrame, y_train: pd.Series, X_test: pd.DataFrame) -> np.ndarray:
        xt = X_train.to_numpy(dtype=float)
        mu = xt.mean(axis=0)
        sd = xt.std(axis=0)
        sd = np.where(sd == 0, 1.0, sd)
        clf = KNeighborsClassifier(n_neighbors=min(self.params["k"], len(xt)))
        clf.fit((xt - mu) / sd, y_train.to_numpy(dtype=float))
        proba = clf.predict_proba((X_test.to_numpy(dtype=float) - mu) / sd)
        cls = list(clf.classes_)
        p_up = proba[:, cls.index(1.0)] if 1.0 in cls else 0.0
        p_dn = proba[:, cls.index(-1.0)] if -1.0 in cls else 0.0
        return np.broadcast_to(p_up - p_dn, (len(X_test),)).astype(float)

    def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame:
        cols = {}
        for s in self.symbols:
            X, y = make_features_labels(bars[s], self.params["lags"])
            cols[s] = walk_forward(self._fit_predict, X, y, LABEL_HORIZON_BARS, self.params["min_train_bars"])
        return pd.DataFrame(cols, index=bars[self.symbols[0]].index)[list(self.symbols)]


register("s2_knn", KNNDirection, test_kwargs={"min_train_bars": 720})
