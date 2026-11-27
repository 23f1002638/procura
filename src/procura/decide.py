"""The award rule, as one pure function. The real job, the what-if simulator and the
decision history all call this, so they can never disagree about how a decision is made."""
from __future__ import annotations


def decide(ranking: list[dict], matrix: dict, sched: dict) -> dict:
    """ranking from bid_compare, matrix from spec_compliance, sched from schedule_check (bids mode)."""
    vendors, eligible = {}, []
    for r in ranking:
        v = r["vendor"]
        spec = matrix.get(v, {})
        failing = [x for x in spec.get("rows", []) if x["mandatory"] and x["state"] != "verified"]
        checks = {
            "spec": spec.get("passes_mandatory", False),
            "on_time": sched.get(v, {}).get("on_time", False),
            "budget": r["within_budget"],
            "math": r.get("arithmetic_ok", True),
        }
        why = [label for key, label in (("spec", "fails a mandatory spec item"), ("on_time", "arrives late"),
                                        ("budget", "is over budget"), ("math", "has a quote total that doesn't add up"))
               if not checks[key]]
        vendors[v] = {"rank": r["rank"], "true_total_usd": r["true_total_usd"], "file": r["file"], "checks": checks,
                      "why_not": why, "failing_items": [{"req": x["req"], "clause": x.get("clause"), "text": x["text"],
                                                         "required": x["required"], "offered": x["offered"]} for x in failing]}
        if not why:
            eligible.append(r)
    pick = eligible[0] if eligible else None
    return {"pick": pick, "eligible": [e["vendor"] for e in eligible], "vendors": vendors,
            "cheapest": ranking[0]["vendor"] if ranking else None}
