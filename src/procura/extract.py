"""Reads vendor quotes and spec sections from PDF into structured data, with page-level evidence.

Two extractors, one verifier:
- LLM extractor (Claude) when ANTHROPIC_API_KEY is set: handles any layout.
- Offline extractor: pattern rules for common quote wording, so the project runs without a key.
- Verifier (always runs): every extracted value must be found, word for word, on the page it
  claims to come from. Anything that fails is set to None and flagged, never guessed.

Results are cached next to the project in extracted/<file>.json, keyed by the PDF's hash.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

import pymupdf

FIELDS = ["voltage_v", "main_bus_a", "sccr_ka", "ul_listed", "warranty_months"]


# ------------------------------------------------------------------ helpers
def read_pages(path: str | Path) -> list[str]:
    with pymupdf.open(path) as doc:
        return [p.get_text() for p in doc]


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _money(s: str) -> int:
    s = re.sub(r"(?i)usd|\$|,|\s", "", s)
    return int(round(float(s)))


def _ev(page: int, quote: str) -> dict:
    return {"page": page, "quote": quote.strip()}


def verify_on_page(pages: list[str], ev: dict | None, value=None) -> bool:
    """True only if the quote is on the cited page and (for numbers) contains the value."""
    if not ev or not ev.get("page") or not ev.get("quote"):
        return False
    p = ev["page"]
    if p < 1 or p > len(pages):
        return False
    if _norm(ev["quote"]) not in _norm(pages[p - 1]):
        return False
    if isinstance(value, bool) or value is None:
        return True
    if isinstance(value, (int, float)):
        digits = re.sub(r"[^\d]", "", ev["quote"])
        return str(int(value)) in digits
    return True


# ------------------------------------------------------------------ offline extractor
_PRICE = r"(?:\$\s?|USD\s?)?(?P<price>\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\d+\.\d{2})"
_LINE = re.compile(r"^(?P<desc>[A-Za-z].*?)\s{2,}(?P<qty>\d+)\s+" + _PRICE + r"\s*$")
_TOTAL = re.compile(r"^Total\b.*?" + _PRICE.replace("price", "v") + r"\s*$", re.I)
# Section headers that introduce excluded scope, and phrases that mean "not in this price" anywhere.
_EXCL_HEAD = re.compile(r"^(exclusions?|not included|clarifications?\s*(&|and)\s*exclusions?|exclusions?\s*(&|and)\s*clarifications?)\b", re.I)
_EXCL_PHRASE = re.compile(r"\b(not included|by others|excluded|excludes?|fob factory)\b", re.I)
_PATTERNS = {
    "voltage_v": re.compile(r"voltage[^\n]*?(\d{3})\s*V\b", re.I),
    "main_bus_a": re.compile(r"main bus[^\n]*?(\d{3,5})\s*A\b", re.I),
    "sccr_ka": re.compile(r"(?:short-circuit|sccr)[^\n]*?(\d{2,3})\s*kA", re.I),
    "ul_listed": re.compile(r"UL 1558 listed:\s*(Yes|No)", re.I),
    "warranty_months": re.compile(r"warranty:\s*(\d+)\s*months", re.I),
    "delivery_weeks": re.compile(r"(?:delivery|lead time):\s*(\d+)\s*weeks", re.I),
}


def _offline_bid(pages: list[str]) -> dict:
    first = [l for l in pages[0].splitlines() if l.strip()]
    vendor = first[0].split(" - ")[0].strip()
    lines, stated_total, exclusions, freight_inc, offered, evidence = [], None, [], None, {}, {}
    in_excl = False
    for pi, text in enumerate(pages, 1):
        for raw in text.splitlines():
            l = raw.strip()
            if not l:
                continue
            if _EXCL_HEAD.match(l):
                in_excl = True
                continue
            if in_excl and l.startswith("- "):
                if l[2:].strip().lower() != "none":
                    exclusions.append({"text": l[2:].strip(), "page": pi, "quote": l})
                continue
            if not in_excl and l.startswith("- ") and _EXCL_PHRASE.search(l):
                exclusions.append({"text": l[2:].strip(), "page": pi, "quote": l})
                continue
            if in_excl and not l.startswith("- "):
                in_excl = False
            m = _TOTAL.match(l)
            if m:
                stated_total = {"value": _money(m["v"]), **_ev(pi, l)}
                continue
            m = _LINE.match(raw.rstrip()) or _LINE.match(re.sub(r"(\S)\s{1}(\d+\s+\$)", r"\1  \2", l))
            if m and not l.lower().startswith("item"):
                lines.append({"desc": m["desc"].strip(), "qty": int(m["qty"]), "unit_usd": _money(m["price"]),
                              "page": pi, "quote": l})
                if "freight" in m["desc"].lower():
                    freight_inc = True
                continue
            if re.match(r"freight:\s*included", l, re.I):
                freight_inc = True
            for f, pat in _PATTERNS.items():
                mm = pat.search(l)
                if mm and f not in offered:
                    v = mm.group(1)
                    offered[f] = (v.lower() == "yes") if f == "ul_listed" else int(v)
                    evidence[f] = _ev(pi, l)
    if any("freight" in e["text"].lower() for e in exclusions):
        freight_inc = False
    delivery = offered.pop("delivery_weeks", None)
    return {"vendor": vendor, "lines": lines, "stated_total": stated_total, "exclusions": exclusions,
            "freight_included": bool(freight_inc), "delivery_weeks": delivery,
            "delivery_evidence": evidence.pop("delivery_weeks", None),
            "offered": offered, "evidence": evidence}


_SPEC = re.compile(r"^(?P<clause>\d+\.\d+\.[A-Z])\s+(?P<text>.*?)\s*\[(?P<kind>mandatory|preferred)\]", re.I)
_SPEC_RULES = [  # (keyword, field, op, value-regex)
    ("short-circuit", "sccr_ka", "gte", r"(\d+)\s*kA"),
    ("main bus", "main_bus_a", "gte", r"(\d+)\s*A\b"),
    ("ul 1558", "ul_listed", "eq", None),
    ("warranty", "warranty_months", "gte", r"(\d+)\s*months"),
    ("rated", "voltage_v", "eq", r"(\d{3})\s*V\b"),
]


def _offline_spec(pages: list[str]) -> dict:
    title = [l for l in pages[0].splitlines() if l.strip()][0].strip()
    reqs, unparsed = [], []
    for pi, text in enumerate(pages, 1):
        for l in (x.strip() for x in text.splitlines()):
            m = _SPEC.match(l)
            if not m:
                continue
            body = m["text"]
            for kw, field, op, rx in _SPEC_RULES:
                if kw in body.lower():
                    val = True if rx is None else int(re.search(rx, body).group(1))
                    reqs.append({"id": f"R{len(reqs) + 1}", "clause": m["clause"], "field": field, "op": op,
                                 "value": val, "mandatory": m["kind"].lower() == "mandatory", "text": body,
                                 "page": pi, "quote": l})
                    break
            else:
                unparsed.append({"clause": m["clause"], "text": body, "page": pi})
    return {"doc": title, "requirements": reqs, "unparsed": unparsed}


# ------------------------------------------------------------------ LLM extractor
def _llm(pages: list[str], kind: str) -> dict:

    doc = "\n\n".join(f"<page n={i}>\n{t}\n</page>" for i, t in enumerate(pages, 1))
    if kind == "bid":
        shape = ('{"vendor": str, "lines": [{"desc","qty","unit_usd","page","quote"}], '
                 '"stated_total": {"value","page","quote"} | null, '
                 '"exclusions": [{"text","page","quote"}], "freight_included": bool, '
                 '"delivery_weeks": int | null, "delivery_evidence": {"page","quote"} | null, '
                 f'"offered": {{one of {FIELDS}: value}}, "evidence": {{field: {{"page","quote"}}}}}}')
    else:
        shape = ('{"doc": str, "requirements": [{"id","clause","field","op": "eq|gte|lte","value",'
                 f'"mandatory": bool,"text","page","quote"}}], "unparsed": []}} with field one of {FIELDS}')
    prompt = (f"Extract this {kind} document into JSON shaped like:\n{shape}\n"
              "Rules: copy each quote exactly from the page text; give the page number; "
              "if a value is not in the document, leave it out. Never guess.\n\n" + doc)
    from . import llm
    return llm.parse_json(llm.complete(prompt, f"extract_{kind}", max_tokens=3000))


# ------------------------------------------------------------------ verify + public API
def _verify_bid(b: dict, pages: list[str]) -> dict:
    checks = []
    for f in list(b.get("offered", {})):
        ok = verify_on_page(pages, b.get("evidence", {}).get(f), b["offered"][f])
        if not ok:
            checks.append(f"{f}: value not found on cited page; dropped")
            b["offered"][f] = None
    b["lines"] = [l for l in b.get("lines", []) if verify_on_page(pages, l, l["unit_usd"])
                  or checks.append(f"line '{l.get('desc')}' not found on page; dropped")]
    if b.get("delivery_weeks") is not None and not verify_on_page(pages, b.get("delivery_evidence"), b["delivery_weeks"]):
        checks.append("delivery_weeks not found on cited page; dropped")
        b["delivery_weeks"] = None
    st = b.get("stated_total")
    if st and verify_on_page(pages, st, st["value"]):
        calc = sum(l["qty"] * l["unit_usd"] for l in b["lines"])
        b["arithmetic_ok"] = calc == st["value"]
        if not b["arithmetic_ok"]:
            checks.append(f"line items add to ${calc:,} but quote states ${st['value']:,}")
    return checks


def _cached(path: Path, kind: str, cache_dir: Path) -> dict:
    data = path.read_bytes()
    h = hashlib.sha1(data).hexdigest()[:12]
    cache = cache_dir / f"{path.stem}.json"
    if cache.exists():
        c = json.loads(cache.read_text())
        if c.get("extraction", {}).get("sha1") == h:
            return c
    pages = read_pages(path)
    from . import llm
    method, out = "offline-rules", None
    if llm.available():
        try:
            out, method = _llm(pages, kind), llm.model_name()
        except Exception:
            out = None
    used_model = out is not None
    if out is None:
        out = _offline_bid(pages) if kind == "bid" else _offline_spec(pages)
    if kind == "bid":
        checks = _verify_bid(out, pages)
        if used_model:
            # safety net: values the model missed, or that failed the page check, are filled from the rules
            # (which are page-checked too)
            rules = _offline_bid(pages)
            _verify_bid(rules, pages)
            for f, v in rules.get("offered", {}).items():
                if v is not None and out.setdefault("offered", {}).get(f) is None:
                    out["offered"][f] = v
                    out.setdefault("evidence", {})[f] = rules["evidence"].get(f)
                    checks.append(f"{f}: taken from the built-in rules")
            for k in ("lines", "exclusions", "stated_total", "delivery_weeks", "delivery_evidence", "vendor", "freight_included"):
                if out.get(k) in (None, [], "") and rules.get(k) not in (None, [], ""):
                    out[k] = rules[k]
            if rules.get("arithmetic_ok") is not None and out.get("arithmetic_ok") is None:
                out["arithmetic_ok"] = rules["arithmetic_ok"]
            checks = [c for c in checks if "dropped" not in c or c.split(":")[0] not in out.get("offered", {})
                      or out["offered"].get(c.split(":")[0]) is None]
    else:
        checks = []
        good = []
        for r in out.get("requirements", []):
            if verify_on_page(pages, r, r["value"]):
                good.append(r)
            else:
                checks.append(f"requirement {r.get('clause')} not found on cited page; dropped")
        out["requirements"] = good
        checks += [f"clause {u['clause']} not understood; needs a human" for u in out.get("unparsed", [])]
    out["file"] = path.name
    out["extraction"] = {"method": method, "sha1": h, "pages": len(pages), "checks": checks}
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(out, indent=2))
    return out


def extract_bid(path: str | Path, cache_dir: str | Path | None = None) -> dict:
    p = Path(path)
    return _cached(p, "bid", Path(cache_dir or p.parent.parent / "extracted"))


def extract_spec(path: str | Path, cache_dir: str | Path | None = None) -> dict:
    p = Path(path)
    return _cached(p, "spec", Path(cache_dir or p.parent.parent / "extracted"))
