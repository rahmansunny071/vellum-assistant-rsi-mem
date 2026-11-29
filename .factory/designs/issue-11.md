# Issue #11: GEPA on the consolidation prompt

## Decisions
- No new optimizer: `rsi gepa` now accepts the write-path surfaces (`consolidation`,
  `retrospective`) as well. Write-path candidates already carry a write signature (the prompt's
  hash), so each new prompt builds and caches its own memory, and read-path runs are unchanged.
- The bundled template is read with bun from `prompts/consolidation.ts`: `CONSOLIDATION_PROMPT_V3`
  or `CONSOLIDATION_PROMPT`. Which one Vellum uses depends on `memory.v3.live`, so
  `--article-shape v3|v2` is required unless `--seed-prompt` is given. Guessing would tune the
  wrong template.
- Placeholder guard: a proposal that drops one of the seed's `{{...}}` placeholders scores 0 and
  is never run, and GEPA's feedback says why. Vellum substitutes them at run time. It appends the
  buffer entries and repair sections when an override lacks them, but `{{CUTOFF}}` and
  `{{CORE_PAGES_SECTION}}` would be lost, so the guard keeps all of them (stricter, simpler).
- `--max-tasks N` limits the (persona, seed) tasks: Stage A per task per proposal is the cost.
- The retrospective prompt has no bundled reader yet. It runs from `--seed-prompt`.

## Open
- The first overnight run on the Mac (small dev subset), then `rsi eval --candidate` and
  `rsi compare --target changing_facts` on the best proposal.
- The `remember` tool guidance is not a prompt-path surface yet; it needs a Vellum config key
  first.
