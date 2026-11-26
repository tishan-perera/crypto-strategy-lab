"""Append-only log of strategy variants tried (feeds the deflated-Sharpe trial count)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path


class VariantLog:
    def __init__(self, path: Path):
        self.path = Path(path)

    def record(self, strategy: str, params: dict, period: str, metrics: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "strategy": strategy,
            "params": params,
            "period": period,
            "metrics": metrics,
        }
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")

    def all_rows(self) -> list[dict]:
        """Every record in log order."""
        if not self.path.exists():
            return []
        out = []
        with self.path.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(json.loads(line))
        return out

    def _rows(self, strategy: str) -> list[dict]:
        return [r for r in self.all_rows() if r.get("strategy") == strategy]

    @staticmethod
    def row_sharpes(rows: list[dict]) -> list[float]:
        return [float(r["metrics"]["sharpe"]) for r in rows if "sharpe" in r.get("metrics", {})]

    def rows(self, strategy: str) -> list[dict]:
        """Every record for ``strategy`` in log order (index = variant id)."""
        return self._rows(strategy)

    def count(self, strategy: str) -> int:
        return len(self._rows(strategy))

    def sharpes(self, strategy: str) -> list[float]:
        return self.row_sharpes(self._rows(strategy))
