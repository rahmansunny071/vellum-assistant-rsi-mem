# Issue #7: Stage A snapshot cache

## Decisions
- The cache lives in `rsi`, not in convomem-arena: `vellum_eval` already reuses a snapshot it finds
  in `<out>/snapshots/` with `--reuse-snapshot`, so the runner seeds that folder from
  `~/.vellum-rsi/cache/snapshots/<key>/` (hardlink, else copy) and stores new snapshots after a run.
  No evaluator change.
- Key: persona, seed, categories, per_category, history_size, max_evidence (they fix the history),
  the candidate's write-path signature, the `--source` commit and the clean bundle's SHA-256. The
  issue's "(history id, write-path config hash, git sha)" plus the bundle the build starts from.
- A dirty `--source` (code areas) disables the cache instead of guessing a key.
- Entries are never overwritten; a store goes through a temp folder and a rename.
- `memory.v2.consolidation_prompt_path` joins the refused prompt keys (review note on #9).
