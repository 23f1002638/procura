"""Scripted end-to-end demo: jobs A, B, C, simulated days, a restart, the daily report."""
from __future__ import annotations

from .engine import Engine
from .report import as_text, daily_report


def say(t):
    print(f"\n=== {t} ===")


def run_demo(e: Engine):
    say("Job A: chase late submittals")
    a = e.start_job("Chase every submittal more than a week late, update the log as vendors reply, "
                    "and tell me which ones put the schedule at risk")
    a = e.confirm_brief(a["job_id"])
    print(f"{a['job_id']}: {a['status']}, {len(a['pending_approvals'])} emails waiting for approval")

    say("Job B: switchgear package")
    b = e.start_job("Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget")
    b = e.confirm_brief(b["job_id"])
    print(f"{b['job_id']}: {b['status']}")
    for c in b["open_conflicts"]:
        print("  conflict:", c["summary"])
    for p in b["pending_approvals"]:
        print("  approval needed:", p["kind"], p["payload"].get("vendor"), p["payload"].get("amount_usd"))

    say("Job C: a job it was never built for")
    c = e.start_job("Which deliveries next week clash with the crane schedule?")
    c = e.confirm_brief(c["job_id"])
    print(f"{c['job_id']}: {c['status']}")

    say("Approve the chase emails")
    for p in a["pending_approvals"]:
        e.approve(p["action_id"])
    print(f"sent {len(e.store.actions(a['job_id'], 'executed'))} emails")

    say("Days pass")
    for _ in range(3):
        d = e.advance_day()
        print(f"day {d['sim_day']}: " + ", ".join(f"{j['job_id']}={j['status']}" for j in d["jobs"]))

    say("Restart: re-run job A from saved state")
    e2 = Engine(e.project.root, _skills_dir(e), e.store.path, e.outbox)
    e2.run(a["job_id"])
    print(f"emails sent after restart: {len(e2.store.actions(a['job_id'], 'executed'))} (no duplicates)")

    say("Daily report")
    print(as_text(daily_report(e2)))


def _skills_dir(e: Engine):
    from .config import ROOT
    return ROOT / "skills"
