import json
import os
from pathlib import Path

import pytest

os.environ["PROCURA_OFFLINE"] = "1"

from procura import policy  # noqa: E402
from procura.engine import Engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def e(tmp_path):
    return Engine(ROOT / "data" / "project_alpha", ROOT / "skills", tmp_path / "p.db")


def test_default_is_ask_for_everything(e):
    assert set(policy.get(e.store).values()) == {"ask"}


def test_purchase_orders_can_never_be_automatic(e):
    with pytest.raises(ValueError):
        policy.set_mode(e.store, "issue_purchase_order", "auto")
    e.store.set_setting("policies", {"issue_purchase_order": "auto"})   # even if forced into the database
    assert policy.get(e.store)["issue_purchase_order"] == "ask"


def test_auto_rule_sends_chase_emails_and_logs_the_rule(e):
    policy.set_mode(e.store, "send_email", "auto")
    jid = e.confirm_brief(e.start_job("Chase every submittal more than a week late")["job_id"])["job_id"]
    sent = e.store.actions(jid, "executed")
    assert len(sent) == 3 and all(a["approved_by"].startswith("rule:") for a in sent)
    assert not e.store.actions(jid, "pending_approval")
    assert len([l for l in e.store.ledger(jid) if l["kind"] == "auto_approved"]) == 3
    lines = e.outbox.read_text().splitlines()
    assert len(lines) == 3


def test_auto_rfi_still_holds_po_for_a_person(e):
    policy.set_mode(e.store, "send_rfi", "auto")
    jid = e.confirm_brief(e.start_job("Get the 480 V switchgear package ordered by 2027-03-15")["job_id"])["job_id"]
    assert [a["kind"] for a in e.store.actions(jid, "executed")] == ["send_rfi"]
    for _ in range(3):
        e.store.set_job(jid, sim_day=e.store.job(jid)["sim_day"] + 1)
        e.run(jid)
    po = [a for a in e.store.actions(jid) if a["kind"] == "issue_purchase_order"]
    assert po and po[0]["status"] == "pending_approval"
