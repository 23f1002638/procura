import json
import os
from pathlib import Path

import pytest

os.environ["PROCURA_OFFLINE"] = "1"

from procura.engine import Engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CHASE = "Chase every submittal more than a week late and tell me which ones put the schedule at risk"
SWITCHGEAR = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget"


@pytest.fixture
def engine(tmp_path):
    return Engine(ROOT / "data" / "project_alpha", ROOT / "skills", tmp_path / "t.db")


def outbox(e):
    return [json.loads(l) for l in e.outbox.read_text().splitlines()] if e.outbox.exists() else []


def test_nothing_runs_before_brief_confirmed(engine):
    j = engine.start_job(CHASE)
    assert j["status"] == "awaiting_brief_confirmation"
    assert all(s["status"] == "pending" for s in j["steps"])


def test_irreversible_actions_wait_for_approval(engine):
    j = engine.confirm_brief(engine.start_job(CHASE)["job_id"])
    assert len(j["pending_approvals"]) == 3          # SUB-01, SUB-02, SUB-06
    assert outbox(engine) == []                      # nothing sent yet


def test_approved_action_executes_exactly_once(engine):
    j = engine.confirm_brief(engine.start_job(CHASE)["job_id"])
    aid = j["pending_approvals"][0]["action_id"]
    engine.approve(aid)
    engine.approve(aid)                              # second approval is ignored
    assert len(outbox(engine)) == 1


def test_restart_does_not_duplicate(engine, tmp_path):
    jid = engine.confirm_brief(engine.start_job(CHASE)["job_id"])["job_id"]
    for a in engine.store.actions(jid, "pending_approval"):
        engine.approve(a["id"])
    # simulate a crash + restart: new engine, same database
    e2 = Engine(ROOT / "data" / "project_alpha", ROOT / "skills", engine.store.path, engine.outbox)
    for s in e2.store.steps(jid):                    # pretend the writer step must run again
        if s["skill"] == "followup_writer":
            e2.store.set_step(s["id"], status="pending")
    e2.run(jid)
    assert len(outbox(e2)) == 3                      # still 3 emails, not 6
    assert any(l["kind"] == "duplicate_action_skipped" for l in e2.store.ledger(jid))


def test_cheapest_bid_failing_spec_opens_conflict(engine):
    j = engine.confirm_brief(engine.start_job(SWITCHGEAR)["job_id"])
    assert any("Vendor A" in c["summary"] for c in j["open_conflicts"])
    rfi = [p for p in j["pending_approvals"] if p["kind"] == "send_rfi"]
    assert rfi and rfi[0]["payload"]["vendor"].startswith("Vendor A")   # asks before ordering
    assert not [p for p in j["pending_approvals"] if p["kind"] == "issue_purchase_order"]
    j = engine.approve(rfi[0]["action_id"], approve=False) and engine.status(j["job_id"])
    po = [p for p in j["pending_approvals"] if p["kind"] == "issue_purchase_order"][0]["payload"]
    assert po["vendor"].startswith("Vendor B")       # cheapest eligible, not cheapest overall
    assert po["amount_usd"] == 347000                # maths done in code


def test_unknown_job_says_skill_missing(engine):
    j = engine.confirm_brief(engine.start_job("Book a hotel for the commissioning team")["job_id"])
    assert j["steps"][0]["skill"] == "_missing_skill"
    assert j["status"] == "waiting_on_human"


def test_tool_failure_is_retried(engine):
    jid = engine.start_job(SWITCHGEAR)["job_id"]
    engine.send_event("tool_failure", {"skill": "schedule_check", "times": 1}, jid)
    j = engine.confirm_brief(jid)
    assert all(s["status"] == "done" for s in j["steps"] if s["skill"] != "_propose_award")
    assert any(l["kind"] == "step_error" for l in engine.store.ledger(jid))


def test_every_action_is_logged(engine):
    jid = engine.confirm_brief(engine.start_job(SWITCHGEAR)["job_id"])["job_id"]
    kinds = {l["kind"] for l in engine.store.ledger(jid)}
    assert {"job_created", "plan_made", "call_specialist", "step_finished", "action_proposed"} <= kinds
