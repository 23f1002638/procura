"""Procura job workspace (Streamlit).

Run:  procura ui        (or: streamlit run src/procura/ui.py)
"""
from __future__ import annotations

import html
import json
import os
import time
from pathlib import Path

import streamlit as st

from procura.config import ROOT
from procura.engine import Engine
from procura.report import daily_report

st.set_page_config(page_title="Procura", page_icon="🏗️", layout="wide")

JOBS = {
    "A · Chase late submittals": "Chase every submittal more than a week late, update the log as vendors reply, "
                                 "and tell me which ones put the schedule at risk",
    "B · Order the switchgear": "Get the 480 V switchgear package for Project Alpha ordered by 2027-03-15 within budget",
    "C · Crane clash (never built for)": "Which deliveries next week clash with the crane schedule?",
}
STATUS = {  # label, colour
    "awaiting_brief_confirmation": ("Confirm brief", "#6b7280"), "running": ("Running", "#2563eb"),
    "waiting_on_human": ("Needs you", "#d97706"), "waiting_on_replies": ("Waiting on vendors", "#7c3aed"),
    "blocked": ("Blocked", "#dc2626"), "failed": ("Failed", "#dc2626"), "done": ("Done", "#16a34a"),
}
STEP_ICON = {"done": "✅", "pending": "⏳", "running": "🔄", "waiting": "⏸️", "blocked": "⛔", "failed": "❌"}
STATE_COL = {"verified": "#16a34a", "contradicted": "#dc2626", "missing": "#d97706",
             "partially_verified": "#2563eb", "stale": "#6b7280", "not_applicable": "#6b7280"}

st.markdown("""<style>
.badge{display:inline-block;padding:2px 10px;border-radius:999px;color:#fff;font-size:12px;font-weight:600}
.chip{display:inline-block;margin:2px 4px 2px 0;padding:1px 8px;border-radius:6px;background:#eef2ff;
      color:#3730a3;font-size:11.5px;border:1px solid #c7d2fe}
.finding{padding:6px 10px;margin:4px 0;border-left:4px solid;border-radius:4px;background:rgba(127,127,127,.06)}
.phone{max-width:420px;border-radius:24px;border:8px solid #111;overflow:hidden;background:#e5ddd5}
.wa-head{background:#075e54;color:#fff;padding:12px 16px;font-weight:600}
.wa-body{padding:12px}
.bubble{background:#fff;border-radius:8px;padding:8px 10px;margin:8px 0;box-shadow:0 1px 1px rgba(0,0,0,.15);
        font-size:13.5px;color:#111;line-height:1.45}
.bubble.me{background:#dcf8c6;margin-left:60px}
.small{color:#6b7280;font-size:11.5px}
</style>""", unsafe_allow_html=True)


# ---------------------------------------------------------------- engine
def new_engine(db: str) -> Engine:
    return Engine(ROOT / "data" / "project_alpha", ROOT / "skills", db)


if "db" not in st.session_state:
    st.session_state.db = os.getenv("PROCURA_DB") or str(ROOT / f"ui-{int(time.time())}.db")
    st.session_state.chat = []      # WhatsApp-style replies already given
if "engine" not in st.session_state:
    st.session_state.engine = new_engine(st.session_state.db)
e: Engine = st.session_state.engine


def br(text: str) -> str:
    return html.escape(text).replace("\n\n", "<br><br>").replace("\n", "<br>")


def badge(status: str) -> str:
    label, col = STATUS.get(status, (status, "#6b7280"))
    return f'<span class="badge" style="background:{col}">{label}</span>'


def chips(sources: list[dict]) -> str:
    out = []
    for s in sources:
        bits = [s.get("ref", "")]
        if s.get("page"):
            bits.append(f"p.{s['page']}")
        if s.get("clause"):
            bits.append(f"§{s['clause']}")
        if s.get("row"):
            bits.append(f"row {s['row']}")
        title = html.escape(s.get("quote") or "")
        out.append(f'<span class="chip" title="{title}">📎 {html.escape(" · ".join(map(str, bits)))}</span>')
    return "".join(out)


def finding_html(f: dict) -> str:
    col = STATE_COL.get(f.get("state"), "#6b7280")
    q = next((s.get("quote") for s in f.get("sources", []) if s.get("quote")), None)
    quote = f'<div class="small">“{html.escape(q)}”</div>' if q else ""
    return (f'<div class="finding" style="border-color:{col}"><b style="color:{col}">{f.get("state","").replace("_"," ")}</b> '
            f'{html.escape(f["text"])}{quote}<div>{chips(f.get("sources", []))}</div></div>')


# ---------------------------------------------------------------- sidebar
with st.sidebar:
    st.markdown("## 🏗️ Procura")
    st.caption("Project Alpha · synthetic sample data center")
    day = max([j["sim_day"] for j in e.store.jobs()] or [0])
    st.metric("Simulated day", f"Day {day}", help=f"Date: {e.project.today(day)}")
    c1, c2 = st.columns(2)
    if c1.button("Next day ▶", width="stretch"):
        e.advance_day(); st.rerun()
    if c2.button("Restart ⟳", width="stretch", help="Throw away the running agent and start a new one from the saved state"):
        e.store.log("system", "agent_restarted", {"note": "new process, same database"})
        st.session_state.engine = new_engine(st.session_state.db)
        st.toast("Agent restarted from saved state. Nothing will be repeated.")
        st.rerun()
    st.divider()
    st.markdown("**New job**")
    pick = st.selectbox("Demo jobs", ["(write your own)"] + list(JOBS), label_visibility="collapsed")
    text = st.text_area("Job in plain English", value=JOBS.get(pick, ""), height=110)
    if st.button("Start job", type="primary", width="stretch", disabled=not text.strip()):
        e.start_job(text.strip()); st.rerun()
    st.divider()
    if st.button("Reset demo", width="stretch"):
        for k in ("db", "engine", "chat"):
            st.session_state.pop(k, None)
        st.rerun()

# ---------------------------------------------------------------- main
jobs = e.store.jobs()
pending = e.store.actions(status="pending_approval")
tab_jobs, tab_appr, tab_rep, tab_led = st.tabs(
    ["Jobs", f"Approvals ({len(pending)})", "Daily report", "Ledger"])

with tab_jobs:
    if not jobs:
        st.info("No jobs yet. Pick a demo job in the sidebar, or write your own.")
    for j in reversed(jobs):
        stat = e.status(j["id"])
        with st.container(border=True):
            st.markdown(f"{badge(stat['status'])} &nbsp; <span class='small'>{j['id']} · day {j['sim_day']}</span>",
                        unsafe_allow_html=True)
            st.markdown(f"#### {j['text']}")
            brief = {k: v for k, v in j["brief"].items() if k != "job"}
            if stat["status"] == "awaiting_brief_confirmation":
                st.write("**Here's how I understood the job. Confirm to start:**")
                st.json(brief, expanded=True)
                st.write("**Plan:** " + " → ".join(s["skill"].lstrip("_").replace("_", " ") for s in stat["steps"]))
                if st.button("Confirm and start", key=f"c{j['id']}", type="primary"):
                    e.confirm_brief(j["id"]); st.rerun()
                continue
            for c in stat["open_conflicts"]:
                st.error(f"**Conflict {c['id']}:** {c['summary']}. The recommendation was checked against this; "
                         "the cheapest option was not passed through.", icon="⚠️")
            steps = e.store.steps(j["id"])
            errs = [json.loads(l["detail"])["skill"] for l in e.store.ledger(j["id"]) if l["kind"] == "step_error"]
            for s in steps:
                res = s["result"] or {}
                head = f"{STEP_ICON.get(s['status'], '•')} **{s['skill'].lstrip('_').replace('_', ' ')}** — {s['goal']}"
                if errs.count(s["skill"]):
                    head += f"  ·  _recovered from {errs.count(s['skill'])} failure(s)_"
                with st.expander(head, expanded=s["skill"] in ("_verify_award", "_track_replies", "_missing_skill")):
                    if res.get("confidence") is not None:
                        st.caption(f"Confidence {res['confidence']:.2f}"
                                   + ("  ·  needs a human" if res.get("needs_human") else ""))
                    st.markdown("".join(finding_html(f) for f in res.get("findings", [])) or "<span class='small'>No findings yet</span>",
                                unsafe_allow_html=True)
                    if s["skill"] == "bid_compare" and res.get("data", {}).get("ranking"):
                        st.dataframe([{"Rank": r["rank"], "Vendor": r["vendor"], "Quoted $": f"{r['quoted_total_usd']:,}",
                                       "Added for exclusions $": f"{sum(a[1] for a in r['adders']):,}",
                                       "True cost $": f"{r['true_total_usd']:,}", "Weeks": r["delivery_weeks"],
                                       "In budget": "✅" if r["within_budget"] else "❌"} for r in res["data"]["ranking"]],
                                     hide_index=True, width="stretch")
                    if s["skill"] == "spec_compliance" and res.get("data", {}).get("matrix"):
                        m = res["data"]["matrix"]
                        reqs = next(iter(m.values()))["rows"]
                        icon = {"verified": "✅", "contradicted": "❌", "missing": "❔"}
                        st.dataframe([{"Clause": r["clause"], "Requirement": r["text"],
                                       **{v: f"{icon.get(m[v]['rows'][i]['state'], '')} {m[v]['rows'][i]['offered']}" for v in m}}
                                      for i, r in enumerate(reqs)], hide_index=True, width="stretch")
                    if res.get("next_action"):
                        st.info(f"Next: {res['next_action']}")

with tab_appr:
    left, right = st.columns([1, 1])
    with left:
        st.markdown("#### Approvals on your phone")
        st.caption("Mock WhatsApp. Nothing irreversible happens until you say yes, and each yes is tied to the exact message or order shown.")
        body = ""
        for c in st.session_state.chat[-6:]:
            body += f'<div class="bubble {c["who"]}">{br(c["text"])}</div>'
        for a in pending:
            p = a["payload"]
            if a["kind"] == "send_email":
                msg = f"📧 May I send this email?\n\nTo: {p['to']}\nSubject: {p['subject']}\n\n{p['body']}"
            else:
                msg = (f"🧾 May I issue this purchase order?\n\nVendor: {p['vendor']}\nPackage: {p['package']}\n"
                       f"Amount: ${p['amount_usd']:,}\nBased on: {p['source']}")
            body += f'<div class="bubble">{br(msg)}<div class="small">job {a["job_id"]} · action {a["id"]}</div></div>'
        if not body:
            body = '<div class="bubble">All caught up. I\'ll message you when something needs a yes.</div>'
        st.markdown(f'<div class="phone"><div class="wa-head">Procura · Project Alpha</div>'
                    f'<div class="wa-body">{body}</div></div>', unsafe_allow_html=True)
    with right:
        st.markdown("#### Reply")
        if not pending:
            st.write("Nothing waiting for you.")
        for a in pending:
            p = a["payload"]
            label = p.get("subject") or f"PO to {p.get('vendor')} for ${p.get('amount_usd', 0):,}"
            with st.container(border=True):
                st.write(f"**{label}**")
                b1, b2 = st.columns(2)
                if b1.button("✅ Yes, go ahead", key=f"y{a['id']}", width="stretch"):
                    e.approve(a["id"], "pm (WhatsApp)", True)
                    st.session_state.chat.append({"who": "me", "text": "Yes"})
                    st.session_state.chat.append({"who": "", "text": f"Done: {label}"})
                    st.rerun()
                if b2.button("✋ No", key=f"n{a['id']}", width="stretch"):
                    e.approve(a["id"], "pm (WhatsApp)", False)
                    st.session_state.chat.append({"who": "me", "text": "No"})
                    st.session_state.chat.append({"who": "", "text": f"Okay, cancelled: {label}"})
                    st.rerun()

with tab_rep:
    rep = daily_report(e)
    st.markdown(f"#### Good morning. Here's day {day} ({e.project.today(day):%d %b %Y}).")
    if not rep["jobs"]:
        st.write("No jobs yet.")
    for j in rep["jobs"]:
        with st.container(border=True):
            st.markdown(f"{badge(j['status'])} &nbsp; **{j['job']}**", unsafe_allow_html=True)
            cols = st.columns(4)
            for col, (title, key) in zip(cols, (("Done", "done"), ("Blockers", "blockers"),
                                                ("Next 24 hours", "next_24h"), ("Learnings", "learnings"))):
                col.markdown(f"**{title}**")
                col.markdown("\n".join(f"- {x}" for x in j[key]) or "_none_")

with tab_led:
    st.caption("Every step, specialist call, approval, action and event, in order. This is the trail a project manager can audit.")
    rows = e.store.ledger()
    who = st.multiselect("Filter by job", sorted({r["job_id"] for r in rows if r["job_id"]}))
    st.dataframe([{"#": r["seq"], "Time": r["at"][11:19], "Job": r["job_id"], "Actor": r["actor"], "What": r["kind"],
                   "Detail": json.dumps(json.loads(r["detail"]) if r["detail"] else None)[:160]}
                  for r in rows if not who or r["job_id"] in who],
                 hide_index=True, width="stretch", height=520)
