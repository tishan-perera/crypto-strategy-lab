"""Exchange interface and an in-memory simulated Coinbase futures exchange.

No network, no I/O: the simulated exchange only does accounting.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol, Sequence, runtime_checkable

import pandas as pd

from cryptobt.bot.contracts import ContractSpec, fee_usd, round_to_tick, spec_for
from cryptobt.config import SLIPPAGE_BPS, VENUE_LEVERAGE_CAP


@dataclass(frozen=True)
class Fill:
    ts: pd.Timestamp
    symbol: str
    contracts: int  # signed: positive buy, negative sell
    price: float
    fee: float


class OrderRejected(Exception):
    """The venue refused the order (e.g. it would breach the leverage cap)."""


@runtime_checkable
class Exchange(Protocol):
    def positions(self) -> dict[str, int]: ...
    def equity(self) -> float: ...
    def mark(self, prices: dict[str, float]) -> None: ...
    def apply_funding(self, rates: dict[str, float]) -> float: ...
    def place_market_order(self, ts: pd.Timestamp, symbol: str, contracts: int,
                           ref_price: float) -> Fill: ...


class SimulatedExchange:
    def __init__(self, cash: float, symbols: Sequence[str],
                 slippage_bps: float = SLIPPAGE_BPS, charge_fees: bool = True):
        self.cash = float(cash)
        self.slippage_bps = slippage_bps
        self.charge_fees = charge_fees
        self._specs: dict[str, ContractSpec] = {s: spec_for(s) for s in symbols}
        self._pos: dict[str, int] = {s: 0 for s in symbols}
        self._entry: dict[str, float] = {s: 0.0 for s in symbols}
        self._mark: dict[str, float] = {}
        self.fills: list[Fill] = []
        self.fees_paid = 0.0
        self.funding_paid = 0.0

    def positions(self) -> dict[str, int]:
        return dict(self._pos)

    def equity(self) -> float:
        total = self.cash
        for s, n in self._pos.items():
            if n:
                total += n * self._specs[s].size * (self._mark[s] - self._entry[s])
        return total

    def mark(self, prices: dict[str, float]) -> None:
        for s, p in prices.items():
            if s in self._specs and math.isfinite(p):
                self._mark[s] = float(p)

    def apply_funding(self, rates: dict[str, float]) -> float:
        paid = 0.0
        for s, n in self._pos.items():
            r = rates.get(s)
            if not n or r is None or not math.isfinite(r) or s not in self._mark:
                continue
            paid += n * self._specs[s].size * self._mark[s] * r
        self.cash -= paid
        self.funding_paid += paid
        return paid

    def place_market_order(self, ts: pd.Timestamp, symbol: str, contracts: int,
                           ref_price: float) -> Fill:
        spec = self._specs.get(symbol)
        if spec is None:
            spec = spec_for(symbol)  # raises KeyError for an unknown symbol
            raise KeyError(symbol)  # known to config but not enabled on this exchange
        contracts = int(contracts)
        if contracts == 0:
            raise ValueError("contracts must be non-zero")

        # Venue leverage check against pre-trade equity. An order that does not add gross
        # (closing or reducing this coin) is never refused, so a flatten works in a crash.
        others = 0.0
        for s, n in self._pos.items():
            if s != symbol and n:
                others += abs(n) * self._specs[s].size * self._mark[s]
        held = self._pos[symbol]
        gross = others + abs(held + contracts) * spec.size * ref_price
        reduces = abs(held + contracts) <= abs(held)
        if not reduces and gross > VENUE_LEVERAGE_CAP * self.equity() + 1e-9:
            raise OrderRejected(
                f"{symbol} {contracts:+d}: gross {gross:.2f} exceeds "
                f"{VENUE_LEVERAGE_CAP}x equity {self.equity():.2f}")

        sign = 1 if contracts > 0 else -1
        px = round_to_tick(ref_price * (1 + sign * self.slippage_bps / 1e4), spec.tick)
        fee = fee_usd(spec, contracts, px) if self.charge_fees else 0.0

        pos, entry = self._pos[symbol], self._entry[symbol]
        if pos == 0 or (pos > 0) == (contracts > 0):
            total = abs(pos) + abs(contracts)
            entry = (abs(pos) * entry + abs(contracts) * px) / total
            pos += contracts
        else:
            closed = min(abs(pos), abs(contracts))
            self.cash += closed * spec.size * (1 if pos > 0 else -1) * (px - entry)
            pos += contracts
            if pos == 0:
                entry = 0.0
            elif (pos > 0) == (contracts > 0):  # flipped: remainder opens at fill price
                entry = px
        self._pos[symbol], self._entry[symbol] = pos, entry
        self._mark.setdefault(symbol, px)
        self.cash -= fee
        self.fees_paid += fee
        fill = Fill(ts, symbol, contracts, px, fee)
        self.fills.append(fill)
        return fill

    # --- save / restore (JSON-safe: timestamps as ISO strings) ---

    def to_state(self) -> dict:
        return {
            "symbols": list(self._pos),
            "cash": self.cash,
            "positions": dict(self._pos),
            "entries": dict(self._entry),
            "marks": dict(self._mark),
            "fills": [{"ts": f.ts.isoformat(), "symbol": f.symbol, "contracts": f.contracts,
                       "price": f.price, "fee": f.fee} for f in self.fills],
            "fees_paid": self.fees_paid,
            "funding_paid": self.funding_paid,
        }

    @classmethod
    def from_state(cls, state: dict, slippage_bps: float = SLIPPAGE_BPS,
                   charge_fees: bool = True,
                   symbols: Sequence[str] | None = None) -> "SimulatedExchange":
        saved = list(state["symbols"])
        if saved != list(state["positions"]) or (symbols is not None and list(symbols) != saved):
            raise ValueError(f"saved symbols {saved} differ from expected symbols "
                             f"{list(symbols) if symbols is not None else list(state['positions'])}")
        ex = cls(state["cash"], saved, slippage_bps=slippage_bps,
                 charge_fees=charge_fees)
        ex._pos = {s: int(n) for s, n in state["positions"].items()}
        ex._entry = {s: float(p) for s, p in state["entries"].items()}
        ex._mark = {s: float(p) for s, p in state["marks"].items()}
        ex.fills = [Fill(_utc(f["ts"]), f["symbol"], int(f["contracts"]), float(f["price"]),
                         float(f["fee"])) for f in state["fills"]]
        ex.fees_paid = float(state["fees_paid"])
        ex.funding_paid = float(state["funding_paid"])
        return ex


def _utc(iso: str) -> pd.Timestamp:
    """Parse an ISO timestamp saved by ``to_state``; tz-aware stamps come back in UTC."""
    ts = pd.Timestamp(iso)
    return ts.tz_convert("UTC") if ts.tzinfo is not None else ts
