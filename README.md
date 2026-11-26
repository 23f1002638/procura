# Procura

**A general-purpose construction job agent, built for Kaya AI's Grand Challenge (Track 01: Amber General Intelligence).**

Give Procura a job in plain English. It plans the steps, gathers context, calls specialist agents, checks their work against each other, asks a human before anything irreversible, keeps going over days, and reports every morning on what's done, what's blocked and what's next.

> All project data in `data/project_alpha` is synthetic and made for this hackathon. No real vendors, prices or people.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
procura demo        # runs the full scripted demo (works offline, no API key needed)
pytest              # safety and behaviour tests
```

Optional: copy `.env.example` to `.env` and add `ANTHROPIC_API_KEY` to let Claude plan jobs from the skill registry. Without a key, an offline planner is used.

## Use it from Amber (MCP)

```bash
procura-mcp         # stdio MCP server
```

Example client config:

```json
{ "mcpServers": { "procura": { "command": "procura-mcp" } } }
```

| Tool | What it does |
| --- | --- |
| `start_job` | Plain-English job in, structured brief + plan out (for confirmation) |
| `confirm_brief` | Starts the job |
| `job_status` | Plan, step status, pending approvals, open conflicts |
| `approve_action` | Approve or reject one irreversible action |
| `send_event` | Something happened: `reply_received`, `date_slipped`, `new_document`, `tool_failure` |
| `advance_day` | Simulation: move forward one day, replay scripted events |
| `daily_report` | Done, blockers, next 24 hours, learnings |
| `job_ledger` | Every step, specialist call, approval and action |

## How it works

```
Job (plain English) -> brief confirmed by a human
  -> plan (skills picked from skills/*.yaml)
  -> specialists run (bid_compare, spec_compliance, schedule_check, followup_writer, mocks)
  -> verify (cross-check; disagreements become conflict tickets, never averages)
  -> irreversible actions wait in the approval inbox
  -> act once (idempotency keys) -> log -> daily report
Events (late replies, slipped dates, tool failures) wake the job; only affected checks re-run.
State is saved to SQLite after every step, so a restart resumes where it stopped.
```

### Safety rules

| Action | Rule |
| --- | --- |
| Read (files, mailbox, schedule) | Runs on its own, logged |
| Draft (emails, comparisons) | Runs on its own, marked draft |
| Irreversible (send email, issue PO) | Waits for approval; executes exactly once |
| Invent vendors, models or sources | Not allowed |

Every result uses one JSON envelope (`src/procura/models.py`) with `findings`, `sources`, `confidence` and `needs_human`. Confidence below 0.7 or missing/contradicted evidence always goes to a human.

## Project layout

```
skills/                 skill registry: one YAML per specialist
data/project_alpha/     synthetic sample project (bids, spec, logs, schedule, events)
src/procura/
  models.py             shared JSON envelope
  store.py              SQLite job state, actions (idempotent), conflicts, events, ledger
  planner.py            LLM planner + offline fallback; says honestly when no skill fits
  engine.py             the conductor loop, approvals, events, restart-safe
  specialists/          the specialist functions (maths in code)
  report.py             daily report
  mcp_server.py         MCP server
  cli.py, demo.py       command line + scripted demo
tests/                  behaviour tests
```

## Models, cost, speed

- Planner: Claude (`PROCURA_MODEL`, default `claude-sonnet-4-5`) when a key is set; offline planner otherwise.
- Specialists: deterministic code today; LLM extraction from PDFs is next.
- Cost and time per job: to be measured and reported here before submission.

## Data

How the sample data was built: see `data/project_alpha/README.md`.

## Status

Working: job loop, approvals, idempotency, restart, events over simulated days, conflict detection, daily report, MCP server, tests.
Next: PDF extraction for bids/specs, reply handling that updates the submittal log, job workspace UI, mock WhatsApp approvals, accuracy test set.
