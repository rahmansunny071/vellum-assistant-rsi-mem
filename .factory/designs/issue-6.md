# Issue #6: rsi compare and the baseline pointer

## Decisions
- Gate settings live in the spec (`[gate]`: margin 0.05, noise_floor 0.02, min_seeds 2), so they are
  part of the spec hash and can't be loosened per run.
- Pairing by (persona, seed, question id); unpaired questions are ignored and counted. Errors count
  as wrong (`accuracy_table`).
- Noise band per category: max(noise_floor, max minus min of the baseline's per-seed accuracy).
  The target must clear max(margin, its own band), so one lucky answer on a small slice can't
  promote (review finding). A category missing from the candidate and a record whose spec doesn't
  re-hash to its `spec_hash` are refused.
- `gate.py` joins the frozen paths: the promotion contract changes only in its own PR.
- `baseline.json`: `{current, history}`; `set` refuses test-split records and a spec change;
  `rollback` pops the history. Written atomically (tmp file, then rename).
- Exit codes: 0 PROMOTE, 1 REJECT, 2 refused.

## Open
- The first real baseline (dev, 3 seeds) runs on the maintainer's Mac; its aggregates go into
  `docs/vellum-rsi-plan.md` "M4 results" in a follow-up, and then #6 closes.
- With 2 questions per category per persona, a seed has 6 questions per category, so the noise band
  will be wide. Raising `per_category` is a spec change for its own PR once run times are known.
