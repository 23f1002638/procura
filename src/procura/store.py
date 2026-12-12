"""Job state + ledger in SQLite.

Everything is saved after each step, so a restart picks up where it stopped.
Outside actions carry an idempotency key with a UNIQUE constraint, so the same
email or order can never be executed twice, even across restarts.
"""
from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    text TEXT NOT NULL,
    brief TEXT,
    status TEXT NOT NULL DEFAULT 'planning',
    sim_day INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS steps (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id),
    seq INTEGER NOT NULL,
    skill TEXT NOT NULL,
    goal TEXT NOT NULL,
    inputs TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    result TEXT,
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS actions (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id),
    step_id TEXT,
    idem_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    action_class TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending_approval',
    approved_by TEXT,
    created_at TEXT NOT NULL,
    executed_at TEXT,
    executed_day INTEGER,
    created_day INTEGER,
    escalated_to TEXT
);
CREATE TABLE IF NOT EXISTS conflicts (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(id),
    summary TEXT NOT NULL,
    details TEXT,
    status TEXT NOT NULL DEFAULT 'open'
);
CREATE TABLE IF NOT EXISTS events (
    id TEXT PRIMARY KEY,
    job_id TEXT,
    sim_day INTEGER,
    kind TEXT NOT NULL,
    payload TEXT,
    handled INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS event_seen (
    event_id TEXT NOT NULL,
    job_id TEXT NOT NULL,
    PRIMARY KEY (event_id, job_id)
);
CREATE TABLE IF NOT EXISTS record_updates (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    record_type TEXT NOT NULL,
    record_id TEXT NOT NULL,
    field TEXT NOT NULL,
    value TEXT,
    source TEXT,
    sim_day INTEGER,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plan_versions (
    job_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    day INTEGER,
    steps TEXT,
    reason TEXT,
    at TEXT NOT NULL,
    PRIMARY KEY (job_id, version)
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    day INTEGER,
    vendor TEXT,
    amount_usd INTEGER,
    reason TEXT,
    cause TEXT,
    evidence TEXT,
    at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    job_id TEXT,
    actor TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT,
    cost_usd REAL DEFAULT 0,
    day INTEGER
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


class Store:
    def __init__(self, path: str | Path = "procura.db"):
        self.path = str(path)
        self.db = sqlite3.connect(self.path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout = 5000")
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---------- ledger ----------
    def log(self, actor: str, kind: str, detail: Any = None, job_id: str | None = None, cost_usd: float = 0.0):
        day = None
        if job_id:
            r = self.db.execute("SELECT sim_day FROM jobs WHERE id=?", (job_id,)).fetchone()
            day = r["sim_day"] if r else None
        self.db.execute(
            "INSERT INTO ledger(at, job_id, actor, kind, detail, cost_usd, day) VALUES (?,?,?,?,?,?,?)",
            (now(), job_id, actor, kind, json.dumps(detail, default=str), cost_usd, day),
        )
        self.db.commit()

    def ledger(self, job_id: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM ledger", ()
        if job_id:
            q, args = q + " WHERE job_id=?", (job_id,)
        return [dict(r) for r in self.db.execute(q + " ORDER BY seq", args)]

    # ---------- jobs ----------
    def create_job(self, text: str, brief: dict) -> str:
        jid = new_id("J")
        self.db.execute(
            "INSERT INTO jobs(id, text, brief, created_at) VALUES (?,?,?,?)",
            (jid, text, json.dumps(brief), now()),
        )
        self.db.commit()
        self.log("procura", "job_created", {"text": text}, jid)
        return jid

    def job(self, jid: str) -> dict | None:
        r = self.db.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["brief"] = json.loads(d["brief"] or "{}")
        return d

    def jobs(self) -> list[dict]:
        return [self.job(r["id"]) for r in self.db.execute("SELECT id FROM jobs ORDER BY created_at")]

    def set_job(self, jid: str, **fields):
        sets = ", ".join(f"{k}=?" for k in fields)
        vals = [json.dumps(v) if isinstance(v, (dict, list)) else v for v in fields.values()]
        self.db.execute(f"UPDATE jobs SET {sets} WHERE id=?", (*vals, jid))
        self.db.commit()

    # ---------- steps ----------
    def add_step(self, jid: str, seq: int, skill: str, goal: str, inputs: dict) -> str:
        sid = new_id("S")
        self.db.execute(
            "INSERT INTO steps(id, job_id, seq, skill, goal, inputs) VALUES (?,?,?,?,?,?)",
            (sid, jid, seq, skill, goal, json.dumps(inputs)),
        )
        self.db.commit()
        return sid

    def steps(self, jid: str) -> list[dict]:
        out = []
        for r in self.db.execute("SELECT * FROM steps WHERE job_id=? ORDER BY seq", (jid,)):
            d = dict(r)
            d["inputs"] = json.loads(d["inputs"] or "{}")
            d["result"] = json.loads(d["result"]) if d["result"] else None
            out.append(d)
        return out

    def set_step(self, sid: str, **fields):
        sets = ", ".join(f"{k}=?" for k in fields)
        vals = [json.dumps(v, default=str) if isinstance(v, (dict, list)) else v for v in fields.values()]
        self.db.execute(f"UPDATE steps SET {sets} WHERE id=?", (*vals, sid))
        self.db.commit()

    # ---------- actions (idempotent) ----------
    def propose_action(self, jid: str, step_id: str | None, idem_key: str, kind: str,
                       action_class: str, payload: dict) -> tuple[str, bool]:
        """Returns (action_id, created). If the key already exists, nothing new is made."""
        existing = self.db.execute("SELECT id FROM actions WHERE idem_key=?", (idem_key,)).fetchone()
        if existing:
            self.log("procura", "duplicate_action_skipped", {"idem_key": idem_key}, jid)
            return existing["id"], False
        aid = new_id("A")
        status = "pending_approval" if action_class == "irreversible" else "approved"
        job = self.job(jid)
        self.db.execute(
            "INSERT INTO actions(id, job_id, step_id, idem_key, kind, action_class, payload, status, created_at, created_day)"
            " VALUES (?,?,?,?,?,?,?,?,?,?)",
            (aid, jid, step_id, idem_key, kind, action_class, json.dumps(payload), status, now(),
             job["sim_day"] if job else 0),
        )
        self.db.commit()
        self.log("procura", "action_proposed", {"action_id": aid, "kind": kind, "class": action_class}, jid)
        return aid, True

    def action(self, aid: str) -> dict | None:
        r = self.db.execute("SELECT * FROM actions WHERE id=?", (aid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["payload"] = json.loads(d["payload"])
        return d

    def actions(self, jid: str | None = None, status: str | None = None) -> list[dict]:
        q, args = "SELECT id FROM actions WHERE 1=1", []
        if jid:
            q += " AND job_id=?"; args.append(jid)
        if status:
            q += " AND status=?"; args.append(status)
        return [self.action(r["id"]) for r in self.db.execute(q + " ORDER BY created_at", args)]

    def set_action(self, aid: str, **fields):
        sets = ", ".join(f"{k}=?" for k in fields)
        self.db.execute(f"UPDATE actions SET {sets} WHERE id=?", (*fields.values(), aid))
        self.db.commit()

    # ---------- conflicts ----------
    def open_conflict(self, jid: str, summary: str, details: dict) -> str:
        same = self.db.execute("SELECT id FROM conflicts WHERE job_id=? AND summary=? AND status='open'",
                               (jid, summary)).fetchone()
        if same:
            return same["id"]
        cid = new_id("C")
        self.db.execute("INSERT INTO conflicts(id, job_id, summary, details) VALUES (?,?,?,?)",
                        (cid, jid, summary, json.dumps(details, default=str)))
        self.db.commit()
        self.log("verifier", "conflict_opened", {"conflict_id": cid, "summary": summary}, jid)
        return cid

    def resolve_conflict(self, cid: str, note: str):
        c = self.db.execute("SELECT * FROM conflicts WHERE id=?", (cid,)).fetchone()
        if c and c["status"] == "open":
            self.db.execute("UPDATE conflicts SET status='resolved' WHERE id=?", (cid,))
            self.db.commit()
            self.log("verifier", "conflict_resolved", {"conflict_id": cid, "summary": c["summary"], "note": note}, c["job_id"])

    def resolve_conflicts(self, jid: str, keep_summaries: set[str], note: str):
        for c in self.conflicts(jid):
            if c["status"] == "open" and c["summary"] not in keep_summaries:
                self.db.execute("UPDATE conflicts SET status='resolved' WHERE id=?", (c["id"],))
                self.log("verifier", "conflict_resolved", {"conflict_id": c["id"], "summary": c["summary"], "note": note}, jid)
        self.db.commit()

    def conflicts(self, jid: str) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM conflicts WHERE job_id=?", (jid,))]

    # ---------- plan versions ----------
    def snapshot_plan(self, jid: str, reason: str) -> int:
        steps = [{"seq": s["seq"], "skill": s["skill"], "goal": s["goal"]} for s in self.steps(jid)]
        prev = self.plan_versions(jid)
        if prev and prev[-1]["steps"] == steps:
            return prev[-1]["version"]
        v = len(prev) + 1
        self.db.execute("INSERT INTO plan_versions(job_id, version, day, steps, reason, at) VALUES (?,?,?,?,?,?)",
                        (jid, v, self.job(jid)["sim_day"], json.dumps(steps), reason, now()))
        self.db.commit()
        if v > 1:
            added = [s["goal"] for s in steps if s not in prev[-1]["steps"]]
            self.log("conductor", "plan_updated", {"version": v, "reason": reason, "added": added}, jid)
        return v

    def plan_versions(self, jid: str) -> list[dict]:
        out = []
        for r in self.db.execute("SELECT * FROM plan_versions WHERE job_id=? ORDER BY version", (jid,)):
            d = dict(r)
            d["steps"] = json.loads(d["steps"])
            out.append(d)
        return out

    # ---------- settings ----------
    def get_setting(self, key: str, default=None):
        r = self.db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(r["value"]) if r else default

    def set_setting(self, key: str, value):
        self.db.execute("INSERT INTO settings(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, json.dumps(value)))
        self.db.commit()

    # ---------- decisions (versioned) ----------
    def decisions(self, jid: str) -> list[dict]:
        out = []
        for r in self.db.execute("SELECT * FROM decisions WHERE job_id=? ORDER BY version", (jid,)):
            d = dict(r)
            d["evidence"] = json.loads(d["evidence"] or "[]")
            out.append(d)
        return out

    def add_decision(self, jid: str, vendor: str | None, amount: int | None, reason: str, cause: str,
                     evidence: list, day: int | None) -> dict | None:
        """Stores a new version only when the decision actually changed."""
        prev = self.decisions(jid)
        if prev and prev[-1]["vendor"] == vendor and prev[-1]["amount_usd"] == amount:
            return None
        did = new_id("D")
        v = len(prev) + 1
        self.db.execute("INSERT INTO decisions(id, job_id, version, day, vendor, amount_usd, reason, cause, evidence, at)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (did, jid, v, day, vendor, amount, reason, cause, json.dumps(evidence, default=str), now()))
        self.db.commit()
        self.log("verifier", "decision_changed" if prev else "decision_made",
                 {"version": v, "vendor": vendor, "amount_usd": amount, "cause": cause,
                  "from": prev[-1]["vendor"] if prev else None}, jid)
        return {"version": v, "vendor": vendor}

    # ---------- events ----------
    def add_event(self, kind: str, payload: dict, job_id: str | None = None, sim_day: int | None = None) -> str:
        eid = new_id("E")
        self.db.execute("INSERT INTO events(id, job_id, sim_day, kind, payload) VALUES (?,?,?,?,?)",
                        (eid, job_id, sim_day, kind, json.dumps(payload)))
        self.db.commit()
        self.log("world", "event", {"event_id": eid, "kind": kind, **payload}, job_id)
        return eid

    def pending_events(self, jid: str) -> list[dict]:
        """Events for this job (or for everyone) that this job hasn't handled yet."""
        rows = self.db.execute(
            "SELECT * FROM events WHERE (job_id=? OR job_id IS NULL) AND id NOT IN "
            "(SELECT event_id FROM event_seen WHERE job_id=?) ORDER BY rowid", (jid, jid))
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"] or "{}")
            out.append(d)
        return out

    def mark_event(self, eid: str, jid: str):
        self.db.execute("INSERT OR IGNORE INTO event_seen(event_id, job_id) VALUES (?,?)", (eid, jid))
        self.db.commit()

    # ---------- record updates (the live copy of logs like the submittal log) ----------
    def update_record(self, record_type: str, record_id: str, field: str, value, source: str,
                      sim_day: int | None = None, job_id: str | None = None):
        self.db.execute(
            "INSERT INTO record_updates(record_type, record_id, field, value, source, sim_day, at)"
            " VALUES (?,?,?,?,?,?,?)", (record_type, record_id, field, str(value), source, sim_day, now()))
        self.db.commit()
        self.log("procura", "record_updated", {"record": f"{record_type}/{record_id}", "field": field,
                                               "value": value, "source": source}, job_id)

    def record_overlay(self, record_type: str) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in self.db.execute("SELECT * FROM record_updates WHERE record_type=? ORDER BY seq", (record_type,)):
            out.setdefault(r["record_id"], {})[r["field"]] = r["value"]
        return out

    def record_history(self, record_type: str) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM record_updates WHERE record_type=? ORDER BY seq", (record_type,))]
