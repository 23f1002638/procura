import os
from pathlib import Path

import pytest

os.environ["PROCURA_OFFLINE"] = "1"

from procura.engine import Engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
JOB = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget"
A, B = "Vendor A (sample)", "Vendor B (sample)"


@pytest.fixture
def e(tmp_path):
    return Engine(ROOT / "data" / "project_alpha", ROOT / "skills", tmp_path / "d.db")


def kind(e, jid, k, status="pending_approval"):
    return [a for a in e.store.actions(jid, status) if a["kind"] == k]


def started(e):
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    e.approve(kind(e, jid, "send_rfi")[0]["id"], approve=False)      # skip the RFI: order goes to B
    return jid


def test_price_change_before_order_creates_new_decision(e):
    jid = started(e)
    e.send_event("price_change", {"vendor": B, "delta_usd": 30000, "body": "Copper surcharge +$30,000"}, jid)
    e.run(jid)
    ds = e.store.decisions(jid)
    assert len(ds) == 2 and ds[-1]["vendor"] == B and ds[-1]["amount_usd"] == 377000   # only qualifying vendor; new amount
    assert "price" in ds[-1]["cause"]
    po = kind(e, jid, "issue_purchase_order")
    assert len(po) == 1 and po[0]["payload"]["amount_usd"] == 377000                  # old $347k order withdrawn


def test_price_change_after_order_raises_conflict(e):
    jid = started(e)
    e.approve(kind(e, jid, "issue_purchase_order")[0]["id"])
    e.send_event("price_change", {"vendor": B, "delta_usd": 30000, "body": "surcharge"}, jid)
    e.run(jid)
    assert any("after the order" in c["summary"] for c in e.status(jid)["open_conflicts"])


def test_approved_order_grows_plan_and_watches_delivery(e):
    jid = started(e)
    assert len(e.store.plan_versions(jid)) == 1
    e.approve(kind(e, jid, "issue_purchase_order")[0]["id"])
    pv = e.store.plan_versions(jid)
    assert len(pv) == 2 and pv[-1]["steps"][-1]["skill"] == "_watch_delivery"
    w = [s for s in e.store.steps(jid) if s["skill"] == "_watch_delivery"][0]
    assert w["status"] == "waiting" and w["result"]["data"]["slack_days"] >= 0
    e.send_event("delivery_update", {"vendor": B, "delay_weeks": 6, "body": "Factory backlog, +6 weeks"}, jid)
    e.run(jid)
    exp = kind(e, jid, "send_email")
    assert exp and exp[0]["payload"]["subject"].startswith("Expedite")
    e.send_event("delivered", {"vendor": B, "body": "Delivered to North gate"}, jid)
    e.run(jid)
    assert [s for s in e.store.steps(jid) if s["skill"] == "_watch_delivery"][0]["status"] == "done"


def test_approver_on_leave_escalates_and_reminds(e):
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    e.send_event("approver_leave", {"who": "PM", "backup": "Deputy PM", "until_day": 5})
    e.advance_day()
    assert any(l["kind"] == "approval_escalated" for l in e.store.ledger(jid))
    assert kind(e, jid, "send_rfi")[0]["escalated_to"] == "Deputy PM"


def test_missing_quote_is_flagged_and_resend_requested(e):
    jid = started(e)
    e.send_event("document_missing", {"file": "VendorC_quote.pdf", "body": "file is empty"}, jid)
    e.run(jid)
    bc = [s for s in e.store.steps(jid) if s["skill"] == "bid_compare"][0]["result"]
    assert any("VendorC_quote.pdf is missing" in f["text"] for f in bc["findings"])
    assert any(a["payload"]["subject"].startswith("Please resend") for a in kind(e, jid, "send_email"))
    e.send_event("document_received", {"file": "VendorC_quote.pdf"}, jid)
    e.run(jid)
    bc = [s for s in e.store.steps(jid) if s["skill"] == "bid_compare"][0]["result"]
    assert len(bc["data"]["ranking"]) == 3


def test_full_scripted_week(e):
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    e.approve(kind(e, jid, "send_rfi")[0]["id"])
    for _ in range(4):
        e.advance_day()
    vendors = [d["vendor"] for d in e.store.decisions(jid)]
    assert vendors == [B, A, B]                                  # A answers (v2), then A's surcharge flips it back (v3)
    po = kind(e, jid, "issue_purchase_order")
    assert po[0]["escalated_to"] == "Deputy PM" or any(l["kind"] == "approval_escalated" for l in e.store.ledger(jid))
    e.approve(po[0]["id"])
    e.advance_day(); e.advance_day()
    assert any(a["payload"]["subject"].startswith("Expedite") for a in kind(e, jid, "send_email"))
    st = e.state(jid)
    assert len(st["plan_versions"]) == 2 and st["decisions"][-1]["vendor"] == B


def test_state_survives_restart(e):
    jid = started(e)
    before = e.state(jid)
    e2 = Engine(e.project.root, e.registry.folder, e.store.path, e.outbox)
    after = e2.state(jid)
    assert before["actions"] == after["actions"] and before["decisions"] == after["decisions"]
