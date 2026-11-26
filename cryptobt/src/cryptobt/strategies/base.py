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

    Optional attributes, read with defaults by the pipeline:
    ``pays_funding`` (default True): False evaluates the strategy as a spot holding with
    no perpetual funding (the buy-and-hold BTC baseline).
    ``sizing`` (default "per_coin"): "per_coin" vol-targets each coin on its own;
    "unit" vol-targets the whole book as one portfolio, keeping the ratio between legs
    (pairs, so the hedge ratio survives sizing).
    """

    name: str
    symbols: tuple[str, ...]
    freq: str  # "15min" | "1h" | "1D"
    params: dict
    sized: bool  # False -> engine uses signals as weights directly (baselines)
    pays_funding: bool  # optional, default True
    sizing: str  # optional, "per_coin" (default) | "unit"

    def signals(self, bars: dict[str, pd.DataFrame], funding: dict[str, pd.Series]) -> pd.DataFrame: ...


# Strategy lines registered once per coin pair. Choosing the pair was part of the search,
# so their variants are pooled into one family for the deflated-Sharpe trial count.
PAIR_FAMILIES: tuple[str, ...] = ("s4_pairs",)


def family(name: str) -> str:
    """Registry name -> strategy family: the name up to its pair suffix for pair lines
    (``s4_pairs_sol_btc`` -> ``s4_pairs``); every other strategy is its own family."""
    for prefix in PAIR_FAMILIES:
        if name.startswith(prefix + "_"):
            return prefix
    return name


def pays_funding(strategy: object) -> bool:
    return bool(getattr(strategy, "pays_funding", True))


def sizing_mode(strategy: object) -> str:
    mode = getattr(strategy, "sizing", "per_coin")
    if mode not in ("per_coin", "unit"):
        raise ValueError(f"unknown sizing mode {mode!r} on {getattr(strategy, 'name', strategy)}")
    return mode


REGISTRY: dict[str, Callable[..., Strategy]] = {}
TEST_KWARGS: dict[str, dict] = {}  # factory kwargs used by the look-ahead test (e.g. fast=True)


def register(name: str, factory: Callable[..., Strategy], test_kwargs: dict | None = None) -> None:
    if name in REGISTRY:
        raise ValueError(f"strategy already registered: {name}")
    REGISTRY[name] = factory
    if test_kwargs:
        TEST_KWARGS[name] = dict(test_kwargs)
