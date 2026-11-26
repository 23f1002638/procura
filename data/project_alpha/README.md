# Project Alpha (synthetic sample data)

A fictional US data center build, made for this hackathon. Every vendor, price, email and person is invented and marked "(sample)" or uses a `.test` email domain.

| File | What it is | Planted traps |
| --- | --- | --- |
| `project.json` | Dates, packages, budget, required-on-site dates | |
| `spec_switchgear.json` | Mandatory requirements from a synthetic spec section | |
| `bids/*.json` | Structured bids (stand-ins for PDF quotes, with page numbers) | A: freight excluded, 50 kA (needs 65), short warranty. C: startup excluded, 22-week delivery (late) |
| `submittals.csv` | Submittal log | 3 submittals 7+ days late, 1 with zero schedule float |
| `schedule.csv` | Activities, dates, float | |
| `mailbox.json` | Project inbox | |
| `deliveries.csv`, `crane.csv` | For the "never built for" job | Crane and delivery clash on 7-8 Dec |
| `events.json` | What happens on each simulated day | Tool failure, late replies, a date slip |

Spec values are modelled on public manufacturer data sheets for 480 V low-voltage switchgear; numbers are illustrative.
