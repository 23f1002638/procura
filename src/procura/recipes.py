"""Safe recipes: Clerk of Works answers new questions by combining a few fixed building blocks
over the project's tables. Recipes are data (JSON), never code, so they are safe to run and save.

Building blocks:
  load(table)                         read a project table
  window(table, col, days)            keep rows dated from today to today+days
  filter(table, col, cmp, value)      keep rows where col eq|ne|contains|gt|lt|before|after value ("today" allowed)
  join(left, right, on | left_on+right_on)  rows that match between two tables
  compare(table, left, cmp, right)    keep rows where one column is gt|lt|eq|before|after another
  time_overlap(table, point, start, end)  keep rows where time `point` falls between `start` and `end`
  count(table, by)                    count rows per value of a column
  select(table, cols)                 keep only some columns
"""
from __future__ import annotations

import csv
import re
from datetime import date, timedelta
from pathlib import Path

OPS = {"load", "window", "filter", "join", "compare", "time_overlap", "count", "select"}
CMP_WORDS = {"eq": "is", "ne": "is not", "contains": "contains", "gt": "is more than", "lt": "is less than",
             "before": "is before", "after": "is after"}
ALIASES = {"delivery": "deliveries", "deliveries": "deliveries", "crane": "crane", "lift": "crane",
           "schedule": "schedule", "activity": "schedule", "activities": "schedule",
           "submittal": "submittals", "submittals": "submittals", "po": "pos", "pos": "pos",
           "purchase order": "pos", "purchase orders": "pos", "orders": "pos"}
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
        elif o == "join":
            on = s.get("on") or f"{s.get('left_on')} = {s.get('right_on')}"
            words.append(f"Match {s['left']} with {s['right']} where {on}")
        elif o == "filter": words.append(f"Keep {s['table']} where {s['col']} {CMP_WORDS.get(s['cmp'], s['cmp'])} {s['value']}")
        elif o == "compare": words.append(f"Keep rows where {s['left']} {CMP_WORDS.get(s['cmp'], s['cmp'])} {s['right']}")
        elif o == "count": words.append(f"Count {s['table']} by {s['by']}")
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
            lk, rk = s.get("left_on") or s.get("on"), s.get("right_on") or s.get("on")
            env[s.get("as", "joined")] = [
                {**{f"{s['left']}.{k}": v for k, v in a.items() if k != "_src"},
                 **{f"{s['right']}.{k}": v for k, v in b.items() if k != "_src"}, "_src": a["_src"] + b["_src"]}
                for a in L for b in R if a.get(lk) == b.get(rk)]
        elif o == "filter":
            val = today.isoformat() if str(s["value"]).lower() == "today" else s["value"]
            env[s.get("as", s["table"])] = [r for r in env[s["table"]] if _cmp(r.get(s["col"]), s["cmp"], val)]
        elif o == "compare":
            env[s.get("as", s["table"])] = [r for r in env[s["table"]] if _cmp(r.get(s["left"]), s["cmp"], r.get(s["right"]))]
        elif o == "count":
            groups: dict = {}
            for r in env[s["table"]]:
                g = groups.setdefault(r.get(s["by"]), {s["by"]: r.get(s["by"]), "count": 0, "_src": []})
                g["count"] += 1
                g["_src"] += r["_src"]
            env[s.get("as", s["table"])] = list(groups.values())
        elif o == "time_overlap":
            def mins(t): h, m = t.split(":"); return int(h) * 60 + int(m)
            env[s.get("as", s["table"])] = [r for r in env[s["table"]]
                                            if mins(r[s["start"]]) <= mins(r[s["point"]]) <= mins(r[s["end"]])]
        elif o == "select":
            env[s["table"]] = [{**{c: r.get(c) for c in s["cols"]}, "_src": r["_src"]} for r in env[s["table"]]]
    last = recipe[-1].get("as", recipe[-1].get("table"))
    return {"rows": env.get(last, []), "steps": describe(recipe)}


def _cmp(a, cmp: str, b) -> bool:
    if a is None or b is None:
        return False
    a, b = str(a), str(b)
    if cmp == "contains":
        return b.lower() in a.lower()
    if cmp in ("eq", "ne"):
        return (a.lower() == b.lower()) == (cmp == "eq")
    try:
        x, y = float(a.replace(",", "")), float(b.replace(",", ""))
    except ValueError:
        x, y = a, b          # ISO dates and times compare correctly as text
    return {"gt": x > y, "after": x > y, "lt": x < y, "before": x < y}.get(cmp, False)


def validate(recipe: list[dict], root: Path) -> list[str]:
    """Problems that would stop a recipe from running, in plain words."""
    T, errs, names = tables(root), [], set()
    if not recipe:
        return ["The recipe has no steps."]
    for i, s in enumerate(recipe, 1):
        o = s.get("op")
        if o not in OPS:
            errs.append(f"Step {i}: unknown building block '{o}'.")
        elif o == "load":
            if s.get("table") not in T:
                errs.append(f"Step {i}: there is no table called '{s.get('table')}'.")
            names.add(s.get("as", s.get("table")))
        else:
            for k in ("table", "left", "right"):
                if k in s and o != "compare" and s[k] not in names:
                    errs.append(f"Step {i}: '{s[k]}' hasn't been loaded yet.")
            names.add(s.get("as", s.get("table")))
    return errs


def _mentioned(text: str, T: dict) -> list[str]:
    t = text.lower()
    # "crane schedule", "delivery log": the qualifier names the table, the noun after it does not
    t = re.sub(r"\b(crane|delivery|deliveries|submittal|po)\s+(schedule|log|list|bookings?)\b", r"\1", t)
    found = []
    for word, name in ALIASES.items():
        if (m := re.search(rf"\b{word}\b", t)) and name in T:
            found.append((m.start(), name))
    hits = []
    for _, name in sorted(found):          # in the order the question mentions them
        if name not in hits:
            hits.append(name)
    return hits


def _link(ta: dict, tb: dict) -> tuple[str, str] | None:
    """Finds the column pair whose values actually match between two tables (e.g. pos.activity = schedule.id)."""
    best = None
    for ca in ta["columns"]:
        va = {r[ca] for r in ta["rows"]}
        for cb in tb["columns"]:
            vb = {r[cb] for r in tb["rows"]}
            hit = len(va & vb)
            if hit and not all(DATE.match(v or "") for v in va) and (best is None or hit > best[0]):
                best = (hit, ca, cb)
    return (best[1], best[2]) if best else None


def compose_offline(text: str, root: Path) -> list[dict] | None:
    """Offline drafting for common shapes: 'X clash with Y', 'X where col is value', 'X count by col'."""
    T = tables(root)
    names = _mentioned(text, T)
    if len(names) == 1:
        t = names[0]
        cols = T[t]["columns"]
        if m := re.search(r"\b(?:by|per|for each) (\w+)", text, re.I):
            if m.group(1) in cols:
                return [{"op": "load", "table": t}, {"op": "count", "table": t, "by": m.group(1)}]
        for c in cols:
            if m := re.search(rf"\b{c}\s+(?:is|=|equals)\s*['\"]?([\w -]+?)['\"]?(?:$|[?.,])", text, re.I):
                return [{"op": "load", "table": t}, {"op": "filter", "table": t, "col": c, "cmp": "eq", "value": m.group(1).strip()}]
        return None
    if len(names) == 2 and (m := re.search(r"\b(after|later than|before|earlier than)\b", text, re.I)):
        a, b = names
        link = _link(T[a], T[b])
        if link:
            lk, rk = link
            da = [c for c in T[a]["columns"] if DATE.match(T[a]["rows"][0].get(c, ""))]
            db = [c for c in T[b]["columns"] if DATE.match(T[b]["rows"][0].get(c, ""))]
            if da and db:
                def pick(cols, hint):
                    return next((c for c in cols if re.search(hint, c)), cols[0])
                left = pick(da, r"deliver|arriv|due")
                right = pick(db, r"start" if re.search(r"start|begin", text, re.I) else r"finish|end|due")
                cmp = "after" if m.group(1).lower() in ("after", "later than") else "before"
                return [{"op": "load", "table": a}, {"op": "load", "table": b},
                        {"op": "join", "left": a, "right": b, "left_on": lk, "right_on": rk, "as": "matched"},
                        {"op": "compare", "table": "matched", "left": f"{a}.{left}", "cmp": cmp, "right": f"{b}.{right}"}]
    if len(names) == 2 and re.search(r"\b(also have|that have|who have|which have|that also|who also|with an?)\b", text, re.I):
        a, b = names        # "A ... for vendors who also have a B": keep A rows that have a matching B row
        shared = [c for c in T[a]["columns"] if c in T[b]["columns"] and c not in ("id", "status")]
        key = next((c for c in shared if re.search(rf"\b{c}s?\b", text, re.I)), None)
        if not key and (link := _link(T[a], T[b])):
            key = link
        if key:
            lk, rk = key if isinstance(key, tuple) else (key, key)
            recipe = [{"op": "load", "table": a}, {"op": "load", "table": b}]
            if "status" in T[a]["columns"] and re.search(r"\b(open|outstanding|pending|not received)\b", text, re.I):
                recipe.append({"op": "filter", "table": a, "col": "status", "cmp": "ne", "value": "received"})
            recipe.append({"op": "join", "left": a, "right": b, "left_on": lk, "right_on": rk, "as": "matched"})
            return recipe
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
    from . import llm
    T = tables(root)
    schema = "\n".join(f"- {n}: columns {t['columns']}, e.g. {dict(list(t['rows'][0].items())[:5]) if t['rows'] else {}}"
                       for n, t in T.items())
    prompt = (f"{__doc__}\nProject tables:\n{schema}\n\nQuestion: {text}\n\n"
              'Reply with JSON only: {"steps": [ ...building block objects with an "op" key... ]}. '
              "Use only these building blocks and table names. Joined columns are named table.column. "
              'If the question cannot be answered with them, reply {"steps": []}')
    data = llm.parse_json(llm.complete(prompt, "compose", max_tokens=800))
    recipe = data.get("steps", []) if isinstance(data, dict) else data
    if not recipe or validate(recipe, root):
        return None
    return recipe


def compose(text: str, root: Path) -> list[dict] | None:
    """Rules first (fast, exact). The model is asked only for shapes the rules don't know."""
    r = compose_offline(text, root)
    if r:
        return r
    from . import llm
    if llm.available():
        try:
            return compose_llm(text, root)
        except Exception:
            return None
    return None
