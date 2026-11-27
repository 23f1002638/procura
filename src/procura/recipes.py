"""Safe recipes: Procura answers new questions by combining a few fixed building blocks
over the project's tables. Recipes are data (JSON), never code, so they are safe to run and save.

Building blocks:
  load(table)                         read a project table
  window(table, col, days)            keep rows dated from today to today+days
  join(left, right, on)               rows that share a value in column `on`
  time_overlap(table, point, start, end)  keep rows where time `point` falls between `start` and `end`
  select(table, cols)                 keep only some columns
"""
from __future__ import annotations

import csv
import json
import os
import re
from datetime import date, timedelta
from pathlib import Path

OPS = {"load", "window", "join", "time_overlap", "select"}
ALIASES = {"delivery": "deliveries", "deliveries": "deliveries", "crane": "crane", "lift": "crane",
           "schedule": "schedule", "activity": "schedule", "activities": "schedule",
           "submittal": "submittals", "submittals": "submittals", "po": "pos", "purchase order": "pos"}
TIME = re.compile(r"^\d{1,2}:\d{2}$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def tables(root: Path) -> dict[str, dict]:
    out = {}
    for p in sorted(Path(root).glob("*.csv")):
        with open(p, newline="") as f:
            rows = list(csv.DictReader(f))
        out[p.stem] = {"file": p.name, "columns": list(rows[0].keys()) if rows else [], "rows": rows}
    return out


def describe(recipe: list[dict]) -> list[str]:
    words = []
    for s in recipe:
        o = s["op"]
        if o == "load": words.append(f"Read the {s['table']} table")
        elif o == "window": words.append(f"Keep {s['table']} dated in the next {s['days']} days ({s['col']})")
        elif o == "join": words.append(f"Match {s['left']} with {s['right']} on the same {s['on']}")
        elif o == "time_overlap": words.append(f"Keep matches where {s['point']} falls between {s['start']} and {s['end']}")
        elif o == "select": words.append(f"Show {', '.join(s['cols'])}")
    return words


def run(recipe: list[dict], root: Path, today: date) -> dict:
    T = tables(root)
    env: dict[str, list[dict]] = {}
    for s in recipe:
        o = s.get("op")
        if o not in OPS:
            raise ValueError(f"unknown building block: {o}")
        if o == "load":
            t = T[s["table"]]
            env[s.get("as", s["table"])] = [{**r, "_src": [{"type": "table", "ref": t["file"], "row": r.get("id")}]}
                                            for r in t["rows"]]
        elif o == "window":
            hi = today + timedelta(days=int(s["days"]))
            env[s["table"]] = [r for r in env[s["table"]] if today <= date.fromisoformat(r[s["col"]]) <= hi]
        elif o == "join":
            L, R = env[s["left"]], env[s["right"]]
            env[s.get("as", "joined")] = [
                {**{f"{s['left']}.{k}": v for k, v in a.items() if k != "_src"},
                 **{f"{s['right']}.{k}": v for k, v in b.items() if k != "_src"}, "_src": a["_src"] + b["_src"]}
                for a in L for b in R if a.get(s["on"]) == b.get(s["on"])]
        elif o == "time_overlap":
            def mins(t): h, m = t.split(":"); return int(h) * 60 + int(m)
            env[s.get("as", s["table"])] = [r for r in env[s["table"]]
                                            if mins(r[s["start"]]) <= mins(r[s["point"]]) <= mins(r[s["end"]])]
        elif o == "select":
            env[s["table"]] = [{**{c: r.get(c) for c in s["cols"]}, "_src": r["_src"]} for r in env[s["table"]]]
    last = recipe[-1].get("as", recipe[-1].get("table"))
    return {"rows": env.get(last, []), "steps": describe(recipe)}


def _mentioned(text: str, T: dict) -> list[str]:
    t = text.lower()
    # "crane schedule", "delivery log": the qualifier names the table, the noun after it does not
    t = re.sub(r"\b(crane|delivery|deliveries|submittal|po)\s+(schedule|log|list|bookings?)\b", r"\1", t)
    hits = []
    for word, name in ALIASES.items():
        if re.search(rf"\b{word}\b", t) and name in T and name not in hits:
            hits.append(name)
    return hits


def compose_offline(text: str, root: Path) -> list[dict] | None:
    """Recognises 'which X clash/overlap with Y' over two dated tables."""
    T = tables(root)
    names = _mentioned(text, T)
    if len(names) != 2 or not re.search(r"\b(clash|clashes|overlap|conflict|collide|same time)\b", text, re.I):
        return None
    a, b = names
    ra, rb = T[a]["rows"][0], T[b]["rows"][0]
    on = next((c for c in T[a]["columns"] if c in T[b]["columns"] and DATE.match(ra.get(c, ""))), None)
    point = next((c for c in T[a]["columns"] if TIME.match(ra.get(c, ""))), None)
    spans = [c for c in T[b]["columns"] if TIME.match(rb.get(c, ""))]
    if not (on and point and len(spans) == 2):
        return None
    recipe = [{"op": "load", "table": a}, {"op": "load", "table": b}]
    if m := re.search(r"next (\d+) days|next week|this week", text, re.I):
        recipe.append({"op": "window", "table": a, "col": on, "days": int(m.group(1)) if m.group(1) else 7})
    recipe += [{"op": "join", "left": a, "right": b, "on": on, "as": "matched"},
               {"op": "time_overlap", "table": "matched", "point": f"{a}.{point}",
                "start": f"{b}.{spans[0]}", "end": f"{b}.{spans[1]}", "as": "clashes"}]
    return recipe


def compose_llm(text: str, root: Path) -> list[dict] | None:
    import anthropic
    from . import meter
    T = tables(root)
    schema = "\n".join(f"- {n}: columns {t['columns']}, e.g. {dict(list(t['rows'][0].items())[:5]) if t['rows'] else {}}"
                       for n, t in T.items())
    prompt = (f"{__doc__}\nProject tables:\n{schema}\n\nQuestion: {text}\n\n"
              "Reply with a JSON list of steps using only these building blocks and table names. "
              "Joined columns are named table.column. If the question cannot be answered with them, reply []")
    msg = anthropic.Anthropic().messages.create(model=os.getenv("PROCURA_MODEL", "claude-sonnet-4-5"), max_tokens=800,
                                                messages=[{"role": "user", "content": prompt}])
    meter.record(msg.usage, "compose")
    raw = msg.content[0].text
    recipe = json.loads(raw[raw.find("["): raw.rfind("]") + 1])
    if not recipe or any(s.get("op") not in OPS for s in recipe):
        return None
    return recipe


def compose(text: str, root: Path) -> list[dict] | None:
    if os.getenv("ANTHROPIC_API_KEY") and os.getenv("PROCURA_OFFLINE") != "1":
        try:
            return compose_llm(text, root)
        except Exception:
            pass
    return compose_offline(text, root)
