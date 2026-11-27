"""The conductor: runs jobs step by step, saves state after each step,
asks for approval before irreversible actions, handles events over simulated
days, and resumes after a restart without repeating anything.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import planner
from .models import EvidenceState as ES, Finding, Result, Source
from .project import Project
from .registry import Registry
from .specialists import SPECIALISTS, Ctx
from .store import Store, now

MAX_ATTEMPTS = 3
NO_REPLY_DAYS = 3          # chase again if a vendor stays silent this long
RERUNNABLE = {"_track_replies"}   # waiting steps that re-check themselves every run


class Engine:
    def __init__(self, project_dir: str | Path, skills_dir: str | Path, db_path: str | Path,
                 outbox_path: str | Path | None = None):
        self.project = Project(project_dir)
        self.registry = Registry(skills_dir)
        self.store = Store(db_path)
        self.outbox = Path(outbox_path or Path(db_path).with_suffix(".outbox.jsonl"))
        self._fail_budget: dict[str, int] = {}   # injected tool failures from events
        self._failures_applied: set[str] = set()

    # ------------------------------------------------------------ jobs
    def start_job(self, text: str) -> dict:
        brief, steps = planner.plan(text, self.registry)
        jid = self.store.create_job(text, brief)
        for i, s in enumerate(steps):
            self.store.add_step(jid, i, s["skill"], s["goal"], s.get("inputs", {}))
        self.store.log("planner", "plan_made", {"steps": [s["skill"] for s in steps]}, jid)
        self.store.set_job(jid, status="awaiting_brief_confirmation")
        return self.status(jid)

    def confirm_brief(self, jid: str) -> dict:
        self.store.set_job(jid, status="running")
        self.store.log("human", "brief_confirmed", None, jid)
        return self.run(jid)

    def status(self, jid: str) -> dict:
        job = self.store.job(jid)
        steps = self.store.steps(jid)
        return {
            "job_id": jid, "status": job["status"], "brief": job["brief"], "sim_day": job["sim_day"],
            "steps": [{"seq": s["seq"], "skill": s["skill"], "goal": s["goal"], "status": s["status"],
                       "attempts": s["attempts"]} for s in steps],
            "pending_approvals": [{"action_id": a["id"], "kind": a["kind"], "payload": a["payload"]}
                                  for a in self.store.actions(jid, "pending_approval")],
            "open_conflicts": [c for c in self.store.conflicts(jid) if c["status"] == "open"],
        }

    # ------------------------------------------------------------ the loop
    def run(self, jid: str) -> dict:
        """Run every step that is not finished. Safe to call again after a restart."""
        job = self.store.job(jid)
        if job["status"] == "awaiting_brief_confirmation":
            return self.status(jid)
        self.project.overlays["submittal"] = self.store.record_overlay("submittal")
        self._handle_events(jid)
        self.project.overlays["submittal"] = self.store.record_overlay("submittal")
        state = {s["skill"]: s["result"] for s in self.store.steps(jid) if s["status"] == "done"}
        for s in self.store.steps(jid):
            if s["status"] == "waiting" and s["skill"] in RERUNNABLE:
                s = {**s, "status": "pending"}
            if s["status"] in ("done", "waiting", "blocked"):
                if s["status"] in ("waiting", "blocked"):
                    break           # later steps depend on this one
                continue
            ctx = Ctx(self.project, self.project.today(job["sim_day"]), jid, s["id"], state)
            res = self._run_step(ctx, s)
            if res is None:
                break               # failed for now; will retry next run
            res.job_id = jid
            status = self._after_step(jid, s, res)
            self.store.set_step(s["id"], status=status, result=res.model_dump(mode="json"))
            self.store.log(s["skill"], "step_finished", {"step": s["seq"], "status": status,
                                                         "confidence": res.confidence}, jid)
            if status != "done":
                break
            state[s["skill"]] = res.model_dump(mode="json")
        self._refresh_job_status(jid)
        return self.status(jid)

    def _run_step(self, ctx: Ctx, s: dict) -> Result | None:
        self.store.set_step(s["id"], status="running", attempts=s["attempts"] + 1)
        self.store.log("conductor", "call_specialist", {"skill": s["skill"], "inputs": s["inputs"]}, ctx.job_id)
        try:
            if self._fail_budget.get(s["skill"], 0) > 0:
                self._fail_budget[s["skill"]] -= 1
                raise RuntimeError(f"simulated tool failure in {s['skill']}")
            if s["skill"].startswith("_"):
                return getattr(self, s["skill"])(ctx, s["inputs"])
            return SPECIALISTS[s["skill"]](ctx, s["inputs"])
        except Exception as e:
            attempts = s["attempts"] + 1
            final = attempts >= MAX_ATTEMPTS
            self.store.set_step(s["id"], status="failed" if final else "pending")
            self.store.log("conductor", "step_error", {"skill": s["skill"], "error": str(e),
                                                       "attempt": attempts, "will_retry": not final}, ctx.job_id)
            if not final:
                return self._run_step(ctx, {**s, "attempts": attempts})
            return None

    def _after_step(self, jid: str, s: dict, res: Result) -> str:
        # Follow-up writer: every draft becomes an approval request (idempotent).
        if s["skill"] == "followup_writer":
            for d in res.data.get("drafts", []):
                self.store.propose_action(jid, s["id"], d["idem_key"], "send_email", "irreversible", d)
        if res.status == "blocked":
            return "blocked"
        if res.status == "waiting":
            return "waiting"
        if res.needs_human:
            return "waiting"
        return "done"

    def _refresh_job_status(self, jid: str):
        steps = self.store.steps(jid)
        pending = self.store.actions(jid, "pending_approval")
        waiting = [s for s in steps if s["status"] == "waiting"]
        if any(s["status"] == "blocked" for s in steps):
            st = "blocked"
        elif not pending and waiting and all(s["skill"] in RERUNNABLE for s in waiting):
            st = "waiting_on_replies"
        elif pending or waiting:
            st = "waiting_on_human"
        elif any(s["status"] == "failed" for s in steps):
            st = "failed"
        elif all(s["status"] == "done" for s in steps):
            st = "done"
        else:
            st = "running"
        self.store.set_job(jid, status=st)

    # ------------------------------------------------------------ internal steps
    def _verify_award(self, ctx: Ctx, inputs: dict) -> Result:
        """Cross-check specialists. Disagreements become conflicts, never averages."""
        ranking = (ctx.state.get("bid_compare") or {}).get("data", {}).get("ranking", [])
        matrix = (ctx.state.get("spec_compliance") or {}).get("data", {}).get("matrix", {})
        sched = (ctx.state.get("schedule_check") or {}).get("data", {})
        if not ranking or not matrix:
            return Result(step="_verify_award", status="needs_human", confidence=0.0,
                          findings=[Finding(text="Missing specialist results; cannot verify", state=ES.MISSING)]).finalize()
        findings, eligible = [], []
        for r in ranking:
            v = r["vendor"]
            ok_spec = matrix.get(v, {}).get("passes_mandatory", False)
            ok_time = sched.get(v, {}).get("on_time", False)
            ok_budget = r["within_budget"]
            ok_math = r.get("arithmetic_ok", True)
            if r["rank"] == 1 and not (ok_spec and ok_time and ok_budget and ok_math):
                why = [x for x, ok in (("fails a mandatory spec item", ok_spec), ("arrives late", ok_time),
                                       ("over budget", ok_budget), ("has a quote total that doesn't add up", ok_math)) if not ok]
                cid = self.store.open_conflict(ctx.job_id, f"Cheapest bid {v} {' and '.join(why)}",
                                               {"vendor": v, "bid_rank": 1, "spec_ok": ok_spec, "on_time": ok_time})
                findings.append(Finding(text=f"Conflict {cid}: bid comparison ranks {v} first, but it {' and '.join(why)}",
                                        state=ES.CONTRADICTED, severity="high",
                                        sources=[Source(type="bid", ref=r["file"])]))
            if ok_spec and ok_time and ok_budget and ok_math:
                eligible.append(r)
        if not eligible:
            return Result(step="_verify_award", status="blocked", confidence=0.9, findings=findings,
                          needs_human=True, next_action="No vendor passes spec, schedule and budget. Re-bid or relax a constraint.")
        pick = eligible[0]
        findings.append(Finding(text=f"Recommend {pick['vendor']}: lowest true cost (${pick['true_total_usd']:,}) "
                                     f"that passes every mandatory spec item, arrives on time and has a quote that adds up",
                                sources=[Source(type="bid", ref=pick["file"])]))
        return Result(step="_verify_award", confidence=0.85, findings=findings,
                      data={"recommended": pick, "eligible": [e["vendor"] for e in eligible]})

    def _propose_award(self, ctx: Ctx, inputs: dict) -> Result:
        rec = (ctx.state.get("_verify_award") or {}).get("data", {}).get("recommended")
        if not rec:
            return Result(step="_propose_award", status="blocked", needs_human=True, confidence=0.0)
        payload = {"vendor": rec["vendor"], "package": inputs.get("package"), "amount_usd": rec["true_total_usd"],
                   "source": rec["file"]}
        aid, _ = self.store.propose_action(ctx.job_id, ctx.step_id, f"po:{ctx.job_id}:{inputs.get('package')}",
                                           "issue_purchase_order", "irreversible", payload)
        return Result(step="_propose_award", confidence=0.9, data={"action_id": aid, **payload},
                      next_action=f"Approve purchase order {aid} for {rec['vendor']}")

    def _missing_skill(self, ctx: Ctx, inputs: dict) -> Result:
        return Result(step="_missing_skill", status="needs_human", confidence=0.0,
                      findings=[Finding(text="I don't have a skill for this job yet. Closest skills: "
                                             + (", ".join(inputs.get("closest") or []) or "none"), state=ES.MISSING)],
                      next_action="Add a skill to the registry, or tell me how to break this job down").finalize()

    # ------------------------------------------------------------ replies
    _PROMISE = re.compile(r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday|tomorrow|next week|"
                          r"\d{4}-\d{2}-\d{2}|by end of)\b", re.I)
    _SENT = re.compile(r"\b(attached|enclosed|please find|uploaded|sent)\b", re.I)

    @classmethod
    def classify_reply(cls, body: str) -> tuple[str, str]:
        """received | promised | replied. Negations like 'not attached' never count as received."""
        if re.search(r"\b(not|n't|without|forgot|missing)\b[^.]{0,25}\b(attached|enclosed|sent|uploaded)\b", body, re.I):
            sent = None
        else:
            sent = cls._SENT.search(body)
        if sent:
            return "received", "Vendor says the submittal is attached"
        if m := cls._PROMISE.search(body):
            return "promised", f"Vendor promised it: '{m.group(0)}'"
        return "replied", "Vendor replied without the submittal or a date"

    def _apply_reply(self, jid: str, e: dict, day: int):
        p = e["payload"]
        subs = {s["id"]: s for s in self.project.submittals()}
        sid = p.get("submittal")
        if not sid or sid not in subs:  # fall back to matching the sender
            hits = [s["id"] for s in subs.values() if s["vendor_email"] == p.get("from") and s["status"] != "received"]
            sid = hits[0] if len(hits) == 1 else None
        if not sid:
            self.store.log("procura", "reply_unmatched", {"event": e["id"], "from": p.get("from")}, jid)
            return
        status, note = self.classify_reply(p.get("body", ""))
        body = p.get("body", "")
        src = f"email event {e['id']} from {p.get('from')}"
        self.store.update_record("submittal", sid, "status", status, src, day, jid)
        self.store.update_record("submittal", sid, "last_reply", body[:200], src, day, jid)
        self.store.update_record("submittal", sid, "last_reply_day", day, src, day, jid)
        self.store.log("procura", "reply_classified", {"submittal": sid, "status": status, "note": note}, jid)

    def _track_replies(self, ctx: Ctx, inputs: dict) -> Result:
        """Keeps the chase job open until every chased submittal arrives; chases again once if a vendor stays silent."""
        jid = ctx.job_id
        day = self.store.job(jid)["sim_day"]
        sent = [a for a in self.store.actions(jid, "executed") if a["kind"] == "send_email"]
        pending = self.store.actions(jid, "pending_approval")
        if not sent:
            return Result(step="_track_replies", status="waiting", confidence=1.0,
                          next_action="Waiting for the chase emails to be approved" if pending else None)
        subs = {s["id"]: s for s in self.project.submittals()}
        findings, open_items = [], []
        chased = sorted({a["payload"]["source"]["row"] for a in sent if a["payload"].get("source")})
        for sid in chased:
            s = subs[sid]
            first = min(a["executed_day"] or 0 for a in sent if a["payload"]["source"]["row"] == sid)
            srcs = [Source(type="submittal_log", ref="submittals.csv (live)", row=sid)]
            if s.get("last_reply"):
                srcs.append(Source(type="email", ref=f"reply on day {s.get('last_reply_day')}", quote=s["last_reply"]))
            if s["status"] == "received":
                findings.append(Finding(text=f"{sid} received", sources=srcs))
                continue
            open_items.append(sid)
            if s["status"] == "promised":
                findings.append(Finding(text=f"{sid}: vendor promised a date; watching", state=ES.PARTIAL, sources=srcs))
                continue
            silent_days = day - first
            if silent_days >= NO_REPLY_DAYS:
                draft = {"idem_key": f"chase2:{sid}", "to": s["vendor_email"],
                         "subject": f"Second reminder: overdue submittal {sid}: {s['item']}",
                         "body": (f"Hello,\n\nWe have not heard back about {s['item']} ({sid}), now "
                                  f"{(ctx.today - __import__('datetime').date.fromisoformat(s['due_date'])).days} days late. "
                                  "Please reply today with the submittal or a firm date. If we don't hear back, "
                                  "the project manager will call you.\n\nThanks,\nProject Alpha team"),
                         "source": {"type": "submittal_log", "ref": "submittals.csv", "row": sid}}
                _, created = self.store.propose_action(jid, ctx.step_id, draft["idem_key"], "send_email",
                                                       "irreversible", draft)
                findings.append(Finding(text=f"{sid}: no reply for {silent_days} days"
                                             + ("; second reminder drafted for approval" if created else "; second reminder already sent or pending"),
                                        state=ES.MISSING, severity="high", sources=srcs))
            else:
                findings.append(Finding(text=f"{sid}: chased on day {first}, no reply yet", state=ES.PARTIAL, sources=srcs))
        done = not open_items
        return Result(step="_track_replies", status="ok" if done else "waiting", confidence=0.9, findings=findings,
                      data={"chased": chased, "still_open": open_items},
                      next_action=None if done else f"Waiting on {', '.join(open_items)}")

    # ------------------------------------------------------------ approvals
    def approve(self, aid: str, approver: str = "pm", approve: bool = True) -> dict:
        a = self.store.action(aid)
        if not a:
            raise KeyError(aid)
        if a["status"] != "pending_approval":
            self.store.log("procura", "approval_ignored", {"action_id": aid, "status": a["status"]}, a["job_id"])
            return a
        self.store.set_action(aid, status="approved" if approve else "rejected", approved_by=approver)
        self.store.log("human", "approved" if approve else "rejected", {"action_id": aid, "by": approver}, a["job_id"])
        if approve:
            self._execute(aid)
        self.run(a["job_id"])
        return self.store.action(aid)

    def _execute(self, aid: str):
        """Executes an approved action exactly once."""
        a = self.store.action(aid)
        if a["status"] != "approved" or a["executed_at"]:
            return
        with open(self.outbox, "a") as f:
            f.write(json.dumps({"action_id": aid, "kind": a["kind"], "payload": a["payload"], "at": now()}) + "\n")
        day = (self.store.job(a["job_id"]) or {}).get("sim_day", 0)
        self.store.set_action(aid, status="executed", executed_at=now())
        self.store.db.execute("UPDATE actions SET executed_day=? WHERE id=?", (day, aid))
        self.store.db.commit()
        if a["kind"] == "send_email" and a["payload"].get("source", {}).get("row"):
            sid = a["payload"]["source"]["row"]
            self.store.update_record("submittal", sid, "last_chased_day", day, f"action {aid}", day, a["job_id"])
        self.store.log("procura", "action_executed", {"action_id": aid, "kind": a["kind"]}, a["job_id"])

    # ------------------------------------------------------------ events / days
    def send_event(self, kind: str, payload: dict, job_id: str | None = None) -> str:
        return self.store.add_event(kind, payload, job_id)

    def _handle_events(self, jid: str):
        job = self.store.job(jid)
        skills = {s["skill"] for s in self.store.steps(jid)}
        for e in self.store.pending_events(jid):
            k, p = e["kind"], e["payload"]
            if k == "reply_received" and "_track_replies" in skills:
                self._apply_reply(jid, e, job["sim_day"])
                for s in self.store.steps(jid):
                    if s["skill"] == "_track_replies" and s["status"] == "done":
                        self.store.set_step(s["id"], status="pending")
            if k == "tool_failure" and e["id"] not in self._failures_applied:
                self._failures_applied.add(e["id"])
                self._fail_budget[p["skill"]] = self._fail_budget.get(p["skill"], 0) + int(p.get("times", 1))
            elif k in ("date_slipped", "reply_received", "new_document"):
                # Re-run only the checks this event affects.
                for s in self.store.steps(jid):
                    if s["skill"] == "schedule_check" and s["status"] == "done":
                        self.store.set_step(s["id"], status="pending")
                        self.store.log("conductor", "rerun_after_event", {"skill": s["skill"], "event": k}, jid)
            self.store.mark_event(e["id"], jid)

    def advance_day(self) -> dict:
        """Move every job forward one simulated day and replay that day's scripted events."""
        jobs = [j for j in self.store.jobs() if j["status"] not in ("done", "awaiting_brief_confirmation")]
        day = (max((j["sim_day"] for j in self.store.jobs()), default=0)) + 1
        for ev in self.project.events_script():
            if ev["day"] == day:
                self.send_event(ev["kind"], ev["payload"])
        for j in jobs:
            self.store.set_job(j["id"], sim_day=day)
            self.run(j["id"])
        return {"sim_day": day, "jobs": [self.status(j["id"]) for j in jobs]}
