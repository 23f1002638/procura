import os
from pathlib import Path

import pytest

os.environ["PROCURA_OFFLINE"] = "1"

from procura.engine import Engine  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
JOB = "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget"
A = "Vendor A (sample)"


@pytest.fixture
def e(tmp_path):
    return Engine(ROOT / "data" / "project_alpha", ROOT / "skills", tmp_path / "u.db")


def pending(e, jid, kind):
    return [a for a in e.store.actions(jid, "pending_approval") if a["kind"] == kind]


def test_rfi_answer_changes_the_decision_with_history(e):
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    assert [d["vendor"] for d in e.store.decisions(jid)] == ["Vendor B (sample)"]
    e.approve(pending(e, jid, "send_rfi")[0]["id"])                     # PM approves the question
    assert not pending(e, jid, "issue_purchase_order")                  # order held while waiting
    e.send_event("rfi_reply", {"vendor": A, "body": "Yes, 65 kA rated for an additional $9,000."}, jid)
    e.run(jid)
    ds = e.store.decisions(jid)
    assert [d["vendor"] for d in ds] == ["Vendor B (sample)", A]
    assert ds[-1]["amount_usd"] == 331000 and "65 kA" in ds[-1]["cause"]
    po = pending(e, jid, "issue_purchase_order")
    assert len(po) == 1 and po[0]["payload"]["vendor"] == A
    assert not e.status(jid)["open_conflicts"]                          # conflict resolved by the answer


def test_vendor_says_no_keeps_original_decision(e):
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    e.approve(pending(e, jid, "send_rfi")[0]["id"])
    e.send_event("rfi_reply", {"vendor": A, "body": "Sorry, we cannot offer a 65 kA option."}, jid)
    e.run(jid)
    assert [d["vendor"] for d in e.store.decisions(jid)] == ["Vendor B (sample)"]
    assert pending(e, jid, "issue_purchase_order")[0]["payload"]["vendor"] == "Vendor B (sample)"


def test_silent_vendor_times_out_and_order_proceeds(e):
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    e.approve(pending(e, jid, "send_rfi")[0]["id"])
    e.project.meta  # no reply
    for _ in range(3):
        e.store.set_job(jid, sim_day=e.store.job(jid)["sim_day"] + 1)
        e.run(jid)
    assert pending(e, jid, "issue_purchase_order")


def test_reply_without_a_question_is_not_trusted(e):
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    e.send_event("rfi_reply", {"vendor": A, "body": "65 kA for an additional $1"}, jid)   # RFI never approved
    e.run(jid)
    assert any(l["kind"] == "rfi_reply_unsolicited" for l in e.store.ledger(jid))
    assert [d["vendor"] for d in e.store.decisions(jid)] == ["Vendor B (sample)"]


def test_scripted_demo_flips_on_day_two(e):
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    e.approve(pending(e, jid, "send_rfi")[0]["id"])
    e.advance_day(); e.advance_day()
    assert e.store.decisions(jid)[-1]["vendor"] == A


def test_whatif_later_deadline_lets_slow_vendor_win_without_touching_job(e):
    from procura.whatif import simulate
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    before = len(e.store.ledger(jid))
    r = simulate(e, jid, {"required_on_site": "2027-06-01"})
    assert r["before"]["vendor"] == "Vendor B (sample)"
    assert r["after"]["vendor"] == "Vendor C (sample)"      # C is cheaper once lateness no longer matters
    assert [d["vendor"] for d in e.store.decisions(jid)] == ["Vendor B (sample)"]
    assert len(e.store.ledger(jid)) == before


def test_whatif_tight_budget_blocks(e):
    from procura.whatif import simulate
    jid = e.confirm_brief(e.start_job(JOB)["job_id"])["job_id"]
    r = simulate(e, jid, {"budget_usd": 300000})
    assert r["after"] is None


def test_unseen_job_is_solved_by_composition_and_learned(tmp_path):
    import shutil
    skills = tmp_path / "skills"
    shutil.copytree(ROOT / "skills", skills)
    e = Engine(ROOT / "data" / "project_alpha", skills, tmp_path / "c.db")
    q = "Which deliveries next week clash with the crane schedule?"
    jid = e.confirm_brief(e.start_job(q)["job_id"])["job_id"]
    comp = [s for s in e.store.steps(jid) if s["skill"] == "_compose"][0]["result"]
    assert comp["data"]["count"] == 2
    assert {s["row"] for f in comp["findings"] for s in f["sources"]} == {"D-01", "K-01", "D-02", "K-02"}
    save = [a for a in e.store.actions(jid, "pending_approval") if a["kind"] == "save_skill"][0]
    e.approve(save["id"])
    assert any(sk.recipe for sk in e.registry.skills.values())
    j2 = e.start_job("Which deliveries clash with crane bookings this week?")
    assert j2["brief"]["kind"] == "learned_skill"


def test_truly_unknown_job_still_says_so(e):
    j = e.start_job("Write a toast for the topping-out ceremony")
    assert j["steps"][0]["skill"] == "_missing_skill"


def test_user_built_skill_is_saved_and_used_by_planner(tmp_path):
    import shutil
    skills = tmp_path / "skills"; shutil.copytree(ROOT / "skills", skills)
    e = Engine(ROOT / "data" / "project_alpha", skills, tmp_path / "b.db")
    recipe = [{"op": "load", "table": "pos"}, {"op": "load", "table": "schedule"},
              {"op": "join", "left": "pos", "right": "schedule", "left_on": "activity", "right_on": "id", "as": "m"},
              {"op": "compare", "table": "m", "left": "pos.delivery_date", "cmp": "after", "right": "schedule.start"}]
    e.save_skill({"name": "Late POs", "title": "POs arriving after their activity starts", "recipe": recipe,
                  "keywords": ["purchase", "orders", "late", "activity"]}, created_by="pm")
    j = e.confirm_brief(e.start_job("Which purchase orders arrive late for their activity?")["job_id"])
    comp = [s for s in e.store.steps(j["job_id"]) if s["skill"] == "_compose"][0]["result"]
    assert comp["data"]["count"] == 3


def test_broken_recipe_is_refused(e):
    with pytest.raises(ValueError):
        e.save_skill({"name": "x", "title": "x", "recipe": [{"op": "load", "table": "nope"}]})
