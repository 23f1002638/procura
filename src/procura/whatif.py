"""What-if simulator: re-runs the deterministic checks and the award rule on changed inputs,
without touching the real job. Uses the same decide() as the live job."""
from __future__ import annotations
import re

import copy
from datetime import date

from .decide import decide
from .specialists import Ctx, bid_compare, schedule_check, spec_compliance


def _run(project, today: date, package: str) -> dict:
    ctx = Ctx(project, today, "whatif", "whatif", {})
    bc = bid_compare(ctx, {"package": package})
    sc = spec_compliance(ctx, {"package": package})
    sh = schedule_check(ctx, {"mode": "bids", "package": package})
    return decide(bc.data["ranking"], sc.data["matrix"], sh.data)


def simulate(engine, jid: str, changes: dict) -> dict:
    job = engine.store.job(jid)
    package = job["brief"].get("package", "switchgear")
    today = engine.project.today(job["sim_day"])
    engine._refresh_overlays()
    base = _run(engine.project, today, package)

    sim = copy.copy(engine.project)
    sim.meta = copy.deepcopy(engine.project.meta)
    pkg = sim.meta["packages"][package]
    said = []
    if changes.get("required_on_site"):
        said.append(f"required on site {pkg['required_on_site']} → {changes['required_on_site']}")
        pkg["required_on_site"] = changes["required_on_site"]
    if changes.get("budget_usd"):
        said.append(f"budget ${pkg['budget_usd']:,} → ${int(changes['budget_usd']):,}")
        pkg["budget_usd"] = int(changes["budget_usd"])
    excluded = set(changes.get("exclude_vendors") or [])
    if excluded:
        said.append("without " + ", ".join(sorted(excluded)))
        orig = sim.bids
        def _out(v, _ex=excluded):
            base = re.sub(r"\s*\(.*?\)", "", v).strip().lower()
            return any(base == re.sub(r"\s*\(.*?\)", "", x).strip().lower() for x in _ex)
        sim.bids = lambda p, _o=orig: [b for b in _o(p) if not _out(b["vendor"])]
    if excluded and not sim.bids(package):
        scen = {"vendors": {}, "pick": None}
    else:
        scen = _run(sim, today, package)

    rows = []
    for v, b in base["vendors"].items():
        s = scen["vendors"].get(v)
        if s is None:
            rows.append({"vendor": v, "before": "eligible" if not b["why_not"] else "; ".join(b["why_not"]), "after": "left out"})
            continue
        before = "eligible" if not b["why_not"] else "; ".join(b["why_not"])
        after = "eligible" if not s["why_not"] else "; ".join(s["why_not"])
        rows.append({"vendor": v, "before": before, "after": after, "changed": before != after,
                     "true_total_usd": s["true_total_usd"], "before_usd": b.get("true_total_usd"),
                     "budget_usd": pkg.get("budget_usd")})
    bp, sp = base["pick"], scen["pick"]
    if (bp or {}).get("vendor") == (sp or {}).get("vendor"):
        verdict = f"No change: still {sp['vendor']} at ${sp['true_total_usd']:,}." if sp else "No change: still no vendor passes."
    elif sp:
        verdict = (f"The award would move from {bp['vendor'] if bp else 'no vendor'} to {sp['vendor']} "
                   f"at ${sp['true_total_usd']:,}.")
    else:
        verdict = ("No vendors left to choose from." if excluded and not scen["vendors"]
                   else f"No vendor would pass. {bp['vendor']} would no longer qualify.")
    return {"changes": said, "verdict": verdict,
            "before": {"vendor": bp["vendor"], "amount_usd": bp["true_total_usd"]} if bp else None,
            "after": {"vendor": sp["vendor"], "amount_usd": sp["true_total_usd"]} if sp else None,
            "vendors": rows, "note": "Simulation only. The real job and its approvals are unchanged."}
