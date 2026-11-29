# Issue #8: failure labels

## Decisions
- Labels come from the per-question booleans `vellum_eval` already writes to `scores.jsonl`
  (`answer_in_memory`, `answer_in_injection`, `injected_count`, from `contains_answer` over concept
  pages and injected sections). No new instance calls, no MLflow trace parsing, no LLM.
- Non-fact categories (`abstention`, `preferences`) have no answer string to look for: abstention
  splits into `over_injection` / `no_memory` by `injected_count`; other non-fact categories into
  `answer_miss` / `no_memory`. Two labels beyond the issue's four (`no_memory`, `error`) keep every
  wrong answer labelled.
- `diagnose` reads the newest vellum_eval run in each (persona, seed) folder, the same one the record
  read. It is not in the frozen paths: labels don't affect scores or the gate.

## Open
- MLflow span details (chosen sections from `memory.v3.retrieve`) would sharpen `retrieval_miss`;
  a follow-up once traces are recorded per eval question.
