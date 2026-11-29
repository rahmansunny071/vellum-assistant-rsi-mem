# Issue #9: candidates

## Decisions
- `candidate.toml` (TOML, stdlib) instead of the issue's `candidate.yaml`.
- Apply and restore happen in `vellum_eval` (convomem-arena#49 overlay), not in `rsi`: every build
  restores the clean bundle over the workspace, which would wipe config or files applied by hand
  beforehand. "Restore" is that clean-bundle restore at the start of the next run.
- `rsi eval` now requires the clean bundle (`--clean-bundle`, default
  `~/.vellum-rsi/eval/baseline.vbundle`) and passes it as `vellum_eval --baseline`. Without it a
  build started from whatever the previous run left in the instance.
- Guards: keys under `memory.` only; the harness's own build/freeze keys and the prompt-path keys are
  refused; prompt files are regular, non-empty files of at most 1 MiB inside the folder.
- Write-path detection is conservative: any key outside `memory.v3.` and `memory.v2.router.`, or a
  consolidation or retrospective prompt, is write-path, and such a candidate never reuses a snapshot.
