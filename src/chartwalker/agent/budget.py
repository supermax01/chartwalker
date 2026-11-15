"""Spend tracking for hosted models, with a hard cap across all runs.

Every charged call is appended to runs/ledger.jsonl. Before each call a policy
asks `Budget.check()`; once the cumulative total reaches the cap (default $300,
override with CHARTWALKER_BUDGET_USD) the run stops with status "budget".
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from chartwalker.agent.loop import BudgetExceeded

# USD per million tokens (input, output). Vendor price pages, 2026-11-14.
# Cache writes bill at 1.25x input and cache reads at 0.1x input.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}


def cost(model: str, inp: int, out: int, cache_read: int = 0, cache_write: int = 0) -> float:
    if model not in PRICES:
        raise KeyError(f"no price for {model!r}; add it to chartwalker.agent.budget.PRICES")
    pin, pout = PRICES[model]
    return (inp * pin + out * pout + cache_read * pin * 0.1 + cache_write * pin * 1.25) / 1e6


class Budget:
    def __init__(self, ledger: Path | None = None, cap_usd: float | None = None):
        self.ledger = ledger or Path(os.environ.get("CHARTWALKER_LEDGER", "runs/ledger.jsonl"))
        self.cap = (
            cap_usd
            if cap_usd is not None
            else float(os.environ.get("CHARTWALKER_BUDGET_USD", "300"))
        )

    def spent(self) -> float:
        if not self.ledger.exists():
            return 0.0
        return sum(
            json.loads(line)["usd"] for line in self.ledger.read_text().splitlines() if line.strip()
        )

    def check(self) -> None:
        total = self.spent()
        if total >= self.cap:
            raise BudgetExceeded(f"spent ${total:.2f} of the ${self.cap:.2f} cap")

    def charge(self, model: str, usd: float, **meta) -> None:
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger.open("a") as f:
            f.write(json.dumps({"t": time.time(), "model": model, "usd": usd, **meta}) + "\n")
