# Issue #12: optimize_anything over the memory retrieval config

## Decisions
- Search space: the memory-v3 read-path keys that `resolveV3Tuning` reads from config
  (`v3/tuning-profile.ts`): `hotSet.k`, `freshSet.k`, `needleK`, `denseK`, `replyQueryK`,
  `spanQueryK`, `selectorEnabled`, `edge.seedCount`, `edge.perSeed`, `edge.cap` and
  `learnedEdges.cap`. All of them are settable today, so no Vellum change is needed.
- Bounds (`SPACE` in `rsi/src/rsi/retrieval_opt.py`) sit inside the Zod schema
  (`config/schemas/memory-v3.ts`) and around its defaults. A proposal outside them, with unknown
  keys or with wrong types scores 0 and is not run.
- Left out for now: the substrate keys (`dense_weight`, `sparse_weight`, `bm25_k1`, `bm25_b`,
  `ann_candidate_limit`). They are retrieval knobs, but `rsi.candidate` classes every
  `memory.substrate.*` key as write path, which means Stage A per trial. Re-classing them
  safely needs a check that nothing at write time reads them. That belongs with #13.
- Two methods share one evaluator, cache and bounds: GEPA's `optimize_anything` (gepa 0.1.4,
  already pinned) with the local reflection model, and a seeded random search as the baseline
  the issue asks for. GEPA runs with `parallel=False` because one test instance can't take
  concurrent evals.
- `rsi optimize` reuses the dev-only setup and the evaluator of `rsi gepa` (`_dev_tasks`,
  `_dev_evaluate` in `cli.py`).

## Open
- The first run on the Mac. Vellum only uses the configured v3 values once memory has 10
  concept pages; if the eval slice builds fewer, every candidate scores the same, and the slice
  or history size has to grow first.
