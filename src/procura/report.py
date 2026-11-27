"""Daily report in a familiar status-check format:
done since last update, blockers, next 24 hours, learnings."""
from __future__ import annotations

from .engine import Engine


def daily_report(engine: Engine) -> dict:
    out = {"jobs": []}
    for j in engine.store.jobs():
        jid = j["id"]
        steps = engine.store.steps(jid)
        ledger = engine.store.ledger(jid)
        done = [s["goal"] for s in steps if s["status"] == "done"]
        done += [f"Sent: {a['payload'].get('subject') or a['kind']}" for a in engine.store.actions(jid, "executed")]
        KIND = {"send_email": "send email", "issue_purchase_order": "issue purchase order",
                "send_rfi": "ask vendor", "save_skill": "save new skill"}
        blockers = [f"Approval needed ({KIND.get(a['kind'], a['kind'])}): {a['payload'].get('subject') or a['payload'].get('title') or a['payload'].get('vendor')}"
                    for a in engine.store.actions(jid, "pending_approval")]
        blockers += [f"Conflict: {c['summary']}" for c in engine.store.conflicts(jid) if c["status"] == "open"]
        blockers += [f"Waiting: {s['goal']}" for s in steps
                     if s["status"] in ("waiting", "blocked", "failed") and s["skill"] != "_track_replies"]
        updates = [l for l in ledger if l["kind"] == "reply_classified"]
        import json as _j
        for u in updates:
            d = _j.loads(u["detail"])
            done.append(f"Log updated: {d['submittal']} -> {d['status']} ({d['note']})")
        tr = [s for s in steps if s["skill"] == "_track_replies" and s["status"] == "waiting" and s["result"]]
        for s in tr:
            for sid in s["result"]["data"].get("still_open", []):
                blockers.append(f"Waiting on vendor: {sid}")
        nxt = [s["goal"] for s in steps if s["status"] == "pending"]
        nxt += [s["result"]["next_action"] for s in tr if s["result"].get("next_action")]
        if j["status"] == "awaiting_brief_confirmation":
            nxt.insert(0, "Confirm the job brief")
        learnings = []
        retries = [l for l in ledger if l["kind"] == "step_error"]
        dups = [l for l in ledger if l["kind"] == "duplicate_action_skipped"]
        reruns = [l for l in ledger if l["kind"] == "rerun_after_event"]
        if retries:
            learnings.append(f"Recovered from {len(retries)} tool failure(s) by retrying")
        if dups:
            learnings.append(f"Blocked {len(dups)} duplicate action(s)")
        if reruns:
            learnings.append(f"Re-checked {len(reruns)} step(s) after new events")
        out["jobs"].append({"job_id": jid, "job": j["text"], "status": j["status"], "sim_day": j["sim_day"],
                            "done": done, "blockers": blockers, "next_24h": nxt, "learnings": learnings})
    return out


def as_text(report: dict) -> str:
    lines = []
    for j in report["jobs"]:
        lines.append(f"## {j['job_id']} ({j['status']}, day {j['sim_day']}): {j['job']}")
        for title, key in (("Done", "done"), ("Blockers", "blockers"), ("Next 24h", "next_24h"), ("Learnings", "learnings")):
            lines.append(f"**{title}**")
            lines += [f"- {x}" for x in j[key]] or ["- none"]
        lines.append("")
    return "\n".join(lines)
