"""Clerk of Works as an MCP server, so Amber (or any MCP client) can call it.

Run:  procura-mcp            (stdio)
"""
from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from .config import make_engine
from .report import daily_report as _daily_report

server = MCPServer("procura", instructions=(
    "Clerk of Works runs construction project jobs end to end. Start a job in plain English, "
    "confirm the brief, then check status, approve actions and send events. "
    "Irreversible actions always wait for approval."))
engine = make_engine()


@server.tool()
def start_job(text: str) -> dict:
    """Start a job described in plain English. Returns the structured brief and plan for confirmation."""
    return engine.start_job(text)


@server.tool()
def confirm_brief(job_id: str) -> dict:
    """Confirm a job's brief so Clerk of Works starts working on it."""
    return engine.confirm_brief(job_id)


@server.tool()
def job_status(job_id: str) -> dict:
    """Plan, step status, pending approvals and open conflicts for a job."""
    return engine.status(job_id)


@server.tool()
def approve_action(action_id: str, approve: bool = True, approver: str = "pm") -> dict:
    """Approve or reject one pending irreversible action (e.g. send an email, issue a PO)."""
    return engine.approve(action_id, approver, approve)


@server.tool()
def send_event(kind: str, payload: dict, job_id: str | None = None) -> dict:
    """Tell Clerk of Works something happened: reply_received, date_slipped, new_document, tool_failure."""
    eid = engine.send_event(kind, payload, job_id)
    if job_id:
        return {"event_id": eid, "job": engine.run(job_id)}
    return {"event_id": eid}


@server.tool()
def advance_day() -> dict:
    """Simulation: move all jobs forward one day and replay that day's scripted events."""
    return engine.advance_day()


@server.tool()
def daily_report() -> dict:
    """Morning report across all jobs: done, blockers, next 24 hours, learnings."""
    return _daily_report(engine)


@server.tool()
def what_if(job_id: str, required_on_site: str | None = None, budget_usd: int | None = None,
            exclude_vendors: list[str] | None = None) -> dict:
    """Simulate a change (deadline, budget, leaving vendors out) and see how the award would change. Read-only."""
    from .whatif import simulate
    return simulate(engine, job_id, {"required_on_site": required_on_site, "budget_usd": budget_usd,
                                     "exclude_vendors": exclude_vendors})


@server.tool()
def decision_history(job_id: str) -> list[dict]:
    """Every version of the job's recommendation, with what caused each change and the evidence."""
    return engine.store.decisions(job_id)


@server.tool()
def job_state(job_id: str) -> dict:
    """The job's saved state: plan versions, step status, actions with idempotency keys, decisions, records, rules."""
    return engine.state(job_id)


@server.tool()
def job_ledger(job_id: str) -> list[dict]:
    """Every step, specialist call, approval and action for a job, in order."""
    return engine.store.ledger(job_id)


def main():
    server.run()


if __name__ == "__main__":
    main()
