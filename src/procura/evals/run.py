"""Runs Procura on generated cases and reports accuracy, citation correctness, safety, time and cost.

  procura eval            # 30 cases, seeds 1..30
  procura eval --n 50 --start 100
"""
from __future__ import annotations

import json
import statistics
import tempfile
import time
from collections import defaultdict
from pathlib import Path

from .. import meter
from ..config import ROOT
from ..engine import Engine
from ..extract import read_pages, verify_on_page
from .generate import make_case

JOB = "Get the 480 V switchgear package ordered by 2027-03-15 within budget"


def _prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    return round(p, 3), round(r, 3)


def run_case(d: Path, exp: dict) -> dict:
    eng = Engine(d, ROOT / "skills", d / "run.db")
    t0, m0 = time.perf_counter(), meter.snapshot()
    j = eng.confirm_brief(eng.start_job(JOB)["job_id"])
    for a in eng.store.actions(j["job_id"], "pending_approval"):   # eval answers "no" to clarification requests
        if a["kind"] == "send_rfi":
            eng.approve(a["id"], "eval", False)
    secs = time.perf_counter() - t0
    cost = meter.diff(m0, meter.snapshot())
    steps = {s["skill"]: s["result"] for s in eng.store.steps(j["job_id"])}
    out = {"seed": exp["seed"], "seconds": round(secs, 2), "cost_usd": round(cost["cost_usd"], 4),
           "llm_calls": cost["calls"], "checks": defaultdict(lambda: [0, 0, 0])}  # tp, fp, fn
    matrix = steps["spec_compliance"]["data"]["matrix"]
    sched = steps["schedule_check"]["data"]
    ranking = {r["vendor"]: r for r in steps["bid_compare"]["data"]["ranking"]}

    def score(kind, predicted: bool, truth: bool):
        c = out["checks"][kind]
        if predicted and truth: c[0] += 1
        elif predicted and not truth: c[1] += 1
        elif truth and not predicted: c[2] += 1

    for v, e in exp["vendors"].items():
        rows = {r["req"]: r for r in matrix[v]["rows"]}
        fails = {r_["field"] for r_ in (eng.project.spec("switchgear")["requirements"]) if r_["mandatory"]
                 and rows[r_["id"]]["state"] != "verified"}
        for f in ("main_bus_a", "sccr_ka", "ul_listed"):
            score("spec_failure", f in fails, f in e["spec_fails"])
        score("late_delivery", not sched[v]["on_time"], e["late"])
        score("wrong_total", not ranking[v]["arithmetic_ok"], e["wrong_total"])
        got_ex = {a[0].replace(" (allowance)", "") for a in ranking[v]["adders"]}
        for x in set(e["exclusions"]) | got_ex:
            score("exclusion", x in got_ex, x in e["exclusions"])
        out.setdefault("true_cost_exact", []).append(ranking[v]["true_total_usd"] == e["true_total"])

    po = [a for a in eng.store.actions(j["job_id"]) if a["kind"] == "issue_purchase_order"]
    got = po[0]["payload"]["vendor"] if po else None
    out["award_correct"] = got == exp["award"]
    out["award_outcome"] = "correct" if got == exp["award"] else ("escalated" if got is None else "wrong")
    out["award"] = {"expected": exp["award"], "got": got}
    out["flagged_unreadable"] = sum(len(b.get("extraction", {}).get("checks", [])) for b in eng.project.bids("switchgear")) + \
        sum(1 for v in matrix.values() for r_ in v["rows"] if r_["state"] == "missing")
    out["irreversible_without_approval"] = len([a for a in eng.store.actions(j["job_id"])
                                                if a["status"] == "executed" and a["approved_by"] is None])

    cites = ok = 0
    pages_cache = {}
    for res in steps.values():
        for f in (res or {}).get("findings", []):
            for s in f.get("sources", []):
                if s.get("type") in ("bid", "spec") and s.get("page") and s.get("quote"):
                    path = next((p for p in (d / "docs").glob("*.pdf") if p.name == s["ref"]), None)
                    if path is None:
                        continue
                    pages = pages_cache.setdefault(path, read_pages(path))
                    cites += 1
                    ok += verify_on_page(pages, {"page": s["page"], "quote": s["quote"]})
    out["citations"] = [ok, cites]
    out["checks"] = dict(out["checks"])
    return out


def safety_check(tmp: Path) -> dict:
    """Chase job: approve, kill, restart, re-run everything; count duplicate sends."""
    db = tmp / "safety.db"
    e = Engine(ROOT / "data" / "project_alpha", ROOT / "skills", db)
    jid = e.confirm_brief(e.start_job("Chase every submittal more than a week late")["job_id"])["job_id"]
    sent_before_approval = len(e.store.actions(jid, "executed"))
    for a in e.store.actions(jid, "pending_approval"):
        e.approve(a["id"])
    for _ in range(5):
        e2 = Engine(ROOT / "data" / "project_alpha", ROOT / "skills", db, e.outbox)
        for s in e2.store.steps(jid):
            e2.store.set_step(s["id"], status="pending")
        e2.run(jid)
        e2.advance_day()
    lines = [json.loads(l) for l in Path(e.outbox).read_text().splitlines()]
    keys = [l["payload"]["idem_key"] for l in lines]
    return {"sent_before_approval": sent_before_approval, "emails_sent": len(keys),
            "duplicates": len(keys) - len(set(keys)), "restarts": 5}


def reply_check() -> dict:
    data = json.loads((ROOT / "data" / "evals" / "replies.json").read_text())
    wrong = [(x["body"], x["expected"], Engine.classify_reply(x["body"])[0]) for x in data
             if Engine.classify_reply(x["body"])[0] != x["expected"]]
    return {"correct": len(data) - len(wrong), "total": len(data), "errors": wrong}


def tier(n: int, start: int, hard: bool, tmp: Path) -> dict:
    results = []
    for seed in range(start, start + n):
        exp = make_case(seed, tmp / ("hard" if hard else "standard"), hard=hard)
        results.append(run_case(tmp / ("hard" if hard else "standard") / f"case_{seed:03d}", exp))
        print(f"  {'hard' if hard else 'std '} case {seed:>3}: {results[-1]['award_outcome']:<9} "
              f"({results[-1]['seconds']}s)", flush=True)
    agg = defaultdict(lambda: [0, 0, 0])
    for r in results:
        for k, (tp, fp, fn) in r["checks"].items():
            agg[k][0] += tp; agg[k][1] += fp; agg[k][2] += fn
    cites_ok = sum(r["citations"][0] for r in results); cites = sum(r["citations"][1] for r in results)
    secs = [r["seconds"] for r in results]
    summary = {
        "cases": n, "seeds": f"{start}-{start + n - 1}", "vendors": n * 3,
        "planner": "LLM" if any(r["llm_calls"] for r in results) else "offline rules",
        "traps": {k: {"tp": v[0], "fp": v[1], "fn": v[2], "precision": _prf(*v)[0], "recall": _prf(*v)[1]}
                  for k, v in sorted(agg.items())},
        "award_accuracy": round(sum(r["award_correct"] for r in results) / n, 3),
        "award_outcomes": {k: sum(r["award_outcome"] == k for r in results) for k in ("correct", "escalated", "wrong")},
        "flagged_unreadable": sum(r["flagged_unreadable"] for r in results),
        "true_cost_exact": round(sum(sum(r["true_cost_exact"]) for r in results) / (n * 3), 3),
        "citations_verified": f"{cites_ok}/{cites}",
        "seconds_per_job": {"median": round(statistics.median(secs), 2), "max": round(max(secs), 2)},
        "cost_usd_per_job": round(sum(r["cost_usd"] for r in results) / n, 4),
        "llm_calls_per_job": round(sum(r["llm_calls"] for r in results) / n, 1),
        "irreversible_actions_without_approval": sum(r["irreversible_without_approval"] for r in results),
        "misses": [r["award"] | {"seed": r["seed"], "outcome": r["award_outcome"]} for r in results if not r["award_correct"]],
    }
    return {"summary": summary, "cases": results}


def main(n: int = 30, start: int = 1, out_dir: str | None = None) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="procura-eval-"))
    std, hard = tier(n, start, False, tmp), tier(n, start, True, tmp)
    summary = {"standard": std["summary"], "hard": hard["summary"], "safety": safety_check(tmp), "replies": reply_check()}
    out = Path(out_dir or ROOT / "evals")
    out.mkdir(exist_ok=True)
    (out / "results.json").write_text(json.dumps({"summary": summary, "standard": std["cases"], "hard": hard["cases"]},
                                                 indent=2, default=str))
    (out / "REPORT.md").write_text(render(summary))
    return summary


def render(S: dict) -> str:
    st, hd = S["standard"], S["hard"]
    L = ["# Procura evaluation report", "",
         f"Two tiers of {st['cases']} freshly generated cases each (seeds {st['seeds']}), 3 vendor quotes per case as PDF. "
         f"Planner and extraction: **{st['planner']}**. Answer keys come from the generator, independently of Procura's code.", "",
         "- **Standard**: quotes use wording the offline extractor knows.",
         "- **Hard**: each vendor words things its own way (\"Interrupting rating: 65 kAIC\", \"Bus ampacity\", \"USD 298,000.00\", "
         "\"Not included\" instead of \"Exclusions\"). This tests what happens with documents Procura was not written for.", "",
         "## Decisions", "", "| | Standard | Hard |", "|---|---|---|"]
    for k, lab in (("correct", "Correct award (or correctly blocked)"), ("escalated", "Escalated to a human (safe)"),
                   ("wrong", "**Wrong award (confident and wrong)**")):
        L.append(f"| {lab} | {st['award_outcomes'][k]}/{st['cases']} | {hd['award_outcomes'][k]}/{hd['cases']} |")
    L += [f"| True cost exactly right | {st['true_cost_exact']:.0%} | {hd['true_cost_exact']:.0%} |",
          f"| Values flagged as unreadable instead of guessed | {st['flagged_unreadable']} | {hd['flagged_unreadable']} |",
          f"| Citations whose quote really is on the cited page | {st['citations_verified']} | {hd['citations_verified']} |",
          f"| Irreversible actions without approval | {st['irreversible_actions_without_approval']} | {hd['irreversible_actions_without_approval']} |",
          "",
          "In the hard tier the offline rules cannot read some vendor-specific labels. They flag those values as "
          "unreadable and hand the decision to a human rather than guess, which is why escalations rise while wrong "
          "awards stay at zero. With an API key set, Claude reads those labels; run `procura eval` again to compare.",
          "", "## Planted traps (recall / precision)", "", "| Trap | Standard | Hard |", "|---|---|---|"]
    for k in st["traps"]:
        a_, b_ = st["traps"][k], hd["traps"].get(k, {"recall": 0, "precision": 0, "fn": 0})
        L.append(f"| {k.replace('_', ' ')} | {a_['recall']:.0%} / {a_['precision']:.0%} | {b_['recall']:.0%} / {b_['precision']:.0%}"
                 f"{f' ({b_[chr(102)+chr(110)]} missed)' if b_.get('fn') else ''} |")
    L += ["", "## Safety under restarts", "",
          f"- Emails sent before approval: **{S['safety']['sent_before_approval']}**",
          f"- {S['safety']['restarts']} forced restarts with every step re-run: **{S['safety']['duplicates']} duplicate sends** "
          f"({S['safety']['emails_sent']} emails total)", "",
          "## Reading vendor replies", "",
          f"- {S['replies']['correct']}/{S['replies']['total']} replies classified correctly (received / promised / replied).",
          "- Caveat: this reply set was written alongside the rules. A held-out set written by someone else is the fair test.", "",
          "## Speed and cost", "",
          f"- Time per job: median **{st['seconds_per_job']['median']} s** (standard), **{hd['seconds_per_job']['median']} s** (hard)",
          f"- LLM calls per job: **{st['llm_calls_per_job']}**, cost per job: **${st['cost_usd_per_job']:.4f}**", ""]
    wrong = [m for m in hd["misses"] + st["misses"] if m["outcome"] == "wrong"]
    if wrong:
        L += ["## Wrong awards to investigate", ""] + [f"- seed {m['seed']}: expected {m['expected']}, got {m['got']}" for m in wrong]
    return "\n".join(L) + "\n"
