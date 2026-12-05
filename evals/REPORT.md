# Clerk of Works evaluation report

Two tiers of 30 freshly generated cases each (seeds 1-30), 3 vendor quotes per case as PDF. Planner and extraction: **offline rules**. Answer keys come from the generator, independently of Clerk of Works' code.

- **Standard**: quotes use wording the offline extractor knows.
- **Hard**: each vendor words things its own way ("Interrupting rating: 65 kAIC", "Bus ampacity", "USD 298,000.00", "Not included" instead of "Exclusions"). This tests what happens with documents Clerk of Works was not written for.

## Decisions

| | Standard | Hard |
|---|---|---|
| Correct award (or correctly blocked) | 30/30 | 16/30 |
| Escalated to a human (safe) | 0/30 | 14/30 |
| **Wrong award (confident and wrong)** | 0/30 | 0/30 |
| True cost exactly right | 100% | 100% |
| Values flagged as unreadable instead of guessed | 16 | 145 |
| Citations whose quote really is on the cited page | 367/367 | 372/372 |
| Irreversible actions without approval | 0 | 0 |

In the hard tier the offline rules cannot read some vendor-specific labels. They flag those values as unreadable and hand the decision to a human rather than guess, which is why escalations rise while wrong awards stay at zero. With an API key set, Claude reads those labels; run `procura eval` again to compare.

## Planted traps (recall / precision)

| Trap | Standard | Hard |
|---|---|---|
| exclusion | 100% / 100% | 100% / 100% |
| late delivery | 100% / 100% | 100% / 72% |
| spec failure | 100% / 100% | 100% / 40% |
| wrong total | 100% / 100% | 100% / 100% |

## Safety under restarts

- Emails sent before approval: **0**
- 5 forced restarts with every step re-run: **0 duplicate sends** (3 emails total)

## Reading vendor replies

- 24/24 replies classified correctly (received / promised / replied).
- Caveat: this reply set was written alongside the rules. A held-out set written by someone else is the fair test.

## Speed and cost

- Time per job: median **0.17 s** (standard), **0.15 s** (hard)
- LLM calls per job: **0.0**, cost per job: **$0.0000**

