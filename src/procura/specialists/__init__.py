"""Specialist functions. Each takes (ctx, inputs) and returns a models.Result.

ctx gives access to the project files, today's simulated date and the store.
Maths is always done in code, never by the LLM.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

from ..models import EvidenceState as ES, Finding, Result, Source
from ..project import Project


@dataclass
class Ctx:
    project: Project
    today: date
    job_id: str
    step_id: str
    state: dict          # results of earlier steps in this job, by skill name


def _sources_for_bid(b: dict, page: int | None = None, quote: str | None = None) -> Source:
    return Source(type="bid", ref=b["file"], page=page, quote=quote)


# ---------------------------------------------------------------- bid_compare
def _allowance_for(text: str, allowances: dict) -> tuple[str, int] | None:
    t = text.lower()
    for k, v in allowances.items():
        if not k.startswith("_") and k in t:
            return k, v
    return None


def _extraction_findings(b: dict) -> list[Finding]:
    checks = b.get("extraction", {}).get("checks", [])
    return [Finding(text=f"{b['vendor']}: {c}", state=ES.MISSING, severity="medium",
                    sources=[Source(type="bid", ref=b["file"])]) for c in checks]


def bid_compare(ctx: Ctx, inputs: dict) -> Result:
    pkg = inputs.get("package", "switchgear")
    bids = ctx.project.bids(pkg)
    if not bids:
        return Result(step="bid_compare", status="needs_human", confidence=0.0,
                      findings=[Finding(text=f"No bids found for package '{pkg}'", state=ES.MISSING)]).finalize()
    budget = ctx.project.package(pkg).get("budget_usd")
    allowances = ctx.project.allowances()
    rows, findings = [], []
    for f in ctx.project.missing_documents(pkg):
        findings.append(Finding(text=f"{f} is missing or unreadable, so that vendor is left out until it arrives",
                                state=ES.MISSING, severity="high", sources=[Source(type="document", ref=f)]))
    for b in bids:
        findings += _extraction_findings(b)
        base = sum(l["qty"] * l["unit_usd"] for l in b["lines"])
        adders = []
        freight_excluded = not b.get("freight_included")
        if freight_excluded and not any("freight" in e["text"].lower() for e in b.get("exclusions", [])):
            fr = b.get("freight_estimate_usd") or allowances.get("freight", 0)
            adders.append(("freight not in quote (allowance)", fr))
        for ex in b.get("exclusions", []):
            est = ex.get("estimate_usd")
            hit = None if est else _allowance_for(ex["text"], allowances)
            amount = est or (hit[1] if hit else None)
            if amount:
                adders.append((f"{ex['text']} (allowance)", amount))
            else:
                findings.append(Finding(text=f"{b['vendor']}: no allowance for exclusion '{ex['text']}'; cost unknown",
                                        state=ES.MISSING, severity="medium",
                                        sources=[_sources_for_bid(b, ex.get("page"), ex.get("quote", ex["text"]))]))
            findings.append(Finding(text=f"{b['vendor']}: exclusion - {ex['text']}", state=ES.VERIFIED,
                                    severity="medium",
                                    sources=[_sources_for_bid(b, ex.get("page"), ex.get("quote", ex["text"]))]))
        if b.get("arithmetic_ok") is False:
            findings.append(Finding(text=f"{b['vendor']}: quote total does not match its line items",
                                    state=ES.CONTRADICTED, severity="high",
                                    sources=[_sources_for_bid(b, b["stated_total"]["page"], b["stated_total"]["quote"])]))
        true_total = base + sum(a[1] for a in adders)
        rows.append({"vendor": b["vendor"], "quoted_total_usd": base, "adders": adders,
                     "true_total_usd": true_total, "delivery_weeks": b.get("delivery_weeks"),
                     "within_budget": budget is None or true_total <= budget, "file": b["file"],
                     "arithmetic_ok": b.get("arithmetic_ok", True) is not False,
                     "line_sources": [{"page": l.get("page"), "quote": l.get("quote")} for l in b["lines"]]})
    rows.sort(key=lambda r: r["true_total_usd"])
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    findings.insert(0, Finding(
        text=f"Lowest true cost: {rows[0]['vendor']} at ${rows[0]['true_total_usd']:,} (after pricing in exclusions)",
        sources=[Source(type="bid", ref=rows[0]["file"])]))
    if allowances.get("_source"):
        findings.append(Finding(text=f"Exclusions priced using: {allowances['_source']}", state=ES.PARTIAL,
                                sources=[Source(type="project", ref="project.json", quote="allowances")]))
    return Result(step="bid_compare", confidence=0.95, findings=findings,
                  data={"package": pkg, "budget_usd": budget, "ranking": rows})


# ------------------------------------------------------------ spec_compliance
_OPS = {"eq": lambda a, b: a == b, "gte": lambda a, b: a is not None and a >= b,
        "lte": lambda a, b: a is not None and a <= b}


def spec_compliance(ctx: Ctx, inputs: dict) -> Result:
    pkg = inputs.get("package", "switchgear")
    spec, bids = ctx.project.spec(pkg), ctx.project.bids(pkg)
    matrix, findings = {}, []
    for c in spec.get("extraction", {}).get("checks", []):
        findings.append(Finding(text=f"Spec: {c}", state=ES.MISSING, severity="high",
                                sources=[Source(type="spec", ref=spec.get("file", spec["doc"]))]))
    for b in bids:
        offered, ev, rows = b.get("offered", {}), b.get("evidence", {}), []
        for r in spec["requirements"]:
            val = offered.get(r["field"])
            if val is None:
                state = ES.MISSING
            elif _OPS[r["op"]](val, r["value"]):
                state = ES.VERIFIED
            else:
                state = ES.CONTRADICTED
            e = ev.get(r["field"]) or {}
            rows.append({"req": r["id"], "clause": r["clause"], "text": r["text"], "required": r["value"],
                         "offered": val, "state": state.value, "mandatory": r["mandatory"],
                         "bid_page": e.get("page", b.get("offered_page")), "bid_quote": e.get("quote")})
            if state != ES.VERIFIED:
                findings.append(Finding(
                    text=f"{b['vendor']}: {r['text']} - offered {val}, required {r['value']}",
                    state=state if r["mandatory"] else ES.PARTIAL,
                    severity="high" if r["mandatory"] else "low",
                    sources=[_sources_for_bid(b, e.get("page", b.get("offered_page")), e.get("quote")),
                             Source(type="spec", ref=spec.get("file", spec["doc"]), clause=r["clause"],
                                    page=r.get("page"), quote=r.get("quote", r["text"]))]))
        passes = all(x["state"] == "verified" for x in rows if x["mandatory"])
        matrix[b["vendor"]] = {"passes_mandatory": passes, "rows": rows}
    # A vendor failing a requirement is a finding about that vendor, not doubt about this check.
    return Result(step="spec_compliance", confidence=0.95, findings=findings, data={"matrix": matrix})


# ------------------------------------------------------------- schedule_check
def schedule_check(ctx: Ctx, inputs: dict) -> Result:
    mode = inputs.get("mode", "bids")
    sched = {a["id"]: a for a in ctx.project.schedule()}
    findings, data = [], {}
    if mode == "bids":
        pkg = inputs.get("package", "switchgear")
        p = ctx.project.package(pkg)
        need = date.fromisoformat(p["required_on_site"])
        award = max(ctx.today, date.fromisoformat(p.get("award_by", ctx.today.isoformat())))
        for b in ctx.project.bids(pkg):
            if b.get("delivery_weeks") is None:
                data[b["vendor"]] = {"arrives": None, "slack_days": None, "on_time": False}
                findings.append(Finding(text=f"{b['vendor']}: no delivery time found in the quote",
                                        state=ES.MISSING, severity="high", sources=[_sources_for_bid(b)]))
                continue
            arrive = award + timedelta(weeks=b["delivery_weeks"])
            slack = (need - arrive).days
            data[b["vendor"]] = {"arrives": arrive.isoformat(), "slack_days": slack, "on_time": slack >= 0}
            if slack < 0:
                findings.append(Finding(
                    text=f"{b['vendor']}: arrives {arrive}, {-slack} days after required-on-site {need}",
                    state=ES.CONTRADICTED, severity="high",
                    sources=[_sources_for_bid(b, (b.get("delivery_evidence") or {}).get("page"),
                                              (b.get("delivery_evidence") or {}).get("quote", f"{b['delivery_weeks']} weeks")),
                             Source(type="project", ref="project.json", quote=f"required_on_site {need}")]))
    else:  # submittals
        days_late = int(inputs.get("days_late", 7))
        at_risk = []
        for s in ctx.project.submittals():
            if s["status"] == "received":
                continue
            late = (ctx.today - date.fromisoformat(s["due_date"])).days
            if late < days_late:
                continue
            act = sched.get(s["schedule_activity"])
            starts_in = (date.fromisoformat(act["start"]) - ctx.today).days if act else None
            risk = act is not None and starts_in - int(act["float_days"]) < 21
            at_risk.append({"submittal": s["id"], "days_late": late, "activity": s["schedule_activity"],
                            "activity_starts_in_days": starts_in, "schedule_risk": risk})
            if risk:
                findings.append(Finding(
                    text=f"{s['id']} ({s['item']}) is {late} days late; activity {act['id']} '{act['activity']}' "
                         f"starts in {starts_in} days with {act['float_days']} days float",
                    state=ES.VERIFIED, severity="high",
                    sources=[Source(type="submittal_log", ref="submittals.csv", row=s["id"]),
                             Source(type="schedule", ref="schedule.csv", row=act["id"])]))
        data["late_submittals"] = at_risk
    return Result(step="schedule_check", confidence=0.9, findings=findings, data=data)


# ------------------------------------------------------------ gather_context
def gather_context(ctx: Ctx, inputs: dict) -> Result:
    """Pulls together what the job needs from the mailbox, documents and logs, and lists what's missing."""
    kind, pkg = inputs.get("kind"), inputs.get("package")
    terms, findings, missing = set(), [], []
    have = []
    if kind == "procure_package":
        terms |= {pkg or "", "switchgear", "quote", "proposal"}
        p = ctx.project.package(pkg)
        for f in p.get("bid_files", []):
            ok = (ctx.project.root / f).exists() and Path(f).name not in ctx.project.missing_documents(pkg)
            (have if ok else missing).append(f"Quote {Path(f).name}" + ("" if ok else " is missing or unreadable"))
        if p.get("spec_file") and (ctx.project.root / p["spec_file"]).exists():
            have.append(f"Spec {Path(p['spec_file']).name}")
        else:
            missing.append("No spec section for this package")
        if len(p.get("bid_files", [])) < 2:
            missing.append("Fewer than two quotes: nothing to compare against")
        for k, label in (("budget_usd", "budget"), ("required_on_site", "required-on-site date")):
            (have if p.get(k) else missing).append(f"{label.capitalize()}: {p[k]}" if p.get(k) else f"No {label} given")
        for b in ctx.project.bids(pkg):
            terms.add(b["vendor"].split(" (")[0].lower())
            terms.add(b["file"].lower().replace("_quote.pdf", "").replace("vendor", "vendor"))
    elif kind == "chase_submittals":
        days = int(inputs.get("days_late", 7))
        late = [s for s in ctx.project.submittals() if s["status"] != "received"
                and (ctx.today - date.fromisoformat(s["due_date"])).days >= days]
        have.append(f"Submittal log: {len(late)} submittals {days}+ days late")
        sched = {a["id"] for a in ctx.project.schedule()}
        for s in late:
            terms |= {s["id"].lower(), s["item"].split()[0].lower(), s["vendor_email"].lower()}
            if not s["vendor_email"]:
                missing.append(f"{s['id']} ({s['item']}) has no vendor email, so I can't chase it")
            if s["schedule_activity"] not in sched:
                missing.append(f"{s['id']} points to activity {s['schedule_activity']}, which isn't in the schedule")
    terms = {t for t in terms if t and len(t) > 2}
    import re as _re
    pats = [_re.compile(r"(?<![a-z0-9])" + _re.escape(t) + r"(?![a-z0-9])") for t in terms]
    mails = [m for m in ctx.project.mailbox()
             if any(p_.search((m["subject"] + " " + m["body"] + " " + m["from"]).lower()) for p_ in pats)]
    for m in mails:
        findings.append(Finding(text=f"Email {m['id']} ({m['date']}) from {m['from']}: {m['subject']}",
                                sources=[Source(type="email", ref=f"mailbox {m['id']}", quote=m["body"][:160])]))
    for h in have:
        findings.append(Finding(text=f"Have: {h}", sources=[Source(type="project", ref="project files")]))
    for x in missing:
        findings.append(Finding(text=f"Missing: {x}", state=ES.MISSING, severity="medium",
                                sources=[Source(type="project", ref="project files")]))
    critical = kind == "procure_package" and not ctx.project.bids(pkg)
    return Result(step="gather_context", status="needs_human" if critical else "ok", confidence=0.9,
                  needs_human=critical, findings=findings,
                  data={"emails": [m["id"] for m in mails], "have": have, "missing": missing},
                  next_action=("Upload at least one quote" if critical else
                               ("Tell me about: " + "; ".join(missing)) if missing else None))


# ------------------------------------------------------------ followup_writer
def followup_writer(ctx: Ctx, inputs: dict) -> Result:
    days_late = int(inputs.get("days_late", 7))
    drafts, no_contact = [], []
    for s in ctx.project.submittals():
        if s["status"] != "open":
            continue
        late = (ctx.today - date.fromisoformat(s["due_date"])).days
        if late < days_late:
            continue
        if not s["vendor_email"]:
            no_contact.append(s)
            continue
        drafts.append({
            "idem_key": f"chase:{s['id']}:{s['due_date']}",
            "to": s["vendor_email"],
            "subject": f"Overdue submittal {s['id']}: {s['item']}",
            "body": (f"Hello,\n\nThe {s['item']} submittal ({s['id']}) was due on {s['due_date']} and is now "
                     f"{late} days late. Please send it, or a firm date, by reply.\n\nThanks,\nProject Alpha team"),
            "source": {"type": "submittal_log", "ref": "submittals.csv", "row": s["id"]},
        })
    return Result(step="followup_writer", confidence=0.9,
                  findings=[Finding(text=f"Drafted {len(drafts)} chase emails",
                                    sources=[Source(type="submittal_log", ref="submittals.csv")])] +
                           [Finding(text=f"{s['id']} ({s['item']}) is {(ctx.today - date.fromisoformat(s['due_date'])).days} days late "
                                         "but has no vendor email. Who should I contact?", state=ES.MISSING, severity="high",
                                    sources=[Source(type="submittal_log", ref="submittals.csv", row=s["id"])]) for s in no_contact],
                  data={"drafts": drafts},
                  next_action="Approve the chase emails" if drafts else None)


# ---------------------------------------------------------------- mocks
def vendor_discovery(ctx: Ctx, inputs: dict) -> Result:
    vendors = [b["vendor"] for b in ctx.project.bids(inputs.get("package", "switchgear"))]
    return Result(step="vendor_discovery", confidence=0.5,
                  findings=[Finding(text="MOCK: returning vendors already in the project bid set", state=ES.PARTIAL)],
                  data={"mock": True, "vendors": vendors}).finalize()


def lead_time(ctx: Ctx, inputs: dict) -> Result:
    return Result(step="lead_time", confidence=0.5,
                  findings=[Finding(text="MOCK: sample range only, not a prediction", state=ES.PARTIAL)],
                  data={"mock": True, "weeks_low": 12, "weeks_high": 26}).finalize()


SPECIALISTS: dict[str, Callable[[Ctx, dict], Result]] = {
    "gather_context": gather_context,
    "bid_compare": bid_compare,
    "spec_compliance": spec_compliance,
    "schedule_check": schedule_check,
    "followup_writer": followup_writer,
    "vendor_discovery": vendor_discovery,
    "lead_time": lead_time,
}
