"""Clerk of Works job workspace: a small JSON API + one static page (Bootstrap 5).

Run:  procura ui        -> http://localhost:8501
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .config import ROOT
from .engine import Engine
from .report import daily_report

STATIC = Path(__file__).with_name("static")
DEMO_JOBS = [
    {"id": "A", "title": "Chase late submittals", "tag": "Any job · 1.1",
     "text": "Chase every submittal more than a week late, update the log as vendors reply, "
             "and tell me which ones put the schedule at risk"},
    {"id": "B", "title": "Order the switchgear", "tag": "Conductor · 1.2",
     "text": "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget"},
    {"id": "C", "title": "Crane clash", "tag": "Never built for",
     "text": "Which deliveries next week clash with the crane schedule?"},
    {"id": "D", "title": "Open submittals with a PO", "tag": "Answered from the tables",
     "text": "Which submittals are still open for vendors who also have a purchase order?"},
]


class _State:
    def __init__(self):
        self.db = os.getenv("PROCURA_DB") or str(ROOT / f"ui-{int(time.time())}.db")
        self.engine = self._new()

    def _new(self) -> Engine:
        return Engine(ROOT / "data" / "project_alpha", ROOT / "skills", self.db)

    def restart(self):
        self.engine.store.log("system", "agent_restarted", {"note": "new process, same database"})
        self.engine = self._new()

    def reset(self):
        # a fresh database next to the current one, so PROCURA_DB=/data/x.db keeps resets on that volume
        self.db = str(Path(self.db).resolve().parent / f"ui-{int(time.time() * 1000)}.db")
        self.engine = self._new()


S = _State()
app = FastAPI(title="Clerk of Works")
_api_lock = asyncio.Lock()


@app.middleware("http")
async def _one_write_at_a_time(request, call_next):
    """The engine and its SQLite store are shared by every request. FastAPI runs sync
    endpoints on a thread pool, so two clicks at once could interleave half-finished
    writes (or approve the same action twice). Serialise API calls; static files skip the lock."""
    if not request.url.path.startswith("/api"):
        return await call_next(request)
    async with _api_lock:
        return await call_next(request)


app.mount("/static", StaticFiles(directory=STATIC), name="static")


def day() -> int:
    return max([j["sim_day"] for j in S.engine.store.jobs()] or [0])


def job_view(jid: str) -> dict:
    e = S.engine
    st = e.status(jid)
    if not st:
        raise HTTPException(404)
    errs = [json.loads(l["detail"])["skill"] for l in e.store.ledger(jid) if l["kind"] == "step_error"]
    steps = []
    for s in e.store.steps(jid):
        steps.append({**{k: s[k] for k in ("id", "seq", "skill", "goal", "status")},
                      "recovered": errs.count(s["skill"]), "result": s["result"]})
    job = e.store.job(jid)
    actions = [{"id": a["id"], "kind": a["kind"], "status": a["status"], "payload": a["payload"],
                "escalated_to": a.get("escalated_to"), "created_day": a.get("created_day")}
               for a in e.store.actions(jid)]
    return {**st, "text": job["text"], "steps": steps, "actions": actions, "decisions": e.store.decisions(jid),
            "plan_versions": e.store.plan_versions(jid),
            "conflicts": e.store.conflicts(jid)}


def _need(jid: str):
    if not S.engine.store.job(jid):
        raise HTTPException(404, "no such job")


@app.get("/")
def landing():
    return FileResponse(STATIC / "landing.html")


@app.get("/app")
def workspace():
    return FileResponse(STATIC / "index.html")


@app.get("/api/state")
def state():
    e = S.engine
    d = day()
    jobs = []
    for j in e.store.jobs():
        st = e.status(j["id"])
        jobs.append({"id": j["id"], "text": j["text"], "status": j["status"], "sim_day": j["sim_day"],
                     "steps_done": sum(s["status"] == "done" for s in st["steps"]), "steps": len(st["steps"]),
                     "approvals": len(st["pending_approvals"]),
                     "conflicts": len([c for c in st["open_conflicts"] if c["id"] not in
                                       {(a.get("payload") or {}).get("conflict_id") for a in st["pending_approvals"]}])})
    pending = [{"id": a["id"], "job_id": a["job_id"], "kind": a["kind"], "payload": a["payload"],
                "escalated_to": a.get("escalated_to"), "created_day": a.get("created_day")}
               for a in e.store.actions(status="pending_approval")]
    history = [{"id": a["id"], "kind": a["kind"], "status": a["status"], "payload": a["payload"],
                "by": a["approved_by"]} for a in e.store.actions() if a["status"] in ("executed", "rejected")]
    from . import llm
    from . import policy
    from .insights import groups
    rreq = [{"kind": k, "label": policy.RULES[k]["label"], **v} for k, v in policy.requests(e.store).items()]
    return {"rule_requests": rreq, "unanswered": sum(g["count"] for g in groups(e.store)),
            "ai": {"provider": llm.provider(), "model": llm.model_name()}, "approvers": e.store.get_setting("approvers", {}), "project": e.project.meta["name"], "day": d, "date": e.project.today(d).isoformat(),
            "jobs": jobs, "pending": pending, "history": history[-8:], "demo_jobs": DEMO_JOBS}


@app.get("/api/jobs/{jid}")
def get_job(jid: str):
    return job_view(jid)


class NewJob(BaseModel):
    text: str


@app.post("/api/jobs")
def new_job(body: NewJob):
    if not body.text.strip():
        raise HTTPException(400, "empty job")
    return S.engine.start_job(body.text.strip())


@app.post("/api/jobs/{jid}/confirm")
def confirm(jid: str):
    _need(jid)
    S.engine.confirm_brief(jid)
    return job_view(jid)


@app.post("/api/jobs/{jid}/cancel")
def cancel(jid: str):
    _need(jid)
    S.engine.cancel_job(jid)
    return job_view(jid)


class Decision(BaseModel):
    approve: bool


@app.post("/api/actions/{aid}")
def decide(aid: str, body: Decision):
    if not S.engine.store.action(aid):
        raise HTTPException(404, "no such action")
    return S.engine.approve(aid, "pm (WhatsApp)", body.approve)


@app.post("/api/day")
def next_day():
    return {"day": S.engine.advance_day()["sim_day"]}


@app.post("/api/restart")
def restart():
    S.restart()
    return {"ok": True}


@app.post("/api/reset")
def reset():
    S.reset()
    return {"ok": True}


@app.get("/api/jobs/{jid}/ledger")
def job_ledger(jid: str):
    return S.engine.store.ledger(jid)


@app.get("/api/skills")
def skills():
    return [sk.model_dump() for sk in S.engine.registry.skills.values()]


@app.get("/api/documents")
def documents():
    root = S.engine.project.root
    out = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and p.suffix.lower() in (".pdf", ".csv", ".json") and "extracted" not in p.parts:
            rel = p.relative_to(root).as_posix()
            kind = "Spec" if "spec" in p.name.lower() else "Quote" if "quote" in p.name.lower() else \
                   "Log" if p.suffix == ".csv" else "Data"
            out.append({"path": rel, "name": p.name, "kind": kind, "type": p.suffix[1:].upper(), "bytes": p.stat().st_size})
    return out


@app.get("/docs/{path:path}")
def doc(path: str):
    root = S.engine.project.root.resolve()
    f = (root / path).resolve()
    if root not in f.parents or not f.is_file():
        raise HTTPException(404)
    return FileResponse(f)


class WhatIf(BaseModel):
    required_on_site: str | None = None
    budget_usd: int | None = None
    exclude_vendors: list[str] | None = None


@app.post("/api/jobs/{jid}/whatif")
def whatif(jid: str, body: WhatIf):
    _need(jid)
    from .whatif import simulate
    S.engine.store.log("human", "whatif_run", body.model_dump(exclude_none=True), jid)
    return simulate(S.engine, jid, body.model_dump(exclude_none=True))


@app.get("/api/jobs/{jid}/decisions")
def decisions(jid: str):
    return S.engine.store.decisions(jid)


@app.get("/api/jobs/{jid}/state")
def job_state(jid: str, download: bool = False):
    _need(jid)
    from fastapi.responses import JSONResponse
    st = S.engine.state(jid)
    headers = {"Content-Disposition": f'attachment; filename="{jid}-state.json"'} if download else None
    return JSONResponse(st, headers=headers)


@app.get("/api/tables")
def get_tables():
    from .recipes import tables
    return [{"name": n, "file": t["file"], "columns": t["columns"], "rows": len(t["rows"]),
             "sample": t["rows"][0] if t["rows"] else {}} for n, t in tables(S.engine.project.root).items()]


class Draft(BaseModel):
    text: str


@app.post("/api/skills/draft")
def draft_skill(body: Draft):
    from .recipes import compose, describe
    r = compose(body.text, S.engine.project.root)
    if not r:
        return {"recipe": None, "note": "I couldn't draft this one automatically. Build it step by step below"
                + ("." if os.getenv("ANTHROPIC_API_KEY") else ", or add an API key so Claude can draft it.")}
    return {"recipe": r, "steps": describe(r)}


class Recipe(BaseModel):
    recipe: list[dict]


@app.post("/api/skills/preview")
def preview_skill(body: Recipe):
    from .recipes import run, validate
    errs = validate(body.recipe, S.engine.project.root)
    if errs:
        return {"ok": False, "errors": errs}
    try:
        out = run(body.recipe, S.engine.project.root, S.engine.project.today(day()))
    except Exception as ex:
        return {"ok": False, "errors": [f"{ex.__class__.__name__}: {ex}"]}
    return {"ok": True, "steps": out["steps"], "count": len(out["rows"]), "rows": out["rows"][:50]}


class NewSkill(BaseModel):
    name: str
    title: str
    description: str = ""
    keywords: list[str] = []
    recipe: list[dict]


@app.post("/api/skills")
def create_skill(body: NewSkill):
    try:
        return S.engine.save_skill(body.model_dump(), created_by="pm")
    except ValueError as ex:
        raise HTTPException(400, str(ex)) from ex


@app.get("/api/policies")
def get_policies():
    from . import policy
    return policy.describe(S.engine.store)


class Mode(BaseModel):
    mode: str


@app.put("/api/policies/{kind}")
def put_policy(kind: str, body: Mode):
    """Ask → instant. Automatic → only a request; a second person must approve it."""
    from . import policy
    try:
        if body.mode == "auto":
            policy.request_auto(S.engine.store, kind, "PM", day())
        else:
            policy.set_ask(S.engine.store, kind)
    except ValueError as ex:
        raise HTTPException(400, str(ex)) from ex
    return policy.describe(S.engine.store)


class RuleDecision(BaseModel):
    approve: bool
    approver: str = "Deputy PM"


@app.post("/api/policies/{kind}/decide")
def decide_policy(kind: str, body: RuleDecision):
    from . import policy
    try:
        policy.decide_request(S.engine.store, kind, body.approver, body.approve)
    except ValueError as ex:
        raise HTTPException(400, str(ex)) from ex
    return policy.describe(S.engine.store)


@app.get("/api/insights")
def insights():
    from .insights import groups
    return groups(S.engine.store)


@app.get("/api/report")
def report():
    return daily_report(S.engine)


@app.get("/api/ledger")
def ledger():
    return S.engine.store.ledger()[-300:]


def main(port: int = 8501):
    import uvicorn
    import webbrowser
    webbrowser.open(f"http://localhost:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
