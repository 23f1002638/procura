"""Counts LLM calls, tokens and cost, so every run can report what it cost.

Prices are USD per million tokens; override with PROCURA_PRICE_IN / PROCURA_PRICE_OUT.
"""
from __future__ import annotations

import os
import threading

PRICE_IN = float(os.getenv("PROCURA_PRICE_IN", "2"))
PRICE_OUT = float(os.getenv("PROCURA_PRICE_OUT", "10"))
_lock = threading.Lock()
_totals = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}


def record(usage, purpose: str = "", free: bool = False) -> float:
    tin = getattr(usage, "input_tokens", 0) or 0
    tout = getattr(usage, "output_tokens", 0) or 0
    cost = 0.0 if free else tin / 1e6 * PRICE_IN + tout / 1e6 * PRICE_OUT
    with _lock:
        _totals["calls"] += 1
        _totals["input_tokens"] += tin
        _totals["output_tokens"] += tout
        _totals["cost_usd"] += cost
    return cost


def snapshot() -> dict:
    with _lock:
        return dict(_totals)


def diff(before: dict, after: dict) -> dict:
    return {k: after[k] - before[k] for k in before}
