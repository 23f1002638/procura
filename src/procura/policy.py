"""Approval rules: what Clerk of Works may do on its own, set by the project manager.

Modes: "ask" (default, a person approves), "auto" (allowed by the PM's rule, logged as such).
Turning a rule to "auto" needs a second person: the PM requests it, someone else (the admin,
by default the Deputy PM) approves. Turning a rule back to "ask" is instant, because it only adds safety.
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
    cur, reqs = get(store), requests(store)
    return [{"kind": k, **v, "mode": cur[k], "request": reqs.get(k)} for k, v in RULES.items()]


def requests(store) -> dict:
    return store.get_setting("rule_requests", {}) or {}


def request_auto(store, kind: str, by: str = "PM", day: int = 0) -> dict:
    """The PM asks for a rule to become automatic. Nothing changes until a second person approves."""
    if kind not in RULES:
        raise ValueError(f"unknown action kind {kind}")
    if "auto" not in RULES[kind]["modes"]:
        raise ValueError(f"{RULES[kind]['label']} can only be: {', '.join(RULES[kind]['modes'])}")
    reqs = requests(store)
    reqs[kind] = {"by": by, "day": day}
    store.set_setting("rule_requests", reqs)
    store.log("human", "rule_change_requested", {"kind": kind, "label": RULES[kind]["label"], "by": by, "mode": "auto"})
    return reqs[kind]


def decide_request(store, kind: str, approver: str, approve: bool) -> dict:
    reqs = requests(store)
    req = reqs.get(kind)
    if not req:
        raise ValueError("no pending request for this rule")
    if not approver or not approver.strip():
        raise ValueError("an approver name is required")
    if approver.strip().lower() == req["by"].strip().lower():
        raise ValueError("the person who asked can't approve their own request")
    reqs.pop(kind)
    store.set_setting("rule_requests", reqs)
    store.log("human", "rule_change_approved" if approve else "rule_change_declined",
              {"kind": kind, "label": RULES[kind]["label"], "by": approver, "requested_by": req["by"]})
    if approve:
        set_mode(store, kind, "auto")
    return get(store)


def set_ask(store, kind: str) -> dict:
    reqs = requests(store)
    if reqs.pop(kind, None):
        store.set_setting("rule_requests", reqs)
    return set_mode(store, kind, "ask")
