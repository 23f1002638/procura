# Project Alpha (synthetic sample data)

A fictional US data center build, made for this hackathon. Every vendor, price, email and person is invented and marked "(sample)" or uses a `.test` email domain.

| File | What it is | Planted traps |
| --- | --- | --- |
| `project.json` | Dates, packages, budget, required-on-site dates | |
| `spec_switchgear.json` | Mandatory requirements from a synthetic spec section | |
| `docs/*.pdf` | 3 vendor quotes in different styles + spec section 26 23 00 (built by `scripts/make_sample_pdfs.py`) | A: freight excluded, 50 kA (needs 65), short warranty. C: startup excluded, 22-week delivery (late) |
| `submittals.csv` | Submittal log | 3 submittals 7+ days late, 1 with zero schedule float |
| `schedule.csv` | Activities, dates, float | |
| `mailbox.json` | Project inbox | |
| `deliveries.csv`, `crane.csv` | For the "never built for" job | Crane and delivery clash on 7-8 Dec |
| `events.json` | What happens on each simulated day | Tool failure, late replies, a date slip |

Spec values are modelled on public manufacturer data sheets for 480 V low-voltage switchgear; numbers are illustrative.

`bids/*.json` are hand-written answer keys for the same quotes; tests compare the PDF extraction against them.
