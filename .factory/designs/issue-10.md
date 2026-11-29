# Issue #10: GEPA on the selector prompt

## Decisions
- Dependency: `gepa==0.1.4` (MIT, released 2026-07-15, base install has no dependencies), in the
  `gepa` extra and the dev group so its tests always run. `gepa.optimize` with a custom adapter;
  not `optimize_anything` (that is #12).
- Task = (persona, seed) of the spec's dev slice, score = judged accuracy (errors wrong). trainset =
  valset = all dev tasks: the slice is small and the test split is the real hold-out.
- Each proposal is written as a candidate folder (`gepa-<surface>-<sha12>`) and scored through
  `VellumEvalRunner` with the candidate overlay, exactly like `rsi eval --candidate`.
- Feedback: wrong answers with labels from `rsi diagnose`, question, gold, reply (clipped to 600
  characters, 8 examples). Raw text goes only to a local reflection model (`LocalLM` refuses
  non-loopback URLs).
- Budget: `max_metric_calls` plus GEPA's `TimeoutStopCondition`; resume through `evals.jsonl` and
  GEPA's `run_dir` state.
- Seed prompt: Vellum's bundled selector prompt read with `bun` from `resolveSelectorPrompt(null, ...)`
  in the source checkout, so it never drifts from the shipped text.
- Only read-path surfaces (selector, router): write-path ones need Stage A per proposal (#11).

## Open
- The real run on the Mac and its aggregates in `docs/vellum-rsi-plan.md`; #10 closes after that.
