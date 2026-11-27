"""Generates fresh, never-seen procurement cases with planted traps and known answers.

Each case is a tiny project folder: 3 vendor quotes as PDF (in one of three layouts),
a spec section PDF, and project.json. The answer key is computed from the generated
values, independently of Procura's code, and saved as expected.json.
"""
from __future__ import annotations

import json
import random
import shutil
import string
from datetime import date, timedelta
from pathlib import Path

from reportlab.lib.pagesizes import LETTER
from reportlab.pdfgen import canvas

ALPHA = Path(__file__).resolve().parents[3] / "data" / "project_alpha"
ALLOW = {"freight": 9500, "startup": 11000, "offloading": 2500, "spare parts": 4000}
REQUIRED_ON_SITE = date(2027, 3, 15)
AWARD_BY = date(2026, 12, 1)
BUDGET = 400_000


def _pdf(path: Path, pages: list[list[str]]):
    c = canvas.Canvas(str(path), pagesize=LETTER)
    for lines in pages:
        y = 740
        for ln in lines:
            bold = ln.startswith("#")
            c.setFont("Helvetica-Bold" if bold else "Helvetica", 13 if bold else 10.5)
            c.drawString(60, y, ln.lstrip("# "))
            y -= 20 if bold else 15
        c.setFont("Helvetica", 8)
        c.drawString(60, 40, "SYNTHETIC EVALUATION DOCUMENT - generated test case.")
        c.showPage()
    c.save()


def _row(desc: str, qty: int, price: int, fmt: str = "usd") -> str:
    p = {"usd": f"${price:,}", "code": f"USD {price:,}", "cents": f"{price:,}.00"}[fmt]
    return f"{desc:<40}{qty:<6}{p}"


# Wording variants for the "hard" tier: how different vendors say the same thing.
HARD = {
    "sccr": ["Short-circuit rating (SCCR): {} kA", "Withstand rating: {} kA", "Interrupting rating: {} kAIC", "SCCR {} kA"],
    "bus": ["Main bus rating: {} A", "Bus ampacity: {} A", "Main bus: {} A"],
    "warranty": ["Warranty: {} months", "Warranty period {} months", "{}-month warranty"],
    "delivery": ["Delivery: {} weeks after release", "Ships {} weeks after approval", "Lead time approx. {} wks"],
    "excl": ["Exclusions", "Not included", "Clarifications & exclusions"],
    "price": ["usd", "code", "cents"],
}


def _quote(path: Path, v: dict):
    w = v.get("wording")
    fmt = w["price"] if w else "usd"
    rows = [_row(l["desc"], l["qty"], l["unit_usd"], fmt) for l in v["lines"]]
    total = _row("Total", 1, v["stated_total"], fmt).replace("Total" + " " * 35 + "1     ", "Total" + " " * 41)
    if w:
        tech = [f"Rated voltage: {v['voltage']} V", w["bus"].format(v["bus"]), w["sccr"].format(v["sccr"]),
                f"UL 1558 listed: {'Yes' if v['ul'] else 'No'}", w["warranty"].format(v["warranty"])]
        deliv = w["delivery"].format(v["weeks"])
    else:
        tech = [f"Rated voltage: {v['voltage']} V", f"Main bus rating: {v['bus']} A",
                f"Short-circuit rating (SCCR): {v['sccr']} kA", f"UL 1558 listed: {'Yes' if v['ul'] else 'No'}",
                f"Warranty: {v['warranty']} months"]
        deliv = {"A": f"Delivery: {v['weeks']} weeks after approved submittals",
                 "B": f"Lead time: {v['weeks']} weeks ARO", "C": f"Delivery: {v['weeks']} weeks after release"}[v["style"]]
    excl = [f"- {e}" for e in v["exclusions"]] or ["- None"]
    eh = w["excl"] if w else None
    freight_note = ["Freight: included"] if v["freight_included"] else []
    if v["style"] == "A":
        pages = [[f"# {v['name']} - Quotation Q-{v['ref']}", "To: procurement team", "Validity: 30 days"],
                 ["# Pricing", "Item                                   Qty    Price (USD)", *rows, total, *freight_note],
                 ["# Technical data", *tech, deliv, f"# {eh or 'Exclusions and clarifications'}", *excl]]
    elif v["style"] == "B":
        pages = [[f"# {v['name']} - Proposal {v['ref']}", "# Price schedule", *rows, total, *freight_note],
                 ["# Equipment summary", *tech, deliv, f"# {eh or 'Exclusions'}", *excl]]
    else:
        pages = [[f"# {v['name']}", "Quotation", f"Reference: {v['ref']}"],
                 ["# Commercial", *rows, total, *freight_note],
                 ["# Technical compliance", *tech, deliv],
                 ["# Terms and conditions", "Payment: 30% advance, 70% on delivery", f"# {eh or 'Exclusions'}", *excl]]
    _pdf(path, pages)


def make_case(seed: int, root: Path, hard: bool = False) -> dict:
    rng = random.Random(seed)
    d = root / f"case_{seed:03d}"
    if d.exists():
        shutil.rmtree(d, ignore_errors=True)
    (d / "docs").mkdir(parents=True, exist_ok=True)
    shutil.copy(ALPHA / "schedule.csv", d / "schedule.csv")

    req_sccr, req_bus, req_warranty = rng.choice([42, 65]), rng.choice([3000, 4000]), 24
    _pdf(d / "docs" / "spec.pdf", [[
        "# Section 26 23 00 - Low-Voltage Switchgear (generated)", "# Part 2 - Products",
        "2.1.A  Switchgear shall be rated 480 V, 3-phase. [mandatory]",
        f"2.1.B  Main bus shall be rated not less than {req_bus} A. [mandatory]",
        f"2.3.B  Short-circuit current rating shall be not less than {req_sccr} kA. [mandatory]",
        "2.4.A  Switchgear shall be UL 1558 listed. [mandatory]",
        f"3.2.C  Warranty shall be not less than {req_warranty} months. [preferred]"]])

    letters = rng.sample(string.ascii_uppercase, 3)
    vendors, expected = [], {"seed": seed, "vendors": {}}
    for i, L in enumerate(letters):
        name = f"Vendor {L} (sample)"
        lines = [{"desc": "LV switchgear lineup, 6 sections", "qty": 1, "unit_usd": rng.randrange(250, 380) * 1000}]
        exclusions = []
        startup_in = rng.random() < 0.6
        if startup_in:
            lines.append({"desc": "Startup and testing", "qty": 1, "unit_usd": rng.randrange(8, 15) * 1000})
        else:
            exclusions.append("Startup and testing not included")
        freight_in = rng.random() < 0.6
        if freight_in:
            lines.append({"desc": "Freight to site", "qty": 1, "unit_usd": rng.randrange(5, 10) * 1000})
        else:
            exclusions.append("Freight FOB factory, by others")
        if rng.random() < 0.3:
            exclusions.append("Offloading at site by others")
        total = sum(l["qty"] * l["unit_usd"] for l in lines)
        wrong = rng.random() < 0.15
        stated = total + (rng.choice([5000, -3000, 10000]) if wrong else 0)
        v = {"name": name, "ref": f"{seed}{i}{rng.randrange(100, 999)}", "style": rng.choice("ABC"),
             "lines": lines, "stated_total": stated, "exclusions": exclusions, "freight_included": freight_in,
             "voltage": 480, "bus": rng.choice([3000, 4000, 5000]), "sccr": rng.choice([42, 50, 65, 85]),
             "ul": rng.random() < 0.9, "warranty": rng.choice([12, 18, 24, 36]), "weeks": rng.randint(8, 24)}
        if hard:
            v["wording"] = {k: rng.choice(opts) for k, opts in HARD.items()}
        fname = f"{L}_quote.pdf"
        _quote(d / "docs" / fname, v)
        vendors.append(fname)

        spec_fails = [f for f, bad in (("main_bus_a", v["bus"] < req_bus), ("sccr_ka", v["sccr"] < req_sccr),
                                      ("ul_listed", not v["ul"])) if bad]
        arrives = AWARD_BY + timedelta(weeks=v["weeks"])
        adders = sum(ALLOW[k] for e in exclusions for k in ALLOW if k in e.lower())
        true_total = total + adders
        expected["vendors"][name] = {
            "file": fname, "style": v["style"], "spec_fails": spec_fails, "warranty_short": v["warranty"] < req_warranty,
            "late": arrives > REQUIRED_ON_SITE, "wrong_total": wrong, "exclusions": exclusions,
            "true_total": true_total, "within_budget": true_total <= BUDGET}
    ok = [(e["true_total"], n) for n, e in expected["vendors"].items()
          if not e["spec_fails"] and not e["late"] and e["within_budget"] and not e["wrong_total"]]
    expected["award"] = min(ok)[1] if ok else None
    expected["award_total"] = min(ok)[0] if ok else None

    (d / "project.json").write_text(json.dumps({
        "name": f"Generated case {seed} (synthetic)", "start_date": "2026-11-20",
        "packages": {"switchgear": {"budget_usd": BUDGET, "required_on_site": REQUIRED_ON_SITE.isoformat(),
                                    "award_by": AWARD_BY.isoformat(),
                                    "bid_files": [f"docs/{f}" for f in vendors], "spec_file": "docs/spec.pdf"}},
        "allowances": {"_source": "Estimator allowances (sample)", **ALLOW}}, indent=2))
    (d / "expected.json").write_text(json.dumps(expected, indent=2))
    return expected
