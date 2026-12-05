"""Approval rules: what Clerk of Works may do on its own, set by the project manager.

Modes: "ask" (default, a person approves), "auto" (allowed by the PM's rule, logged as such).
Purchase orders are locked to "ask": an order commits money and cannot be undone, so a person
always approves it. This is enforced here, not just in the UI.
"""
from __future__ import annotations

RULES = {
    "send_email": {"label": "Chase emails and reminders", "modes": ["ask", "auto"],
                   "help": "Reminders to vendors about overdue submittals."},
    "send_rfi": {"label": "Questions to vendors (RFIs)", "modes": ["ask", "auto"],
                 "help": "Asking a vendor whether they can meet the spec before ordering."},
    "save_skill": {"label": "Saving new skills", "modes": ["ask", "auto"],
                   "help": "Adding a learned recipe to the skill registry."},
    "issue_purchase_order": {"label": "Purchase orders", "modes": ["ask"], "locked": True,
                             "help": "Commits money and cannot be undone. Always needs a person."},
}
DEFAULT = {k: "ask" for k in RULES}


def get(store) -> dict:
    saved = store.get_setting("policies", {}) or {}
    return {k: (saved.get(k) if saved.get(k) in RULES[k]["modes"] else "ask") for k in RULES}


def set_mode(store, kind: str, mode: str) -> dict:
    if kind not in RULES:
        raise ValueError(f"unknown action kind {kind}")
    if mode not in RULES[kind]["modes"]:
        raise ValueError(f"{RULES[kind]['label']} can only be: {', '.join(RULES[kind]['modes'])}")
    cur = get(store)
    cur[kind] = mode
    store.set_setting("policies", cur)
    store.log("human", "rule_changed", {"kind": kind, "mode": mode, "label": RULES[kind]["label"]})
    return cur


def describe(store) -> list[dict]:
    cur = get(store)
    return [{"kind": k, **v, "mode": cur[k]} for k, v in RULES.items()]
