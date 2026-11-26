import os
from pathlib import Path

import pytest

os.environ["PROCURA_OFFLINE"] = "1"

from procura.engine import Engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CHASE = "Chase every submittal more than a week late, update the log as vendors reply"


def make(db):
    return Engine(ROOT / "data" / "project_alpha", ROOT / "skills", db)


@pytest.fixture
def started(tmp_path):
    e = make(tmp_path / "r.db")
    j = e.confirm_brief(e.start_job(CHASE)["job_id"])
    for p in j["pending_approvals"]:
        e.approve(p["action_id"])
    return e, j["job_id"]


def status_of(e, sid):
    return {s["id"]: s for s in e.project.submittals()}[sid]["status"]


def test_job_stays_open_after_emails_sent(started):
    e, jid = started
    assert e.status(jid)["status"] == "waiting_on_replies"


def test_reply_with_attachment_marks_received(started):
    e, jid = started
    e.send_event("reply_received", {"from": "docs@powerup-sample.test", "body": "Data attached."}, jid)
    e.run(jid)
    assert status_of(e, "SUB-02") == "received"


def test_promise_is_recorded_not_closed(started):
    e, jid = started
    e.send_event("reply_received", {"from": "submittals@coolco-sample.test", "body": "Sending next week"}, jid)
    e.run(jid)
    assert status_of(e, "SUB-01") == "promised"
    tr = [s for s in e.store.steps(jid) if s["skill"] == "_track_replies"][0]
    assert "SUB-01" in tr["result"]["data"]["still_open"]


def test_silence_triggers_one_second_reminder_even_after_restart(started, tmp_path):
    e, jid = started
    for _ in range(4):
        e.advance_day()
    e2 = make(e.store.path)                      # restart
    e2.run(jid)
    e2.advance_day()
    reminders = [a for a in e2.store.actions(jid) if a["idem_key"].startswith("chase2:SUB-06")]
    assert len(reminders) == 1


def test_job_finishes_when_everything_arrives(started):
    e, jid = started
    for frm in ("submittals@coolco-sample.test", "docs@powerup-sample.test", "docs@safealarm-sample.test"):
        e.send_event("reply_received", {"from": frm, "body": "Please find it attached."}, jid)
    assert e.run(jid)["status"] == "done"


def test_unmatched_reply_is_logged_not_guessed(started):
    e, jid = started
    e.send_event("reply_received", {"from": "stranger@nowhere.test", "body": "attached"}, jid)
    e.run(jid)
    assert any(l["kind"] == "reply_unmatched" for l in e.store.ledger(jid))


def test_events_reach_every_job(tmp_path):
    e = make(tmp_path / "m.db")
    a = e.confirm_brief(e.start_job("Get the 480 V switchgear package ordered by 2027-03-15")["job_id"])["job_id"]
    b = e.confirm_brief(e.start_job("Get the 480 V switchgear package ordered by 2027-03-15")["job_id"])["job_id"]
    e.send_event("date_slipped", {"activity": "A-200"})
    e.run(a); e.run(b)
    for jid in (a, b):
        assert any(l["kind"] == "rerun_after_event" for l in e.store.ledger(jid))
