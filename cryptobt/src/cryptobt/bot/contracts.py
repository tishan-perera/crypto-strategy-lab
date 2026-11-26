"""Coinbase nano-contract specs, dollar fees and whole-contract rounding."""
from __future__ import annotations

import math
from dataclasses import dataclass

from cryptobt.config import (COINBASE_CONTRACTS, COINBASE_TICKS, COMMISSION_BPS,
                             COMMISSION_MIN_USD, EXCHANGE_FEE_USD, GROSS_CAP)


@dataclass(frozen=True)
class ContractSpec:
    symbol: str
    size: float  # coins per contract
    tick: float  # price increment in USD


def spec_for(symbol: str) -> ContractSpec:
    """Spec for a symbol; raises KeyError for an unknown symbol."""
    return ContractSpec(symbol, COINBASE_CONTRACTS[symbol][0], COINBASE_TICKS[symbol])


def fee_usd(spec: ContractSpec, contracts: int, price: float) -> float:
    """Dollar fee for trading `contracts` (sign ignored) at `price`, one side."""
    n = abs(int(contracts))
    if n == 0:
        return 0.0
    per_contract = max(spec.size * price * COMMISSION_BPS / 1e4, COMMISSION_MIN_USD) \
        + EXCHANGE_FEE_USD
    return n * per_contract


def round_to_tick(price: float, tick: float) -> float:
    """Nearest multiple of `tick`."""
    return round(price / tick) * tick


def _round_away(x: float) -> int:
    """Round half away from zero (not banker's rounding)."""
    return int(math.copysign(math.floor(abs(x) + 0.5), x))


def target_contracts(weights: dict[str, float], equity: float, prices: dict[str, float],
                     gross_cap: float = GROSS_CAP) -> dict[str, int]:
    """Whole-contract targets for `weights` x `equity`, trimmed to the gross cap.

    Each target is rounded to the nearest contract (ties away from zero). While gross
    notional exceeds `gross_cap * equity`, one contract is removed (toward zero) from the
    coin with the largest absolute notional. NaN weights or prices give 0.
    """
    out: dict[str, int] = {}
    unit: dict[str, float] = {}  # notional of one contract
    for s, w in weights.items():
        size = spec_for(s).size
        px = prices.get(s, float("nan"))
        if not (math.isfinite(w) and math.isfinite(px) and px > 0 and math.isfinite(equity)):
            out[s] = 0
            continue
        unit[s] = size * px
        out[s] = _round_away(w * equity / unit[s])
    limit = gross_cap * equity
    while True:
        notionals = {s: abs(out[s]) * unit[s] for s in unit if out[s] != 0}
        if sum(notionals.values()) <= limit + 1e-9 or not notionals:
            break
        big = max(notionals, key=notionals.get)
        out[big] -= int(math.copysign(1, out[big]))
    return out
