# Memory game plan: how we make Vellum's memory better

**Status:** proposal for review, 2026-11-30. This is a plan only. Nothing here has been built or
run beyond what `docs/vellum-rsi-plan.md` already records. Numbers come from the M4 baseline
(#41) and the replay check (PR #47). Anything marked **unknown** has not been measured yet.

**Goal:** Vellum remembers what a user told it and uses it. We measure that as judged accuracy
per ConvoMem category on held-out test personas, and we keep a change only if it beats the
assistant's own previous score with no category regressing.

**In short:**

- Memory in Vellum is **mostly model calls**. A model decides what to save (the retrospective
  pass and the `remember` tool), another model call files saved notes into concept pages
  (consolidation), and the chat model has to use what gets injected. So the model behind each
  of those calls is itself a memory lever.
- The current bottleneck is **capture**: 6 of the 9 fact misses never reached the buffer. Next
  comes **answering** for `preferences` (8 of 9 misses had the right memory injected). Retrieval
  isn't tested yet, because memories stay under 10 pages.
- The measurement is **too noisy to trust a small gain**: 12 questions per category, and seeds
  disagree by up to 0.33. Before any tuning, phase 0 makes measurement cheaper and more
  precise.
- The order is: measurement, then a **model-ceiling test** (does a stronger capture model fix
  capture?), then capture prompts, then consolidation, then answering for preferences, then
  retrieval once memories are big enough, and **training last**, aimed at whichever call the
  earlier phases show is the bottleneck.

---

## 1. What the model behind Vellum does, and how it ties to memory

Vellum has no single "model behind it". Every model call goes through
`getConfiguredProvider(callSite)`, and each **call site** resolves its own profile
(`assistant/src/config/call-site-defaults.ts`, resolver in `config/llm-resolver.ts`). Memory v3
on the concept-page substrate (`assistant/docs/architecture/memory.md`) uses these call sites:

| Stage | What happens | Call site | Model call? |
|---|---|---|---|
| **Capture, live** | During a chat turn, the chat model decides on its own to call `remember`, which appends a note to `memory/buffer.md` (and the daily archive). | `mainAgent` | yes: the chat model's judgement, steered by the `remember` tool description |
| **Capture, after the fact** | The **retrospective** forks a conversation and asks a model "what should have been remembered?". It calls `remember` for each fact. It is triggered by message count or interval after turns, before compaction, and by a scheduled sweep. | `memoryRetrospective` | yes: a tool-using agent run on the retrospective prompt (`memory.retrospective.promptPath`) |
| **Capture, idle sweep** | Extracts recent messages into the buffer. Off by default (`sweep_enabled`). | `memoryV2Sweep` | yes, when enabled |
| **Consolidation** | A background agent run files buffer entries into concept pages under `memory/concepts/` and rewrites `essentials`, `threads` and `recent`. It runs every 8 h, or at 100 buffer lines, or when forced with run-now. | `memoryV2Consolidation` | yes: an agent with file tools, on the consolidation prompt (`memory.substrate.consolidation_prompt_path`) |
| **Indexing** | Re-embeds pages into Qdrant (dense + BM25) and runs the v3 maintain job. | none (embeddings only) | no LLM |
| **Retrieval** | On every turn, the v3 lanes (hot, fresh, needle, dense, edges) build a pool of page sections. **With 10 or more pages** the selector chooses sections. Below 10 pages the lean profile injects everything and the selector doesn't run. The `<info>` block (essentials, threads, recent, buffer) is always injected. | `memoryV3SelectL2` | yes, at 10+ pages only |
| **Recall tool** | The chat model can search memory and past conversations explicitly. | `recall` (+ `mainAgent` deciding to call it) | yes |
| **Answering** | The chat model reads the injected `<memory>` and `<info>` blocks and answers. | `mainAgent` | yes: this is where `preferences` fails today |

v1 and v2 call sites (`memoryExtraction`, `memoryRetrieval`, `memoryRouter`,
`memoryConsolidation`, `filingAgent`) are legacy and out of scope. The eval pins v3.

**Which model runs each call:**

| Call site | Eval instance today (`vellum-rsi-eval`) | Production default (managed Vellum profiles, `default-profile-catalog.ts`) |
|---|---|---|
| `mainAgent` | `qwen3:30b-a3b` on local Ollama | `balanced`: a hosted flash-class model, high effort, thinking on |
| `memoryRetrospective` | `qwen3:30b-a3b` | `cost-optimized`: a cheaper flash-class model, reasoning off |
| `memoryV2Consolidation` | `qwen3:30b-a3b` | `balanced` |
| `memoryV3SelectL2` | `qwen3:30b-a3b` (never runs below 10 pages) | `balanced`, low effort, temperature 0 |
| `recall` | `qwen3:30b-a3b` | `balanced`, low effort |
| Judge (convomem-arena official judges) | `qwen3:30b-a3b` (`rsi/eval/spec.toml`) | n/a |

All 44 call sites on the eval instance are routed to the `qwen-local` profile. BYOK installs
resolve the same intents to their own provider's models, and the concrete managed model IDs
move over time, so this doc names tiers, not models. The 2026-11-15 decision in the RSI plan
("every call site on Claude Code over ACP") is the long-term target. The baseline so far is
all-local.

**Three consequences for planning:**

1. **The two eval tools exercise different capture paths.** `vellum_eval` *imports* each
   persona's history and runs one retrospective per conversation, so its capture is 100%
   `memoryRetrospective`. The chat model never sees the history as live turns. Replay
   (`--harness vellum`) sends the user turns live and sets `retrospective_every: null`, so its
   capture is 100% `mainAgent` calling `remember`. Production uses both. That's why #49 says
   the `remember` guidance has to be checked with replay, not with `rsi eval`.
2. **The same model is judge, capturer, filer and answerer in the eval.** That is a confound:
   a judge that shares the answerer's blind spots can inflate scores. A one-off check of judge
   agreement (Sonnet judging a sample, per the project's judging preference) belongs in phase 0.
3. **Gains tuned on `qwen3:30b-a3b` may not carry over to production models.** A prompt that
   helps a 30B MoE model can do nothing for a stronger model, or even hurt it. Every promoted
   candidate needs a transfer check on one stronger model (phase 6, and decision D1).

---

## 2. The dataset for each stage

**Source:** Salesforce ConvoMem, synthetic personas (about 60 or more personas, each with
conversations per category, filler conversations and question/answer items with evidence
pointers). It is loaded through convomem-arena, which is pinned at `0.1.4` in
`rsi/eval/spec.toml`. ConvoMem has six categories. We use four: `user_facts`, `changing_facts`,
`abstention` and `preferences`. `assistant_facts` and `implicit_connections` are unused so far.

**Splits:** `convomem_arena.data.persona_split` hashes the persona file name and puts about 30%
of personas in `test`. The split is stable across every repo and process. No tuner, optimizer
or trainer reads `test` (`rsi gepa` refuses it, and the training export needs `--allow-test`).

| Stage | Data | Notes |
|---|---|---|
| Baseline and gate (`rsi eval`) | dev split, the first 3 personas in sorted order, 2 questions per category, history of 16 conversations, up to 2 evidence conversations, seeds 0, 1 and 2 | 4 categories x 2 x 3 personas = 24 questions per seed. The recorded baseline has seeds 0 and 1 only (48 questions). |
| Prompt and config tuning (GEPA, `rsi optimize`) | the same dev slice, or a smaller `--max-tasks` subset of it | Write-path proposals rebuild memory per task. |
| Capture probe (new, phase 0) | dev personas, evidence conversations plus filler, no questions asked | Checks that each gold answer appears in the buffer. No judge needed. |
| Replay (convomem-arena lane #34) | one dev persona's user turns, in order, through `--harness vellum` | Measures live `remember` capture and windowed write recall. |
| Training (`rsi train sft/grpo/dpo`, convomem-arena #29 export) | dev-persona rows only | |
| Promotion confirmation | the test split, 3 held-out personas x 3 seeds | Run once per promotion, never during tuning. |

**Real data: never** (this repo's `CLAUDE.md`). Agents never read real user data. The
sibling `pensieve-traces` builds ConvoMem-format datasets from the user's own Claude Code and
claude.ai history. That is the eventual "does it help *me*" test, but under this policy it can
only be used like this:

- The maintainer runs `rsi eval --local-root <pensieve dataset>` on their Mac, with every call
  on a local model, and shares **aggregates only** (accuracy per category, counts).
- Agents never see the dataset, its questions or the memory built from it.
- A personal dataset is too small to tune on without overfitting, so it should be a **third,
  report-only split**, not a tuning source.

This is decision D4. Until then, everything here uses synthetic ConvoMem.

**Known dataset caveats** (from convomem-arena's data-quality report): a few gold answers are
computed totals, a few depend on world knowledge, and a few `changing_facts` items have filler
that conflicts with the evidence. These are rare, but at 12 questions per category one bad item
moves a category by 0.08.

---

## 3. The levers, ordered by expected impact

The evidence from the M4 baseline, dev split, 3 personas x 2 seeds, 19 wrong answers out of 48:

| Where it fails | Count | Lever that can reach it |
|---|---|---|
| Fact never reached the buffer (capture miss) | 6 (3 changing_facts, 3 user_facts) | retrospective prompt, capture model, `remember` guidance |
| Fact in the buffer but lost in consolidation | 3 (all on one persona) | consolidation prompt, consolidation caps, consolidation model |
| Memory injected but the answer ignored it | 8 (all preferences) | answering model, how memory is rendered, `remember` content for preferences |
| Other (abstention over-injection 1, preferences no memory 1) | 2 | |
| Retrieval miss | 0 | not reachable until 10+ pages |

**Ranked levers.** "Impact" is the number of baseline misses the lever can reach. Confidence
reflects how much we actually know.

| # | Lever | Reaches | Cost to try | Confidence | Notes |
|---|---|---|---|---|---|
| 1 | **Capture model ceiling**: route `memoryRetrospective` alone to a stronger model, keeping everything else on qwen | up to 6 capture misses | low: a config change and one dev run | **unknown, and the key question** | If a strong model captures nearly everything, the problem is model capacity, and tuning qwen prompts has a low ceiling. If a strong model misses the same facts, the prompt or the trigger is at fault. See D2. |
| 2 | **Retrospective prompt** (GEPA, #49) | up to 6 | medium: about 34 min per persona-seed task, overnight runs | medium | Write-path surface. Needs a bundled seed reader for `rsi gepa --surface retrospective`. Watch for buffer bloat (more notes means more consolidation work). |
| 3 | **Preferences answering**: the `mainAgent` model, how the `<memory>` and `<info>` blocks present a preference, and whether consolidation keeps preferences as first-class page sections | up to 8 | medium | low | The biggest single cluster, but no tooling targets it yet. System-prompt additions are a last resort (`AGENTS.md`), so the levers are the injected rendering, page shape and model choice. Needs its own diagnosis issue first. |
| 4 | **Consolidation prompt** (GEPA, #11) | 3 now, more once capture improves | high: a rebuild per proposal | medium | Blocked on #49 by design. Its share grows as capture improves, because more captured facts compete for 6 to 8 pages. |
| 5 | **Write-path config**: consolidation caps, `consolidation_max_buffer_lines`, per-run entry cap, `sweep_enabled` (#13) | capture (sweep) and consolidation | medium | low | Turning on the sweep adds a third capture path that is independent of the retrospective's judgement. That is cheap to test once. |
| 6 | **`remember` guidance** (tool description) | live capture only, which `rsi eval` doesn't measure | high: replay is about 4.3 h per persona per seed | medium | Matters for production. Use replay on one persona. |
| 7 | **Selector prompt and retrieval config** (#10, #12) | 0 today | low per trial (read path, no rebuild) | n/a until 10+ pages | Becomes live once better capture and consolidation push memories past 10 pages. One baseline build already has 18 pages (PR #47). |
| 8 | **Training small models** (QLoRA Qwen3-4B #14, GRPO Qwen3-1.7B #17, DPO #18) | depends on the call site the adapter serves | high: days of setup, run and serve (#15) | low for the current bottleneck | The current picks train *answering from context* per category. That targets lever 3 (preferences) and `changing_facts` answers, not capture. A better fit for the evidence: **distil capture**. Collect a strong model's retrospective saves on dev personas and fine-tune Qwen3-4B to produce them, then serve it for `memoryRetrospective` through `mlx_lm.server` (#15). This is worth doing only if lever 1 shows that a strong model fixes capture. |

**What would change this order:** if lever 1 shows qwen captures as well as a strong model,
capture is a prompt or trigger problem, and levers 2, 5 and 6 come first. If a strong model
fixes capture, the choice is between running a strong model (cost) and distilling it into a
small one (lever 8). If phase 0's bigger slice shows a different miss mix than these 19
answers, re-rank. Nine fact misses is a small sample.

---

## 4. Measurement plan

### 4.1 The current gate, and why it can't see small gains yet

`rsi compare` (`rsi/src/rsi/gate.py`, spec `[gate]`) works like this: the target category must
gain at least max(0.05, its noise band), and no other category may drop by more than its noise
band. The noise band is the spread of the baseline's per-seed accuracy, with a floor of 0.02.

With 2 questions per category per persona and 3 personas, each seed has **6 questions per
category**, so one question is worth 0.17 per seed. Measured seed spreads are 0.17 to 0.33. In
practice the gate can only see changes of 2 or more questions per category, and a single
"PROMOTE" can still be luck. The binomial standard error of a category at n = 12 and p = 0.6
is about 0.14.

### 4.2 Proposed measurements, cheapest first

| Measurement | What it answers | Model calls | Cost on the Mac (estimate) |
|---|---|---|---|
| **M-capture: capture probe** (new) | What share of evidence facts reach the buffer after retrospectives? | retrospectives only, no consolidation, no questions, no judge | **unknown**. Estimate 10 to 15 min per persona-seed with 16 conversations; the first run must time each stage. |
| **M-write: write probe** | What share of evidence facts survive into concept pages? | the same build plus consolidation, no questions | about 20 to 30 min per persona-seed (estimate) |
| **M-dev: `rsi eval` dev slice** | End-to-end judged accuracy, the gate's input | everything plus the judge | about 34 min per persona-seed task for write-path candidates. The full 3 x 3 slice is about 5 h. Read-path candidates reuse cached snapshots and are much faster. |
| **M-test: `rsi eval --split test`** | Does a dev gain hold on held-out personas? | everything | about 5 h, once per promotion |
| **M-replay-smoke** | Does live capture work at all on this build? | live chat turns | minutes (4 turns ran with no errors in PR #47) |
| **M-replay-persona** | How many evidence turns get a live `remember` write (`write_recall_w2`)? | live chat on every user turn | about 4.3 h per persona per seed (13 h for 3 personas, from PR #47) |

**How each tool fits:**

- **`rsi eval` (vellum_eval) is the gate.** It is the only path with frozen spec hashing,
  paired seeds and `rsi compare`. Promotions are decided on M-dev, then confirmed on M-test.
- **The capture and write probes are the tuning signal.** They are cheaper, need no judge and
  measure exactly the failing stage, so GEPA can run against them, and only finalists go
  through M-dev. They read the same snapshots `vellum_eval` already builds (the #11 buffer
  check, made repeatable), so they add no new harness.
- **Replay is the production-capture check, not the gate.** Use it when a change touches the
  `remember` guidance or the chat model: one persona, smoke first, full overnight. Don't use a
  full 3-persona replay as a routine measurement.

### 4.3 Seeds, sample size and noise

- **Complete the baseline to 3 seeds** (#11 step 2) before any comparison. It's needed anyway
  for the gate's `min_seeds` pairing.
- **Measure the noise floor directly:** run the baseline candidate twice per seed (an A/A run).
  The spread between two identical runs is the real noise band. If it is near 0.17, the slice is
  too small to tune on.
- **Propose a bigger frozen spec, v2** (decision D3, in a PR of its own, because the evaluator
  is frozen): 6 dev personas x 3 questions per category x 3 seeds = 54 questions per category,
  versus 18 today. That roughly halves the standard error, at about 3 times the cost (about
  15 h for a full write-path dev run). Keep v1 for continuity, since records only compare within
  a spec hash.
- **Report paired per-question flips** (wrong to right, right to wrong) next to accuracy. With
  the same personas, questions and seeds, flips are more sensitive than accuracy deltas.
- **Qdrant reset per persona** (convomem-arena #59) before the spec v2 baseline, so later
  personas don't run on earlier personas' vectors.

### 4.4 Budget

All runs are local, so the cost is Mac time, not money. One write-path candidate through
M-capture (3 personas x 3 seeds) is about 2 h (estimate), and through M-dev about 5 h. A night
(about 10 h) fits a GEPA run of about 4 to 6 capture-probe proposals, or 2 M-dev candidates.
Unload Ollama models and stop processes after each run.

---

## 5. Phased roadmap

Each phase ends with a recorded result in `docs/vellum-rsi-plan.md` (aggregates only), even if
the result is REJECT.

### Phase 0: trustworthy, cheaper measurement (about 2 nights)

- Review and merge PR #47 (replay check). Complete the baseline to 3 seeds.
- Add the capture probe and write probe as `rsi` subcommands that read the existing build
  snapshots (new issue, see below).
- Run one A/A pair of the baseline to measure real noise. Time every build stage.
- Spot-check the judge: Sonnet re-judges a sample of the baseline's answers as a subagent on
  the cloud side, with synthetic data only. Report the agreement rate.
- Fix convomem-arena #59 (Qdrant reset) and Vellum #42 (MLflow 405) so records are complete.

**Accept when:** the 3-seed baseline is recorded; the capture and write probes reproduce the
PR #47 counts (6 capture misses and 3 consolidation losses on the same builds); the A/A spread
per category is recorded; per-stage timings are in the plan; judge agreement is recorded.

### Phase 1: the model ceiling for capture (1 night)

- Hold everything at baseline and route only `memoryRetrospective` to (a) `gpt-oss:20b` locally
  and (b) a strong model, if D2 allows. Run M-capture on 3 dev personas x 3 seeds.

**Accept when:** the capture rate per model is recorded, with the answer to "is capture
model-bound or prompt-bound?" stated in one line. This sets the order of phases 2 and 5.

### Phase 2: capture tuning (#49, about 3 nights)

- `rsi gepa --surface retrospective` against M-capture. The finalist goes through M-dev, then
  M-test.
- Try `sweep_enabled = true` once, as a config candidate.
- Check the `remember` guidance with one replay persona (smoke, then full). Change it only on
  evidence.

**Accept when:** these are #49's criteria. Capture misses fall below 6. `rsi compare --target
user_facts` returns PROMOTE on dev (3 seeds) and on test. The buffer stays at most 2x the
baseline's size. Then re-run the buffer check to decide whether to unblock #11.

### Phase 3: consolidation (#11, about 3 nights)

- GEPA on the consolidation prompt against M-write, starting from the phase 2 winner.

**Accept when:** these are #11's criteria. Write misses fall, pages stay at most 2x the
baseline, and there is a PROMOTE on dev and test. Report whether memories cross 10 pages, which
switches on the selector and starts phase 5.

### Phase 4: preferences answering (new issue, about 2 nights)

- Diagnose the 8 answer misses by shape only (is the preference in a page section, in `<info>`
  or in the buffer; how far down the injection it sits; how long the injection is). Then try,
  cheapest first: page shape for preferences in the consolidation prompt; the `mainAgent`
  model; and only if nothing else works, a minimal guidance change.

**Accept when:** `preferences` gains at least max(0.05, its noise band) on dev and test with no
regression, or a REJECT is recorded with the diagnosis.

### Phase 5: retrieval, once memories pass 10 pages (#10, #12)

- Selector GEPA and the retrieval-config search on read-path snapshots. These are cheap
  because the snapshots are cached.

**Accept when:** retrieval misses (which only exist at 10+ pages) are reported, and a candidate
promotes or is rejected on dev and test.

### Phase 6: transfer check and models (#14, #15, #17, #18, chosen by the phase 1 result)

- Run the promoted stack on one stronger `mainAgent` and memory model (per D1) to check that
  the gains transfer.
- If phase 1 showed capture is model-bound: distil the retrospective into Qwen3-4B with QLoRA
  (a new issue, rescoped from #14), serve it with `mlx_lm.server` (#15), and route
  `memoryRetrospective` to it.
- If preferences is still answer-bound: the per-category answering adapters (#14) or GRPO/DPO
  (#17, #18) for `mainAgent` on that category.

**Accept when:** an adapter-served call site beats the same call site on the base model, on
M-dev and M-test, through the normal gate. The transfer check reports whether each promoted
change helps, is neutral or hurts on the stronger model.

### Phase 7: the loop (#19)

- `observe, diagnose, propose, gate, promote` runs unattended on dev, overnight, starting from
  the cheapest surface that matches the largest failure cluster.

**Accept when:** one unattended night produces a recorded PROMOTE or REJECT with no human step
other than review.

### New issues this plan implies (not filed yet)

- `rsi probe capture|write`: repeatable buffer and page checks over build snapshots (phase 0).
- A/A noise run and per-stage timings (phase 0, may fold into the one above).
- Capture model-ceiling experiment (phase 1).
- Preferences answer-miss diagnosis (phase 4).
- Frozen spec v2 (if D3 is yes, in a PR of its own).
- Distil the retrospective into Qwen3-4B (phase 6, only if phase 1 says capture is model-bound).

Each would follow the issue format (Background / problem, What to fix, Acceptance criteria).

---

## 6. Decisions for the maintainer

| # | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Which model setup is the target? | (a) all-local qwen, as the eval does now; (b) production-like hosted profiles; (c) Claude Code over ACP, per the 2026-11-15 decision | Tune on (a) because it's free and repeatable, and check transfer on (c) once per promotion. |
| D2 | May the ceiling test (phase 1) use a strong model? | Claude Code over ACP on the subscription, which `CLAUDE.md` allows for synthetic data; or local `gpt-oss:20b` only | Allow ACP for this one experiment on synthetic personas. A local-only ceiling may be too low to answer the question. |
| D3 | Enlarge the frozen spec (v2)? | keep v1 (cheap, noisy); v2 with 6 personas x 3 per category x 3 seeds (about 3x the cost) | v2, after phase 0's A/A run confirms the noise is near 0.17. |
| D4 | Ever score on personal data from pensieve-traces? | never; maintainer-run, aggregates only, report-only split | Maintainer-run report-only, after phase 3. Keep agent access at "never". |
| D5 | Which categories define success? | the current 4; add `assistant_facts` and `implicit_connections` | Keep 4 until phase 3, then add both in spec v2 or v3. |
| D6 | Merge PR #47 as the record of the replay check? | merge as is; ask for the full replay that #11's criterion names first | Merge. The snapshot check answers the question, and a full replay measures a different capture path (live `remember`). |

---

## 7. What we don't know yet

- Whether capture misses come from model capacity, the prompt, or the trigger (retrospective
  window, dedup list, cooldown). Phase 1 answers the first; the rest needs per-fact inspection
  by shape.
- The real noise band. Two seeds can't estimate it well.
- Per-stage timings. 34 min per task and 13 h per replay are measured, but the split between
  retrospective, consolidation, questions and judging is not.
- How well the qwen judge agrees with a stronger judge.
- Whether qwen-tuned prompts transfer to production models.
- Whether the three consolidation losses on one persona are a pattern or one hard persona.
- Whether ConvoMem's synthetic personas look like real users' memory needs. Only D4 can tell.
