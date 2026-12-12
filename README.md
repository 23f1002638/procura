# Clerk of Works

![CI](https://github.com/23f1002638/procura/actions/workflows/ci.yml/badge.svg)

**A general-purpose construction job agent, built for Kaya AI's Grand Challenge (Track 01: Amber General Intelligence).**

Give Clerk of Works a job in plain English. It plans the steps, gathers context, calls specialist agents, checks their work against each other, asks a human before anything irreversible, keeps going over days, and reports every morning on what's done, what's blocked and what's next.

> The name comes from the clerk of works, the person on a building site who checks the work, keeps the records and chases what's late. The command and Python package are still called `procura`.

> All project data in `data/project_alpha` is synthetic and made for this hackathon. No real vendors, prices or people.

## Results at a glance

| What we measured (60 generated cases, 180 PDF quotes, offline rules, no API key) | Result |
| --- | --- |
| Wrong supplier awarded with confidence | **0 / 60** |
| Standard cases decided correctly | **30 / 30** |
| Hard cases (unfamiliar wording): correct / safely handed to a human | **16 / 14** |
| Citations whose quoted text is really on the cited page | **739 / 739** |
| Irreversible actions taken without approval | **0** |
| Duplicate sends across 5 forced restarts | **0** |
| Simultaneous approvals of one action executed | **exactly once** (tested) |
| Cost per job / median time per job | **$0.00 / 0.17 s** |

Full method and numbers: [`evals/REPORT.md`](evals/REPORT.md). Reproduce with `procura eval`.

## Architecture

```mermaid
flowchart LR
    PM([Project manager<br/>web app · WhatsApp mock · voice]) -->|plain-English job| P[Planner<br/>rules or local LLM]
    Amber([Amber / any MCP client]) -->|10 MCP tools| P
    P -->|plan of registered skills only| E[Engine<br/>conductor loop]
    R[(Skill registry<br/>skills/*.yaml + learned)] --> P
    E --> S[Specialists<br/>bids · spec · schedule · replies<br/>maths in code]
    E --> X[PDF extraction<br/>every value page-verified]
    E --> RC[Recipes<br/>safe load/join/compare<br/>for new questions]
    S & X & RC --> V{Verify<br/>cross-check}
    V -->|disagreement| C[Conflict ticket]
    V -->|irreversible?| POL{Policy<br/>PO always asks<br/>two-person rule}
    POL -->|ask| A[Approval inbox]
    A -->|approved once,<br/>idempotency key| ACT[Act: email · RFI · PO]
    E <--> DB[(SQLite: jobs, steps, actions,<br/>decisions v1→v2, events, ledger)]
    EV([Events: replies, slips,<br/>price change, restart]) --> E
```

## Design decisions

| Decision | Why | Trade-off we accepted |
| --- | --- | --- |
| The LLM plans and reads; **code decides and does the maths** | A model can misread; it must never mis-add or mis-award | Fewer "clever" free-form answers |
| **Every extracted value must appear word for word on its cited page** | Makes hallucinated evidence impossible to pass through | Some real values get flagged and go to a human |
| **Escalate instead of guess** below 0.7 confidence | A wrong $300,000 order is worse than a slow one | More questions to the PM in hard cases (14/30) |
| New questions are answered with **recipes as data**, never generated code | Safe to run, auditable, saveable as a skill | Limited to the building blocks provided |
| **Idempotency key per action** + state saved after every step | Restarts and double-clicks never repeat a send | A little more bookkeeping in the store |
| Purchase orders **locked to "ask"** in the engine, not the UI | Policy can't be bypassed through the API or MCP | No fully hands-off ordering, by design |
| Runs on a **free local model** (Ollama) or no model at all | Zero cost; project data never leaves the machine | Smaller model than a cloud API |

## Known limitations (and what we'd do next)

- **Hard-tier precision:** on unfamiliar wording the offline rules over-flag spec failures (40% precision) and late deliveries (72%). They never under-flag, so nothing unsafe gets through, but the PM sees false alarms. Next: run the same eval with a stronger model reading the PDFs and publish the comparison.
- **Reply classifier:** 24/24 on replies written alongside the rules; a held-out set written by someone else is the fair test.
- **Single-process server:** API calls are serialised for safety, which is right for a site team but not for hundreds of concurrent users. Next: Postgres with row-level locking.
- **Simulated integrations:** mailbox, WhatsApp and the scheduler are mocks driven by `data/project_alpha/events`; the interfaces are the same ones a real connector would use.

## Five-minute tour for reviewers

| To see | Look at |
| --- | --- |
| The conductor loop, approvals, events, restart safety | `src/procura/engine.py` (`run`, `approve`, `_execute`, `_handle_events`) |
| How a value is proven against its page | `src/procura/extract.py` |
| The award rule shared by live jobs and what-ifs | `src/procura/decide.py`, `src/procura/whatif.py` |
| Policy enforcement (PO lock, two-person rule) | `src/procura/policy.py`, `tests/test_policy.py` |
| Answering questions it was never built for | `src/procura/recipes.py`, `tests/test_usp.py` |
| Race-condition and restart tests | `tests/test_hardening.py`, `tests/test_engine.py` |
| Evaluation harness and answer keys | `src/procura/evals/`, `evals/REPORT.md` |

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
procura demo        # runs the full scripted demo (works offline, no API key needed)
pytest              # safety and behaviour tests
```

Optional: copy `.env.example` to `.env` and add `ANTHROPIC_API_KEY` to let Claude plan jobs from the skill registry. Without a key, an offline planner is used.

## Job workspace

```bash
procura ui          # landing page at http://localhost:8501, workspace at /app
```

A single-page workspace (FastAPI + Bootstrap 5, all assets bundled, works offline):

- **Jobs:** plain-English job in, brief to confirm, then a step-by-step pipeline. Every finding shows its evidence state, the exact quote and source chips (file, page, clause, row). Bid, compliance and schedule tables. Conflicts are called out.
- **Mock WhatsApp phone:** approvals arrive as chat messages with Approve / Decline. Nothing irreversible happens without a yes.
- **Daily report:** done, blockers, next 24 hours, learnings, per job.
- **Ledger:** every step, specialist call, approval, action and event.
- **Next day** simulates time passing (replies, slips, failures). **Restart agent** kills the agent and resumes from saved state without repeating anything.

## Free and private: run the AI on your own computer

Clerk of Works works with no AI model at all (built-in rules), and gets smarter with one. The default is a **free, open
model running locally through [Ollama](https://ollama.com)**: no API key, no cost, and no project data leaves the
machine, which suits owners and government projects that can't use a public cloud.

```bash
# 1. install Ollama from ollama.com (or: brew install ollama), then:
ollama pull qwen2.5:3b      # ~2 GB; for sharper answers use qwen2.5:7b and set OLLAMA_MODEL=qwen2.5:7b in .env
# 2. run Clerk of Works as usual; it finds Ollama automatically
procura ui
```

How the model is used, and kept honest:
- Known job types use the built-in rules (exact, instant). The model plans jobs the rules don't recognise and drafts
  new skills; its plans may only use registered skills and its recipes only the safe building blocks.
- PDF reading: the model reads first; every value must still be found word for word on the cited page, and anything
  it misses or gets wrong is filled from the built-in rules (also page-checked).
- `PROCURA_LLM` = `auto` | `ollama` | `anthropic` | `off`. Claude is supported too if you add an API key.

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
| `what_if` | Simulate a deadline/budget/vendor change; read-only |
| `decision_history` | Every version of the recommendation and what caused it |
| `job_state` | The job's full saved state, as used to resume after a restart |
| `job_ledger` | Every step, specialist call, approval and action |

## What makes Clerk of Works different

1. **Clarification loop (RFIs).** When the cheapest vendor misses the spec, Clerk of Works drafts a question to that vendor
   (for approval) and holds the order. The reply ("65 kA for +$9,000") becomes evidence, the bids are re-checked and
   the decision can change. Silent vendors time out after 3 days; replies to questions never asked are not trusted.
2. **Decision history.** Every recommendation is versioned with its cause and evidence:
   v1 Vendor B $347,000 (initial analysis) → v2 Vendor A $331,000 (Vendor A replied: 65 kA, +$9,000).
   A pending order to the old vendor is withdrawn automatically; an order already issued raises a conflict instead.
3. **What-if simulator.** Change the deadline, budget or leave vendors out and see how the award would change,
   vendor by vendor. Same decision rule as the live job (`decide.py`); the real job is never touched.
4. **Solves jobs it was never built for.** For a new question ("Which deliveries next week clash with the crane
   schedule?") Clerk of Works combines safe building blocks (load, window, join, time overlap, select) over the project's
   tables, shows its working, cites the exact rows, and offers to save the recipe as a new skill. Recipes are data,
   never generated code. Truly out-of-scope jobs still get an honest "no skill for this".

5. **Skill Builder.** Anyone can teach Clerk of Works a new kind of job without code: describe it in plain English, check
   the drafted steps (or build them from dropdowns), test them on the project's real tables with row-level sources,
   and save. The planner uses the new skill for matching jobs from then on.
6. **Approval rules.** The PM decides what Clerk of Works may do alone (chase emails, vendor questions, saving skills).
   Everything starts at "ask me"; every automatic action is logged with the rule that allowed it. Purchase orders are
   locked to "ask" in the engine itself: they commit money and cannot be undone.
7. **Voice.** Speak a job into any message box, approve or decline by voice ("approve"), and have the morning report
   read aloud. Uses the browser's built-in speech (Chrome/Edge), so it needs no extra service or key.

8. **Finds context and says what's missing.** Every job starts by searching the mailbox, documents and logs for
   what's relevant (citing each email) and listing gaps in plain words: an unreadable quote, no spec, no budget,
   a late submittal with no vendor contact.
9. **The week the brief describes.** Late replies, slipped dates, a **price change after the quote** (new decision
   version, or a conflict if already ordered), a **missing document** (vendor left out, resend drafted, withdrawn when
   the file returns), an **approver on leave** (escalated to a named backup, with reminders), tool failures and restarts.
10. **Watches the delivery.** Approving the order grows the plan (v2) with a delivery watch that tracks expected vs
    required-on-site and drafts an expedite request the moment a delay makes it late.
11. **Saved state you can see.** Each job's full resumable state (plan versions, steps, actions with idempotency keys,
    decisions, records, rules) opens in the app and downloads as JSON; also the `job_state` MCP tool.

## Reading documents

Vendor quotes and spec sections are read straight from PDF (`src/procura/extract.py`):

- With `ANTHROPIC_API_KEY`, Claude extracts any layout. Without it, offline rules handle common quote wording.
- **Every value is checked against the page it claims to come from.** If the exact text isn't on that page, the value is dropped and flagged for a human, never guessed.
- Quote totals are re-added in code; a total that doesn't match its line items is flagged.
- Results are cached in `data/<project>/extracted/` (keyed by file hash).

```bash
procura extract data/project_alpha/docs/VendorA_quote.pdf
procura extract data/project_alpha/docs/Spec_26_23_00.pdf spec
```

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
data/project_alpha/     synthetic sample project (PDF quotes + spec in docs/, logs, schedule, events)
scripts/                make_sample_pdfs.py rebuilds the sample PDFs
src/procura/
  models.py             shared JSON envelope
  store.py              SQLite job state, actions (idempotent), conflicts, events, ledger
  planner.py            LLM planner + offline fallback; says honestly when no skill fits
  engine.py             the conductor loop, approvals, events, restart-safe
  registry.py           loads skills/*.yaml plus skills learned per database
  recipes.py            safe table recipes (load/join/filter/compare) for questions no skill covers
  extract.py            PDF reading (PyMuPDF) with page-quote verification
  policy.py             approval rules: PO always asks, two-person rule for "automatic"
  whatif.py             what-if comparisons (price, date, spec changes)
  insights.py           groups unanswered questions so the team sees what to build next
  llm.py, meter.py      model client (Ollama / Claude / off) and cost meter
  specialists/          the specialist functions (maths in code)
  report.py             daily report
  ui.py, static/        FastAPI JSON API + single-page workspace (API calls serialised)
  mcp_server.py         MCP server (10 tools)
  cli.py, demo.py       command line + scripted demo
tests/                  55 behaviour tests (pytest), run by GitHub Actions on every push
.github/workflows/      CI: ruff + pytest on Python 3.10 and 3.12, offline (no key needed)
```

## Evaluation

```bash
procura eval        # 2 tiers x 30 freshly generated cases + safety + reply tests -> evals/REPORT.md
```

Cases are generated at run time with random vendors, prices, ratings, delivery times, exclusions and wrong totals,
written as PDFs in three layouts. The **hard** tier words each quote differently (e.g. "Interrupting rating: 65 kAIC",
"USD 298,000.00", "Not included"). Answer keys come from the generator, not from Clerk of Works.

Latest offline run (no API key, 60 cases, 180 quotes): **0 wrong awards**, 0 unapproved actions, 0 duplicate sends
across 5 forced restarts, 739/739 citations verified on the cited page. In the hard tier, 14/30 cases were escalated
to a human because the offline rules could not read some labels; see [`evals/REPORT.md`](evals/REPORT.md).

## Models, cost, speed

- AI model: a free local model via Ollama (default `qwen2.5:3b`), or Claude if an API key is set, or none (built-in rules).
- Document extraction: Claude (same model) when a key is set; offline rules otherwise. Checks and maths are always code.
- Specialists: deterministic code.
- Cost and time per job (offline rules, measured by `procura eval`): median 0.17 s per job, 0 LLM calls, $0.00. See [`evals/REPORT.md`](evals/REPORT.md).

## Data

How the sample data was built: see `data/project_alpha/README.md`.

## Status

Working: job loop, approvals, idempotency, restart, events over simulated days, conflict detection, daily report, MCP server, tests.
Working: PDF extraction with page-level evidence checks.
Working: vendor replies update a live submittal log (received / promised / replied); silent vendors get one second reminder (with approval).
Working: job workspace with mock WhatsApp approvals (`procura ui`).
Working: evaluation harness with generated cases, cost meter.
Working: approval rules with a two-person rule; concurrent API calls serialised so a double-click never executes an action twice (tested).
Next: run the evaluation with Claude (API key) and compare to the offline rules.
