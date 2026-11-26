"""Strategy interface and registry."""
from __future__ import annotations

from typing import Callable, Protocol, runtime_checkable

import pandas as pd


@runtime_checkable
class Strategy(Protocol):
    """A strategy turns bars (and funding) into target-weight signals.

    ``signals`` returns a frame indexed by bar open time with one column per symbol
    (exactly ``symbols``), values in [-1, 1] or NaN (engine treats NaN as 0). Row t
    must be decided using data available at the close of bar t only.
    """

    name: str
    symbols: tuple[str, ...]
    freq: str  # "15min" | "1h" | "1D"
    params: dict
    sized: bool  # False -> engine uses signals as weights directly (baselines)

    def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame: ...


REGISTRY: dict[str, Callable[..., Strategy]] = {}
TEST_KWARGS: dict[str, dict] = {}  # factory kwargs used by the look-ahead test (e.g. fast=True)


def register(name: str, factory: Callable[..., Strategy], test_kwargs: dict | None = None) -> None:
    if name in REGISTRY:
        raise ValueError(f"strategy already registered: {name}")
    REGISTRY[name] = factory
    if test_kwargs:
        TEST_KWARGS[name] = dict(test_kwargs)
