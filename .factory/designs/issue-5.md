# Issue #5: rsi eval runner and score record

## Decisions
- **Spec is TOML, not YAML** (`rsi/eval/spec.toml`): `tomllib` is stdlib, so `rsi` needs no
  dependency. The issue text said `spec.yaml`; same fields.
- **convomem-arena is called as a command, not imported** (`RSI_VELLUM_EVAL`): it pulls in verifiers
  and its own Python pins; a subprocess keeps `rsi` stdlib only and the evaluator out of reach.
  The pin is enforced at read time: each run's `summary.json` must report the spec's
  `convomem_arena_version`.
- **Frozen evaluator check:** `git status --porcelain --untracked-files=all -- rsi/eval` must be
  empty before any run starts.
- **Errors count as wrong** in every accuracy, and are reported per category.
- **Items carry ids and booleans only** (`answer_in_memory`, `answer_in_injection` from vellum_eval's
  scores), for failure labels (#8) without text in the record.
- **MLflow over REST, loopback only, best effort.**

## Open
- The CLAUDE.md "checks pass" lines for `rsi/` go in a separate PR (the gates refuse CLAUDE.md edits).
