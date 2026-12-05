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
RFI_TIMEOUT_DAYS = 3       # stop holding an order for an unanswered clarification request after this long
RERUNNABLE = {"_track_replies", "_propose_award", "_watch_delivery"}   # waiting steps that re-check themselves every run
ESCALATE_AFTER_DAYS = 1    # pending approvals go to the backup approver after this long when the PM is on leave
REMIND_AFTER_DAYS = 2      # remind the approver about anything waiting this long
PROCUREMENT_STEPS = ("bid_compare", "spec_compliance", "schedule_check", "_verify_award", "_clarify", "_propose_award")


class Engine:
    def __init__(self, project_dir: str | Path, skills_dir: str | Path, db_path: str | Path,
                 outbox_path: str | Path | None = None):
        self.project = Project(project_dir)
        self.learned_dir = Path(str(db_path) + ".skills")      # learned skills live with this run's database
        self.registry = Registry(skills_dir, self.learned_dir)
        self.store = Store(db_path)
        self.outbox = Path(outbox_path or Path(db_path).with_suffix(".outbox.jsonl"))
        self._fail_budget: dict[str, int] = {}   # injected tool failures from events
        self._failures_applied: set[str] = set()
        self._cause: str | None = None

    # ------------------------------------------------------------ jobs
    def start_job(self, text: str) -> dict:
        brief, steps = planner.plan(text, self.registry, self.project.root)
        jid = self.store.create_job(text, brief)
        for i, s in enumerate(steps):
            self.store.add_step(jid, i, s["skill"], s["goal"], s.get("inputs", {}))
        self.store.log("planner", "plan_made", {"steps": [s["skill"] for s in steps]}, jid)
        self.store.snapshot_plan(jid, "Initial plan")
        self.store.set_job(jid, status="awaiting_brief_confirmation")
        if [s["skill"] for s in steps] == ["_missing_skill"]:
            self._note_unanswered(jid, text, "no skill covers it")
        return self.status(jid)

    def _note_unanswered(self, jid: str, text: str, why: str):
        """Feedback mining: remember what people asked that I couldn't do, so it can become a skill."""
        from .insights import note
        note(self.store, text, why, jid, self.store.job(jid)["sim_day"])

    def cancel_job(self, jid: str, reason: str = "The plan wasn't right") -> dict:
        if self.store.job(jid)["status"] != "awaiting_brief_confirmation":
            return self.status(jid)
        self.store.set_job(jid, status="cancelled")
        for a in self.store.actions(jid, "pending_approval"):
            self.store.set_action(a["id"], status="superseded")
        self.store.log("human", "job_cancelled", {"reason": reason}, jid)
        if [s["skill"] for s in self.store.steps(jid)] != ["_missing_skill"]:
            self._note_unanswered(jid, self.store.job(jid)["text"], "you said my plan wasn't right")
        return self.status(jid)

    def confirm_brief(self, jid: str) -> dict:
        if self.store.job(jid)["status"] != "awaiting_brief_confirmation":
            return self.status(jid)
        self.store.set_job(jid, status="running")
        self.store.log("human", "brief_confirmed", None, jid)
        return self.run(jid)

    def status(self, jid: str) -> dict:
        job = self.store.job(jid)
        if not job:
            return None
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
        if job["status"] in ("awaiting_brief_confirmation", "cancelled"):
            return self.status(jid)
        self._refresh_overlays()
        self._handle_events(jid)
        self._refresh_overlays()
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

    def _propose(self, jid, step_id, idem_key, kind, action_class, payload):
        """Creates an action (idempotent), then applies the PM's approval rules."""
        from . import policy
        aid, created = self.store.propose_action(jid, step_id, idem_key, kind, action_class, payload)
        if created and action_class == "irreversible" and policy.get(self.store).get(kind) == "auto":
            label = policy.RULES[kind]["label"]
            self.store.set_action(aid, status="approved", approved_by=f"rule: {label} = automatic")
            self.store.log("procura", "auto_approved", {"action_id": aid, "kind": kind, "rule": label}, jid)
            self._execute(aid)
        return aid, created

    def save_skill(self, spec: dict, job_id: str | None = None, created_by: str | None = None) -> dict:
        """Writes a recipe skill to the registry after checking it runs."""
        import yaml
        from .recipes import validate, run
        errs = validate(spec["recipe"], self.project.root)
        if errs:
            raise ValueError("; ".join(errs))
        run(spec["recipe"], self.project.root, self.project.today(0))
        name = re.sub(r"[^a-z0-9_]+", "_", spec["name"].lower()).strip("_")[:60] or "skill"
        out = {"name": name, "title": spec["title"], "description": spec.get("description", ""),
               "keywords": [k.lower() for k in spec.get("keywords", []) if k][:10], "recipe": spec["recipe"],
               "inputs": {}, "outputs": "rows that match, each with its source table rows", "action_class": "read"}
        if spec.get("learned_from"):
            out["learned_from"] = spec["learned_from"]
        if created_by:
            out["created_by"] = created_by
        self.learned_dir.mkdir(parents=True, exist_ok=True)
        (self.learned_dir / f"{name}.yaml").write_text(yaml.safe_dump(out, sort_keys=False))
        self.registry = Registry(self.registry.folder, self.learned_dir)
        self.store.log(created_by or "procura", "skill_learned" if not created_by else "skill_created",
                       {"name": name, "title": spec["title"]}, job_id)
        return out

    def state(self, jid: str) -> dict:
        """Everything Clerk of Works needs to resume this job after a restart, as one document."""
        job = self.store.job(jid)
        last = self.store.ledger(jid)
        return {
            "job": {k: job[k] for k in ("id", "text", "status", "sim_day", "created_at")}, "brief": job["brief"],
            "plan_versions": self.store.plan_versions(jid),
            "steps": [{"seq": s["seq"], "skill": s["skill"], "status": s["status"], "attempts": s["attempts"],
                       "confidence": (s["result"] or {}).get("confidence"),
                       "findings": len((s["result"] or {}).get("findings", []))} for s in self.store.steps(jid)],
            "actions": [{k: a[k] for k in ("id", "kind", "status", "idem_key", "approved_by", "escalated_to", "created_day",
                                           "executed_day")} for a in self.store.actions(jid)],
            "decisions": [{k: d[k] for k in ("version", "day", "vendor", "amount_usd", "cause")} for d in self.store.decisions(jid)],
            "open_conflicts": [c["summary"] for c in self.store.conflicts(jid) if c["status"] == "open"],
            "records": {t: self.store.record_overlay(t) for t in ("submittal", "bid_amendment", "rfi", "document", "delivery")},
            "approval_rules": __import__("procura.policy", fromlist=["get"]).get(self.store),
            "approvers": self.store.get_setting("approvers", {}),
            "ledger": {"entries": len(last), "last": last[-1]["kind"] if last else None},
            "resume": "On restart, Clerk of Works reloads this state, skips finished steps and checks each action's idempotency key "
                      "before doing anything, so nothing is repeated.",
        }

    def add_step(self, jid: str, skill: str, goal: str, inputs: dict, reason: str) -> str | None:
        """Grows the plan while the job runs (e.g. watch the delivery once the order is approved)."""
        steps = self.store.steps(jid)
        if any(s["skill"] == skill for s in steps):
            return None
        sid = self.store.add_step(jid, max(s["seq"] for s in steps) + 1, skill, goal, inputs)
        self.store.snapshot_plan(jid, reason)
        return sid

    def _refresh_overlays(self):
        self.project.overlays["submittal"] = self.store.record_overlay("submittal")
        self.project.overlays["bid_amendment"] = self.store.record_overlay("bid_amendment")
        self.project.overlays["document"] = self.store.record_overlay("document")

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
                self._propose(jid, s["id"], d["idem_key"], "send_email", "irreversible", d)
        if res.status == "blocked":
            return "blocked"
        if res.status == "waiting":
            return "waiting"
        if res.needs_human:
            return "waiting"
        return "done"

    def _refresh_job_status(self, jid: str):
        if self.store.job(jid)["status"] == "cancelled":
            return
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
        """Cross-check specialists. Disagreements become conflicts, never averages. Each new decision is versioned."""
        from .decide import decide
        ranking = (ctx.state.get("bid_compare") or {}).get("data", {}).get("ranking", [])
        matrix = (ctx.state.get("spec_compliance") or {}).get("data", {}).get("matrix", {})
        sched = (ctx.state.get("schedule_check") or {}).get("data", {})
        if not ranking or not matrix:
            return Result(step="_verify_award", status="needs_human", confidence=0.0,
                          findings=[Finding(text="Missing specialist results; cannot verify", state=ES.MISSING)]).finalize()
        d = decide(ranking, matrix, sched)
        findings, keep = [], set()
        top = ranking[0]
        why = d["vendors"][top["vendor"]]["why_not"]
        if why:
            summary = f"Cheapest bid {top['vendor']} {' and '.join(why)}"
            keep.add(summary)
            cid = self.store.open_conflict(ctx.job_id, summary, {"vendor": top["vendor"], "why": why})
            findings.append(Finding(text=f"Conflict {cid}: bid comparison ranks {top['vendor']} first, but it {' and '.join(why)}",
                                    state=ES.CONTRADICTED, severity="high", sources=[Source(type="bid", ref=top["file"])]))
        self.store.resolve_conflicts(ctx.job_id, keep, "No longer true after new evidence")
        day = self.store.job(ctx.job_id)["sim_day"]
        cause = self._cause or "Initial analysis of the bids, spec and schedule"
        pick = d["pick"]
        if not pick:
            self.store.add_decision(ctx.job_id, None, None, "No vendor passes spec, schedule, budget and arithmetic",
                                    cause, [], day)
            return Result(step="_verify_award", status="blocked", confidence=0.9, findings=findings, needs_human=True,
                          data={"decision": d},
                          next_action="No vendor passes spec, schedule and budget. Re-bid or relax a constraint.")
        reason = (f"Lowest true cost (${pick['true_total_usd']:,}) that passes every mandatory spec item, "
                  f"arrives on time and has a quote that adds up")
        evidence = [{"type": "bid", "ref": pick["file"]}] + ([{"type": "email", "ref": cause}] if self._cause else [])
        self.store.add_decision(ctx.job_id, pick["vendor"], pick["true_total_usd"], reason, cause, evidence, day)
        findings.append(Finding(text=f"Recommend {pick['vendor']}: {reason[0].lower()}{reason[1:]}",
                                sources=[Source(type="bid", ref=pick["file"])]))
        return Result(step="_verify_award", confidence=0.85, findings=findings,
                      data={"recommended": pick, "eligible": d["eligible"], "decision": d})

    def _clarify(self, ctx: Ctx, inputs: dict) -> Result:
        """Before ordering, ask cheaper vendors that only fail on spec whether they can comply (an RFI)."""
        d = (ctx.state.get("_verify_award") or {}).get("data", {}).get("decision")
        if not d:
            return Result(step="_clarify", confidence=1.0)
        pick = d["pick"]
        limit = pick["true_total_usd"] if pick else float("inf")
        findings, sent = [], []
        for v, info in d["vendors"].items():
            only_spec = info["why_not"] == ["fails a mandatory spec item"]
            if not (only_spec and info["true_total_usd"] < limit and info["failing_items"]):
                continue
            asks = "\n".join(f"- {x['text']} (clause {x['clause']}): your quote shows {x['offered'] if x['offered'] is not None else 'nothing'}"
                             for x in info["failing_items"])
            slug = v.split(" (")[0].lower().replace(" ", "")
            draft = {"idem_key": f"rfi:{ctx.job_id}:{v}:{','.join(x['req'] for x in info['failing_items'])}",
                     "to": f"sales@{slug}-sample.test", "vendor": v,
                     "subject": f"RFI: can your switchgear quote meet the spec?",
                     "body": (f"Hello,\n\nYour quote ({info['file']}) is our lowest price, but it does not meet these "
                              f"mandatory requirements:\n{asks}\n\nCan you offer a compliant option? If so, please "
                              "confirm the rating and any price or delivery change.\n\nThanks,\nProject Alpha team"),
                     "source": {"type": "bid", "ref": info["file"]}}
            aid, created = self._propose(ctx.job_id, ctx.step_id, draft["idem_key"], "send_rfi",
                                                     "irreversible", draft)
            sent.append({"vendor": v, "action_id": aid, "saving_usd": (limit - info["true_total_usd"]) if pick else None})
            findings.append(Finding(text=f"{v} is ${limit - info['true_total_usd']:,} cheaper but fails "
                                         f"{len(info['failing_items'])} mandatory item(s). Drafted a question to them."
                                    if pick else f"{v} fails {len(info['failing_items'])} mandatory item(s). Drafted a question to them.",
                                    state=ES.PARTIAL, sources=[Source(type="bid", ref=info["file"])]))
        return Result(step="_clarify", confidence=0.9, findings=findings, data={"rfis": sent},
                      next_action="Approve the clarification request" if sent else None)

    def _open_rfis(self, jid: str) -> list[dict]:
        """RFIs that are pending approval, or sent and not yet answered (and not timed out)."""
        out, day = [], self.store.job(jid)["sim_day"]
        answered = self.store.record_overlay("rfi")
        for a in self.store.actions(jid):
            if a["kind"] != "send_rfi" or a["status"] in ("rejected", "superseded"):
                continue
            v = a["payload"]["vendor"]
            if answered.get(v, {}).get("status") == "answered":
                continue
            if a["status"] == "executed" and day - (a["executed_day"] or 0) >= RFI_TIMEOUT_DAYS:
                continue
            out.append(a)
        return out

    def _propose_award(self, ctx: Ctx, inputs: dict) -> Result:
        rec = (ctx.state.get("_verify_award") or {}).get("data", {}).get("recommended")
        if not rec:
            return Result(step="_propose_award", status="blocked", needs_human=True, confidence=0.0)
        waiting = self._open_rfis(ctx.job_id)
        if waiting:
            names = ", ".join(a["payload"]["vendor"] for a in waiting)
            return Result(step="_propose_award", status="waiting", confidence=0.9,
                          findings=[Finding(text=f"Holding the order for {rec['vendor']} until {names} answer"
                                                 f" (or {RFI_TIMEOUT_DAYS} days pass).", state=ES.PARTIAL)],
                          next_action=f"Waiting on {names}")
        pkg = inputs.get("package")
        for a in self.store.actions(ctx.job_id, "pending_approval"):
            if a["kind"] == "issue_purchase_order" and (a["payload"]["vendor"], a["payload"]["amount_usd"]) != \
                    (rec["vendor"], rec["true_total_usd"]):
                self.store.set_action(a["id"], status="superseded")
                self.store.log("procura", "action_superseded", {"action_id": a["id"], "vendor": a["payload"]["vendor"],
                                                                "amount_usd": a["payload"]["amount_usd"], "by": rec["vendor"],
                                                                "new_amount_usd": rec["true_total_usd"]}, ctx.job_id)
        done = [a for a in self.store.actions(ctx.job_id, "executed") if a["kind"] == "issue_purchase_order"]
        if done and done[0]["payload"]["vendor"] != rec["vendor"]:
            self.store.open_conflict(ctx.job_id, f"A PO was already issued to {done[0]['payload']['vendor']}, "
                                                 f"but new evidence favours {rec['vendor']}", {})
        payload = {"vendor": rec["vendor"], "package": pkg, "amount_usd": rec["true_total_usd"], "source": rec["file"]}
        aid, _ = self._propose(ctx.job_id, ctx.step_id, f"po:{ctx.job_id}:{pkg}:{rec['vendor']}:{rec['true_total_usd']}",
                                           "issue_purchase_order", "irreversible", payload)
        return Result(step="_propose_award", confidence=0.9, data={"action_id": aid, **payload},
                      next_action=f"Approve purchase order {aid} for {rec['vendor']}")

    def _compose(self, ctx: Ctx, inputs: dict) -> Result:
        """Runs a recipe of safe building blocks and reports each row with the table rows it came from."""
        from .recipes import run
        out = run(inputs["recipe"], self.project.root, ctx.today)
        findings = []
        for r in out["rows"]:
            groups: dict[str, list[str]] = {}
            if not any("." in k for k in r if k != "_src"):
                plain = [v if k == "id" else f"{k} {v}" for k, v in r.items() if k != "_src"]
                findings.append(Finding(text=", ".join(map(str, plain)), state=ES.CONTRADICTED, severity="medium",
                                        sources=[Source(**s_) for s_ in r["_src"][:6]]))
                continue
            for k, v in r.items():
                if k == "_src" or "." not in k:
                    continue
                t, c = k.split(".", 1)
                if c != "date" or not groups.get(t):
                    groups.setdefault(t, []).append(v if c == "id" else f"{c} {v}")
            text = "  ↔  ".join(f"{t}: " + ", ".join(vals) for t, vals in groups.items())
            findings.append(Finding(text=text, state=ES.CONTRADICTED, severity="high",
                                    sources=[Source(**s_) for s_ in r["_src"]]))
        if not out["rows"]:
            findings.append(Finding(text="Nothing found for this question in the project tables.", state=ES.VERIFIED))
        learned = inputs.get("skill")
        return Result(step="_compose", confidence=0.9 if learned else 0.75, findings=findings,
                      data={"steps": out["steps"], "recipe": inputs["recipe"], "count": len(out["rows"]), "skill": learned},
                      next_action=None if learned else "Check the working, then decide whether to save it as a skill")

    def _offer_skill(self, ctx: Ctx, inputs: dict) -> Result:
        comp = (ctx.state.get("_compose") or {}).get("data", {})
        if not comp.get("recipe"):
            return Result(step="_offer_skill", confidence=1.0)
        q = inputs.get("question", "")
        stop = {"which", "what", "the", "with", "next", "week", "this", "and", "for", "are", "any", "our", "does", "do",
                "also", "have", "has", "still", "who", "that", "they", "from", "there", "been", "into", "them", "their"}
        words = [w for w in re.findall(r"[a-z]+", q.lower()) if len(w) > 2 and w not in stop]
        name = "learned_" + "_".join(words[:3])
        payload = {"name": name, "title": q.rstrip("?")[:90], "description": "Learned skill: " + "; ".join(comp["steps"]),
                   "keywords": sorted(set(words))[:8], "recipe": comp["recipe"], "learned_from": ctx.job_id,
                   "subject": f"Save as a new skill: {q.rstrip('?')}"}
        aid, _ = self._propose(ctx.job_id, ctx.step_id, f"skill:{name}", "save_skill", "irreversible", payload)
        return Result(step="_offer_skill", confidence=0.9, data={"action_id": aid, "name": name},
                      next_action="Approve to save this as a reusable skill")

    def _missing_skill(self, ctx: Ctx, inputs: dict) -> Result:
        return Result(step="_missing_skill", status="needs_human", confidence=0.0,
                      findings=[Finding(text="I don't have a skill for this job yet. Closest skills: "
                                             + (", ".join(inputs.get("closest") or []) or "none"), state=ES.MISSING)],
                      next_action="Add a skill to the registry, or tell me how to break this job down").finalize()

    # ------------------------------------------------------------ price changes, documents, deliveries
    def _rerun_procurement(self, jid: str, event: str):
        for s_ in self.store.steps(jid):
            if s_["skill"] in PROCUREMENT_STEPS:
                self.store.set_step(s_["id"], status="pending")
        self.store.log("conductor", "rerun_after_event", {"skill": "bid_compare", "event": event}, jid)

    def _apply_price_change(self, jid: str, e: dict, day: int):
        p = e["payload"]
        v, delta = p.get("vendor"), int(p.get("delta_usd", 0))
        src = f"price notice from {v} on day {day}"
        ordered = [a for a in self.store.actions(jid, "executed") if a["kind"] == "issue_purchase_order"]
        if ordered:
            po = ordered[-1]["payload"]
            if po.get("vendor") != v:
                self.store.log("procura", "price_changed", {"vendor": v, "delta_usd": delta, "quote": p.get("body", "")[:200],
                                                            "affects": False}, jid)
                return
            cid = self.store.open_conflict(jid, f"{v} changed its price by ${delta:+,} after the order was issued",
                                           {"vendor": v, "delta": delta, "quote": p.get("body", ""), "after_order": True})
            amt = po.get("amount_usd")
            slug = v.split(" (")[0].lower().replace(" ", "")
            draft = {"idem_key": f"pricehold:{jid}:{v}:{day}", "to": f"sales@{slug}-sample.test", "vendor": v,
                     "subject": f"Re: price change on our purchase order",
                     "body": (f"Hello,\n\nWe received your notice of a ${delta:+,} change. Our purchase order was issued and "
                              f"accepted at ${amt:,}, so we expect you to honour that price. Please confirm.\n\n"
                              f"Thanks,\nProject Alpha team") if amt else
                             (f"Hello,\n\nWe received your notice of a ${delta:+,} change after our purchase order was issued. "
                              f"We expect you to honour the agreed price. Please confirm.\n\nThanks,\nProject Alpha team"),
                     "conflict_id": cid, "source": {"type": "email", "ref": f"price notice from {v}"}}
            self._propose(jid, None, draft["idem_key"], "send_email", "irreversible", draft)
            return
        prev = int(self.store.record_overlay("bid_amendment").get(v, {}).get("price_add", 0) or 0)
        self.store.update_record("bid_amendment", v, "price_add", prev + delta, src, day, jid)
        self.store.update_record("bid_amendment", v, "quote", p.get("body", "")[:300], src, day, jid)
        self.store.log("procura", "price_changed", {"vendor": v, "delta_usd": delta, "quote": p.get("body", "")[:200]}, jid)
        self._cause = f"{v} changed its price by ${delta:+,}"
        self._rerun_procurement(jid, "price_change")

    def _apply_document_event(self, jid: str, e: dict, day: int):
        p, k = e["payload"], e["kind"]
        f = p.get("file")
        status = "missing" if k == "document_missing" else "ok"
        self.store.update_record("document", f, "status", status, f"{k} on day {day}", day, jid)
        if status == "missing":
            self.store.log("procura", "document_missing", {"file": f, "reason": p.get("body", "")}, jid)
            slug = re.sub(r"_quote.*", "", f).lower()
            draft = {"idem_key": f"resend:{jid}:{f}:{day}", "to": f"sales@{slug}-sample.test",
                     "subject": f"Please resend {f}", "body": (f"Hello,\n\nThe file {f} we received is unreadable "
                     f"({p.get('body', 'no details')}). Could you please send it again today?\n\nThanks,\nProject Alpha team"),
                     "source": {"type": "document", "ref": f}}
            self._propose(jid, None, draft["idem_key"], "send_email", "irreversible", draft)
            self._cause = f"{f} is missing or unreadable"
        else:
            self.store.log("procura", "document_received", {"file": f}, jid)
            for a in self.store.actions(jid, "pending_approval"):
                src = a["payload"].get("source")
                ref = src.get("ref") if isinstance(src, dict) else src
                if ref == f and str(a["payload"].get("subject", "")).startswith("Please resend"):
                    self.store.set_action(a["id"], status="superseded")
                    self.store.log("procura", "action_superseded", {"action_id": a["id"], "vendor": f, "by": "the file arriving",
                                                                    "reason": "no longer needed"}, jid)
            self._cause = f"{f} arrived again"
        self._rerun_procurement(jid, k)

    def _apply_delivery_event(self, jid: str, e: dict, day: int):
        p = e["payload"]
        v = p.get("vendor")
        src = f"{e['kind'].replace('_', ' ')} from {v} on day {day}"
        if e["kind"] == "delivered":
            self.store.update_record("delivery", v, "status", "delivered", src, day, jid)
        else:
            if p.get("expected"):
                self.store.update_record("delivery", v, "expected", p["expected"], src, day, jid)
            if p.get("delay_weeks"):
                prev = int(self.store.record_overlay("delivery").get(v, {}).get("delay_weeks", 0) or 0)
                self.store.update_record("delivery", v, "delay_weeks", prev + int(p["delay_weeks"]), src, day, jid)
        self.store.update_record("delivery", v, "last_note", p.get("body", "")[:200], src, day, jid)
        po = [a for a in self.store.actions(jid, "executed") if a["kind"] == "issue_purchase_order"]
        affects = not po or po[-1]["payload"].get("vendor") == v
        self.store.log("procura", "delivery_news", {"vendor": v, "kind": e["kind"], "quote": p.get("body", "")[:200],
                                                    "affects": affects}, jid)
        for s_ in self.store.steps(jid):
            if s_["skill"] == "_watch_delivery":
                self.store.set_step(s_["id"], status="pending")

    def _watch_delivery(self, ctx: Ctx, inputs: dict) -> Result:
        from datetime import date, timedelta
        v, pkg = inputs["vendor"], inputs.get("package", "switchgear")
        po = [a for a in self.store.actions(ctx.job_id, "executed") if a["kind"] == "issue_purchase_order"
              and a["payload"]["vendor"] == v]
        if not po:
            return Result(step="_watch_delivery", status="waiting", confidence=1.0)
        ordered = self.project.today(po[0]["executed_day"] or 0)
        bid = next((b for b in self.project.bids(pkg) if b["vendor"] == v), {})
        news = self.store.record_overlay("delivery").get(v, {})
        need = date.fromisoformat(self.project.package(pkg)["required_on_site"])
        src = [Source(type="bid", ref=bid.get("file", ""), quote=(bid.get("delivery_evidence") or {}).get("quote"))]
        if news.get("status") == "delivered":
            return Result(step="_watch_delivery", confidence=1.0, findings=[Finding(
                text=f"{v} delivered. Needed by {need}.", sources=src)], data={"delivered": True})
        exp = date.fromisoformat(news["expected"]) if news.get("expected") else \
            ordered + timedelta(weeks=int(bid.get("delivery_weeks") or 0) + int(news.get("delay_weeks", 0) or 0))
        if news.get("last_note"):
            src.append(Source(type="email", ref=f"{v} update", quote=news["last_note"]))
        slack = (need - exp).days
        data = {"vendor": v, "ordered": ordered.isoformat(), "expected": exp.isoformat(), "needed": need.isoformat(), "slack_days": slack}
        if slack < 0:
            draft = {"idem_key": f"expedite:{ctx.job_id}:{v}:{exp.isoformat()}", "to": f"sales@{v.split(' (')[0].lower().replace(' ', '')}-sample.test",
                     "subject": f"Expedite request: {pkg} needed on site by {need}",
                     "body": (f"Hello,\n\nYour latest update puts delivery at {exp}, which is {-slack} days after our "
                              f"required-on-site date of {need}. Can you expedite, split the shipment, or ship by air for the "
                              "critical sections? Please reply with options and any cost.\n\nThanks,\nProject Alpha team"),
                     "source": {"type": "delivery", "ref": v}}
            self._propose(ctx.job_id, ctx.step_id, draft["idem_key"], "send_email", "irreversible", draft)
            return Result(step="_watch_delivery", status="waiting", confidence=0.85, data=data, findings=[Finding(
                text=f"{v} now expected {exp}, {-slack} days after the required-on-site date {need}. Drafted an expedite request.",
                state=ES.CONTRADICTED, severity="high", sources=src)], next_action="Approve the expedite request")
        return Result(step="_watch_delivery", status="waiting", confidence=0.9, data=data, findings=[Finding(
            text=f"On track: {v} expected {exp}, needed {need} ({slack} days to spare).", state=ES.PARTIAL, sources=src)],
            next_action=f"Watching {v}'s delivery")

    def _approvals_housekeeping(self, day: int):
        """Escalates approvals while the PM is on leave, and reminds about approvals that have waited too long."""
        ap = self.store.get_setting("approvers", {}) or {}
        on_leave = ap.get("on_leave_until", -1) >= day
        for a in self.store.actions(status="pending_approval"):
            age = day - (a.get("created_day") or 0)
            if on_leave and age >= ESCALATE_AFTER_DAYS and not a.get("escalated_to"):
                self.store.db.execute("UPDATE actions SET escalated_to=? WHERE id=?", (ap["backup"], a["id"]))
                self.store.db.commit()
                self.store.log("procura", "approval_escalated", {"action_id": a["id"], "kind": a["kind"], "from": ap["primary"],
                                                                 "to": ap["backup"], "waited_days": age}, a["job_id"])
            elif age >= REMIND_AFTER_DAYS and age % REMIND_AFTER_DAYS == 0:
                who = a.get("escalated_to") or ap.get("primary", "PM")
                self.store.log("procura", "approval_reminder", {"action_id": a["id"], "kind": a["kind"], "to": who,
                                                                "waited_days": age}, a["job_id"])

    # ------------------------------------------------------------ RFI replies
    def _apply_rfi_reply(self, jid: str, e: dict, day: int) -> bool:
        p = e["payload"]
        v = p.get("vendor")
        asked = [a for a in self.store.actions(jid, "executed") if a["kind"] == "send_rfi" and a["payload"]["vendor"] == v]
        if not asked:
            self.store.log("procura", "rfi_reply_unsolicited", {"vendor": v, "note": "No question was sent; held for review"}, jid)
            return False
        body = p.get("body", "")
        src = f"reply from {v} on day {day}"
        if re.search(r"\b(cannot|can't|unable|not able|no compliant)\b", body, re.I):
            self.store.update_record("rfi", v, "status", "answered", src, day, jid)
            self.store.update_record("rfi", v, "result", "declined", src, day, jid)
            self.store.log("procura", "rfi_answered", {"vendor": v, "result": "declined", "quote": body[:200]}, jid)
            self._cause = f"{v} said they cannot comply"
            return True
        fields = {}
        if m := re.search(r"(\d{2,3})\s*kA", body):
            fields["sccr_ka"] = int(m.group(1))
        if m := re.search(r"(\d{3,5})\s*A\b", body):
            fields["main_bus_a"] = int(m.group(1))
        if m := re.search(r"(\d+)[- ]month", body, re.I):
            fields["warranty_months"] = int(m.group(1))
        if m := re.search(r"(?:additional|extra|add|plus|\+)\s*\$?\s?([\d,]+)", body, re.I):
            fields["price_add"] = int(m.group(1).replace(",", ""))
        if m := re.search(r"(\d+)\s*weeks", body, re.I):
            fields["delivery_weeks"] = int(m.group(1))
        if not fields:
            self.store.log("procura", "rfi_reply_unclear", {"vendor": v, "quote": body[:200]}, jid)
            return False
        for f, val in fields.items():
            self.store.update_record("bid_amendment", v, f, val, src, day, jid)
        self.store.update_record("bid_amendment", v, "quote", body[:300], src, day, jid)
        self.store.update_record("bid_amendment", v, "source", src, src, day, jid)
        self.store.update_record("rfi", v, "status", "answered", src, day, jid)
        self.store.log("procura", "rfi_answered", {"vendor": v, "result": "amended", "changes": fields, "quote": body[:200]}, jid)
        self._cause = f"{v} replied: " + ", ".join(
            {"sccr_ka": f"{fields.get('sccr_ka')} kA rating", "main_bus_a": f"{fields.get('main_bus_a')} A bus",
             "warranty_months": f"{fields.get('warranty_months')}-month warranty",
             "price_add": f"+${fields.get('price_add', 0):,}", "delivery_weeks": f"{fields.get('delivery_weeks')} weeks delivery"}[k]
            for k in fields)
        return True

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
                _, created = self._propose(jid, ctx.step_id, draft["idem_key"], "send_email",
                                                       "irreversible", draft)
                findings.append(Finding(text=f"{sid}: no reply for {silent_days} days"
                                             + ("; second reminder drafted for approval" if created else "; second reminder already sent or pending"),
                                        state=ES.MISSING, severity="high", sources=srcs))
            else:
                findings.append(Finding(text=f"{sid}: chased on day {first}, no reply yet", state=ES.PARTIAL, sources=srcs))
        declined = sorted({a["payload"]["source"]["row"] for a in self.store.actions(jid, "rejected")
                           if a["kind"] == "send_email" and (a["payload"].get("source") or {}).get("row")} - set(chased))
        for sid in declined:
            findings.append(Finding(text=f"{sid}: you chose not to chase it, so I left it alone",
                                    sources=[Source(type="submittal_log", ref="submittals.csv (live)", row=sid)]))
        done = not open_items
        return Result(step="_track_replies", status="ok" if done else "waiting", confidence=0.9, findings=findings,
                      data={"chased": chased, "still_open": open_items, "declined": declined},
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
        cid = (a["payload"] or {}).get("conflict_id")
        if cid:
            self.store.resolve_conflict(cid, "you sent the reply holding them to the agreed price" if approve
                                        else "you chose not to push back, so the new price stands")
        self.run(a["job_id"])
        return self.store.action(aid)

    def _execute(self, aid: str):
        """Executes an approved action exactly once."""
        a = self.store.action(aid)
        if a["status"] != "approved" or a["executed_at"]:
            return
        if a["kind"] == "issue_purchase_order":
            p = a["payload"]
            self.add_step(a["job_id"], "_watch_delivery", f"Watch {p['vendor']}'s delivery against the required-on-site date",
                          {"vendor": p["vendor"], "package": p["package"]},
                          f"The order to {p['vendor']} was approved, so I'm now watching its delivery")
        if a["kind"] == "save_skill":
            p = a["payload"]
            self.save_skill({k: p[k] for k in ("name", "title", "description", "keywords", "recipe", "learned_from")},
                            job_id=a["job_id"])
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
            if k == "price_change" and "_clarify" in skills:
                self._apply_price_change(jid, e, job["sim_day"])
            if k in ("document_missing", "document_received") and "_clarify" in skills:
                self._apply_document_event(jid, e, job["sim_day"])
            if k in ("delivery_update", "delivered") and "_watch_delivery" in skills:
                self._apply_delivery_event(jid, e, job["sim_day"])
            if k == "approver_leave":
                self.store.set_setting("approvers", {"primary": p.get("who", "PM"), "backup": p.get("backup", "Deputy PM"),
                                                     "on_leave_until": int(p.get("until_day", 0))})
                self.store.log("world", "approver_on_leave", {"who": p.get("who", "PM"), "backup": p.get("backup", "Deputy PM"),
                                                              "until_day": p.get("until_day")}, jid)
            if k == "rfi_reply" and "_clarify" in skills:
                if self._apply_rfi_reply(jid, e, job["sim_day"]):
                    for s_ in self.store.steps(jid):
                        if s_["skill"] in PROCUREMENT_STEPS:
                            self.store.set_step(s_["id"], status="pending")
                    self.store.log("conductor", "rerun_after_event", {"skill": "bid_compare", "event": k}, jid)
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
        jobs = [j for j in self.store.jobs() if j["status"] not in ("awaiting_brief_confirmation", "cancelled") and
                (j["status"] != "done" or any(s["skill"] == "_watch_delivery" for s in self.store.steps(j["id"])))]
        day = (max((j["sim_day"] for j in self.store.jobs()), default=0)) + 1
        for ev in self.project.events_script():
            if ev["day"] == day:
                self.send_event(ev["kind"], ev["payload"])
        for j in jobs:
            self.store.set_job(j["id"], sim_day=day)
            self.run(j["id"])
        self._approvals_housekeeping(day)
        return {"sim_day": day, "jobs": [self.status(j["id"]) for j in jobs]}
