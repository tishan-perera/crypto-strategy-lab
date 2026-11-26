"""S3: neural-net return-quantile classifier. Per symbol, walk-forward MLP on trailing 15-minute log
returns, realized vol and hour-of-day predicts which return bucket (training-window quantiles) the next
held bar's open-to-open return falls in; signal = +1 if the top bucket is most likely, -1 if the bottom."""
from __future__ import annotations

import numpy as np
import pandas as pd
import torch
from torch import nn

from cryptobt.engine.walkforward import walk_forward
from cryptobt.strategies.base import register

LABEL_HORIZON_BARS = 2  # row t's signal is held during bar t+1: open[t+1] -> open[t+2]
N_LAGS = 16
VOL_WINDOW = 16
BATCH_SIZE = 1024
LR = 1e-3


def make_features_labels(bars: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """Features at row t use data up to close[t] (and the bar's open time): 1-bar log close returns at
    lags 1..16 (ret_i = return of bar t-i+1), the std of the trailing 16 such returns, and hour-of-day
    sin/cos. Label at row t is the raw target return open[t+2] / open[t+1] - 1; the last two rows are NaN."""
    logc = np.log(bars["close"])
    r1 = logc.diff()
    feats = {f"ret_{i}": r1.shift(i - 1) for i in range(1, N_LAGS + 1)}
    feats[f"vol_{VOL_WINDOW}"] = r1.rolling(VOL_WINDOW, min_periods=VOL_WINDOW).std()
    hour = bars.index.hour + bars.index.minute / 60.0
    feats["hour_sin"] = pd.Series(np.sin(2 * np.pi * hour / 24.0), index=bars.index)
    feats["hour_cos"] = pd.Series(np.cos(2 * np.pi * hour / 24.0), index=bars.index)
    o = bars["open"]
    y = o.shift(-2) / o.shift(-1) - 1.0
    return pd.DataFrame(feats, index=bars.index), y.rename("label")


def signal_from_proba(proba: np.ndarray) -> np.ndarray:
    """+1 if the most likely bucket is the top one, -1 if the bottom one, else 0."""
    top = np.argmax(proba, axis=1)
    return np.where(top == proba.shape[1] - 1, 1.0, np.where(top == 0, -1.0, 0.0))


def _fit_mlp(Xs: np.ndarray, yb: np.ndarray, n_buckets: int, hidden: int, epochs: int) -> nn.Module:
    """2-hidden-layer ReLU MLP, cross-entropy, Adam. Uses the global torch RNG (seeded by the caller)."""
    d = Xs.shape[1]
    model = nn.Sequential(nn.Linear(d, hidden), nn.ReLU(), nn.Linear(hidden, hidden), nn.ReLU(),
                          nn.Linear(hidden, n_buckets))
    opt = torch.optim.Adam(model.parameters(), lr=LR)
    loss_fn = nn.CrossEntropyLoss()
    xt = torch.from_numpy(Xs.astype(np.float32))
    yt = torch.from_numpy(yb.astype(np.int64))
    n = len(xt)
    model.train()
    for _ in range(epochs):
        perm = torch.randperm(n)
        for i in range(0, n, BATCH_SIZE):
            idx = perm[i:i + BATCH_SIZE]
            opt.zero_grad()
            loss_fn(model(xt[idx]), yt[idx]).backward()
            opt.step()
    model.eval()
    return model


class NNQuantile:
    freq = "15min"
    sized = True

    def __init__(self, n_buckets: int = 5, hidden: int = 32, epochs: int = 20, fast: bool = False,
                 seed: int = 0, min_train_bars: int = 8640, max_train_bars: int = 35_040,
                 symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT"), name: str = "s3_nn_quantile") -> None:
        if n_buckets < 2:
            raise ValueError("n_buckets must be >= 2")
        if fast:
            epochs, hidden = 2, 8
        self.name = name
        self.symbols = tuple(symbols)
        self.last_edges = np.empty(0)
        self.params = {"n_buckets": n_buckets, "hidden": hidden, "epochs": epochs, "seed": seed,
                       "min_train_bars": min_train_bars, "max_train_bars": max_train_bars}

    def _fit_predict(self, X_train: pd.DataFrame, y_train: pd.Series, X_test: pd.DataFrame) -> np.ndarray:
        p = self.params
        torch.manual_seed(p["seed"])
        np.random.seed(p["seed"])
        torch.set_num_threads(1)
        xt = X_train.to_numpy(dtype=float)[-p["max_train_bars"]:]
        yr = y_train.to_numpy(dtype=float)[-p["max_train_bars"]:]
        nb = p["n_buckets"]
        edges = np.quantile(yr, np.linspace(0, 1, nb + 1)[1:-1])  # training-window edges only
        self.last_edges = edges
        yb = np.digitize(yr, edges)
        mu = xt.mean(axis=0)
        sd = xt.std(axis=0)
        sd = np.where(sd == 0, 1.0, sd)
        model = _fit_mlp((xt - mu) / sd, yb, nb, p["hidden"], p["epochs"])
        xs = torch.from_numpy(((X_test.to_numpy(dtype=float) - mu) / sd).astype(np.float32))
        with torch.no_grad():
            proba = torch.softmax(model(xs), dim=1).numpy()
        return signal_from_proba(proba)

    def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame:
        cols = {}
        for s in self.symbols:
            X, y = make_features_labels(bars[s])
            cols[s] = walk_forward(self._fit_predict, X, y, LABEL_HORIZON_BARS, self.params["min_train_bars"])
        return pd.DataFrame(cols, index=bars[self.symbols[0]].index)[list(self.symbols)]


register("s3_nn_quantile", NNQuantile, test_kwargs={"fast": True, "min_train_bars": 960})
