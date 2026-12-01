# Memory game plan: how we make Vellum's memory better

**Status:** proposal for review. First written 2026-11-30, then revised the same day to the
maintainer's decisions (below). This is a plan only. Nothing here has been built or run beyond
what `docs/vellum-rsi-plan.md` already records. Numbers come from the M4 baseline (#41) and the
replay check (PR #47). Anything marked **unknown** has not been measured yet.

**Goal:** Vellum remembers what a user told it and uses it, on a **small open model running
locally**. We measure that as judged accuracy per ConvoMem category on held-out test personas,
and we report every stage as progress toward a Claude-powered upper bound.

**Decisions taken (maintainer, 2026-11-30):**

- **The eval grows** (spec v2, section 4).
- **The upper bound** is Vellum running on Claude: Sonnet and Haiku as Vellum's models, Opus as
  the judge. It goes through Claude Code on the maintainer's subscription, not paid API calls.
- **The path to the goal:**
  1. Baseline a small open model (Qwen, gpt-oss or smaller) with no fine-tuning.
  2. Improve that model with fine-tuning or RL.
  3. Keep the improved model fixed and tune Vellum's prompt-based memory components.
  4. Report the progress made at every stage.
- **Optimize a subset of categories:** option A, which is `user_facts`, `changing_facts` and
  `preferences`. `abstention` stays in every run as a guardrail.
- **The Opus judge is frozen** for every eval: one judge card (section 4.1), recorded with every
  run.
- **Every experiment run is tracked in MLflow** and stays readable locally when the server is
  down (section 4.5).

**In short:**

- Memory in Vellum is **mostly model calls**. A model decides what to save (the retrospective
  pass and the `remember` tool), another model call files saved notes into concept pages
  (consolidation), and the chat model has to use what gets injected. So "the model behind
  Vellum" is really one model per call site, and every one of them is a memory lever.
- **Every stage is scored on one yardstick:** spec v2, with Opus as the judge. Progress is
  reported as **gap closed**: how far the score has moved from the small-model baseline (0%)
  toward the Claude upper bound (100%).
- **The upper bound needed one build first.** Vellum's `claude-code` provider (M1) served plain
  completions and forced single-tool calls only. The chat model, retrospective and consolidation
  are all tool-using; #56 adds open tool use with Vellum owning the loop (prompted JSON tool
  calls, no MCP bridge). The Opus judge runs through a small local OpenAI-compatible shim over
  Claude Code (`rsi judge-serve`). Both are phase 1 (section 5).
- **Order:** spec v2 and the tracking come first, then the Claude plumbing, then the two anchors
  and a per-call-site breakdown (one site swapped to Claude at a time). **The current scope
  stops there.** Training and prompt tuning (phases 3 to 5) wait for the maintainer's decision
  on the call-site report.

---

## 1. What the model behind Vellum does, and how it ties to memory

Vellum has no single "model behind it". Every model call goes through
`getConfiguredProvider(callSite)`, and each **call site** resolves its own profile
(`assistant/src/config/call-site-defaults.ts`, resolver in `config/llm-resolver.ts`). Memory v3
on the concept-page substrate (`assistant/docs/architecture/memory.md`) uses these call sites:

| Stage | What happens | Call site | Tool use? |
|---|---|---|---|
| **Capture, live** | During a chat turn, the chat model decides on its own to call `remember`, which appends a note to `memory/buffer.md` and the daily archive. | `mainAgent` | open tool use |
| **Capture, after the fact** | The **retrospective** forks a conversation and asks a model what should have been remembered. It calls `remember` for each fact. It is triggered by message count or interval after turns, before compaction, and by a scheduled sweep. Prompt: `memory.retrospective.promptPath`. | `memoryRetrospective` | open tool use |
| **Capture, idle sweep** | Extracts recent messages into the buffer. Off by default (`sweep_enabled`). | `memoryV2Sweep` | no |
| **Consolidation** | A background agent run files buffer entries into concept pages under `memory/concepts/` and rewrites `essentials`, `threads` and `recent`. It runs every 8 h, at 100 buffer lines, or when forced with run-now. Prompt: `memory.substrate.consolidation_prompt_path`. | `memoryV2Consolidation` | open tool use (file tools) |
| **Indexing** | Re-embeds pages into Qdrant (dense + BM25) and runs the v3 maintain job. | none | no LLM |
| **Retrieval** | Every turn, the v3 lanes build a pool of page sections. With **10 or more pages** the selector chooses sections. Below 10 pages the lean profile injects everything. The `<info>` block (essentials, threads, recent, buffer) is always injected. | `memoryV3SelectL2` | forced single tool |
| **Recall tool** | The chat model can search memory and past conversations explicitly. | `recall` | no (one-shot) |
| **Answering** | The chat model reads the injected `<memory>` and `<info>` blocks and answers. | `mainAgent` | open tool use |

v1 and v2 call sites (`memoryExtraction`, `memoryRetrieval`, `memoryRouter`,
`memoryConsolidation`, `filingAgent`) are legacy and out of scope. The eval pins v3.

**Which model runs each call:**

| Call site | Eval instance today (`vellum-rsi-eval`) | Production default (managed profiles, `default-profile-catalog.ts`) | Upper bound (this plan) |
|---|---|---|---|
| `mainAgent` | `qwen3:30b-a3b` on Ollama | `balanced`: a hosted flash-class model, thinking on | **Sonnet 5.5** (`claude-sonnet-5-5`) |
| `memoryRetrospective` | `qwen3:30b-a3b` | `cost-optimized`: a cheaper flash-class model | **Sonnet 5.5** (capture is the bottleneck) |
| `memoryV2Consolidation` | `qwen3:30b-a3b` | `balanced` | **Sonnet 5.5** |
| `memoryV3SelectL2` | `qwen3:30b-a3b` (never runs below 10 pages) | `balanced`, low effort | **Haiku 5.5** (`claude-haiku-5-5`) |
| `recall`, `memoryV2Sweep`, titles, summaries | `qwen3:30b-a3b` | `balanced` / `cost-optimized` | **Haiku 5.5** |
| Judge | `qwen3:30b-a3b` (`rsi/eval/spec.toml`) | n/a | **Opus 5.5** (`claude-opus-5-5`), frozen |

**Pinned model IDs (maintainer, 2026-11-30):** Haiku 5.5 = `claude-haiku-5-5`, Sonnet 5.5 =
`claude-sonnet-5-5`, Opus 5.5 = `claude-opus-5-5`. Every run records the ID that actually served
each call. Phase 1 checks that the Claude Code adapter accepts full IDs and doesn't fall back to
an alias.

The Sonnet and Haiku split above is a proposal. Sonnet goes where the evidence says quality is
lost (capture, filing, answering). Haiku goes on the per-turn and housekeeping calls, where
latency and subscription budget matter more. One extra upper-bound run with everything on Sonnet
shows whether the Haiku sites cost anything.

**What the Claude route can do** (`assistant/src/providers/claude-code/client.ts`): the
`claude-code` provider serves plain completions, forced single-tool calls (the selector) and,
since #56, open tool use with prompted JSON tool calls that Vellum's own agent loop runs. So
`mainAgent`, `memoryRetrospective` and `memoryV2Consolidation` can run on Claude without an MCP
bridge (`docs/vellum-rsi-plan.md` 1.1 has the design). The Opus judge has a separate gap. The convomem-arena judges call an
OpenAI-compatible endpoint (`JudgeEndpoint`), so an Opus judge needs a loopback shim that serves
that API over Claude Code.

### 1.1 Every memory component, by kind

This is everything a memory change can touch. **Kinds:**

- **Prompt:** text a model reads. It can be overridden by a file, so a tuning candidate is text,
  not code.
- **Mechanical:** deterministic Vellum code or config, with no model in it.
- **Model:** an LLM call site, routed per call site.
- **Embedding:** vectors for retrieval.

**Tunable by:**

- **GEPA:** prompt evolution (`rsi gepa`).
- **config:** a `memory.*` key (`rsi optimize` or a candidate).
- **training:** an adapter or a model swap.
- **code PR:** a change to the code, reviewed by you.

Paths are under `assistant/src/plugins/defaults/memory/` unless stated.

**Capture** (what gets saved)

| Component | Kind | Where | Tunable by |
|---|---|---|---|
| Chat model deciding to call `remember` | Model (`mainAgent`) | `daemon/conversation.ts` | training, model swap |
| `remember` tool description and content guidance | Prompt | `graph/tools.ts` (`REMEMBER_CONTENT_DESCRIPTION`, page-hint guidance) | code PR (no override file yet) |
| `recall` tool description | Prompt | `graph/tools.ts` | code PR |
| Retrospective agent | Model (`memoryRetrospective`) | `memory-retrospective-job.ts` | training, model swap |
| Retrospective instruction template | Prompt | `memory-retrospective-prompt.ts`, override `memory.retrospective.promptPath` | GEPA (surface `retrospective`) |
| Retrospective triggers: message count, interval, cooldown, pre-compaction, scheduled sweep | Mechanical | `memory-retrospective-trigger-check.ts`, `memory-retrospective-enqueue.ts`, config `memory.retrospective.*` | config |
| Retrospective window, cursor and `<already_remembered>` dedup list | Mechanical | `memory-retrospective-cursor*.ts`, `memory-retrospective-state.ts` | code PR |
| Idle sweep agent | Model (`memoryV2Sweep`) | `substrate/sweep-job.ts` | config (`sweep_enabled`), training |
| Sweep prompt | Prompt | `substrate/prompts/sweep.ts` | code PR (no override file) |
| Buffer file and entry format (`buffer.md`, daily archive) | Mechanical | `buffer-file.ts`, `buffer-format.ts`, `graph/tool-handlers.ts` (`handleRemember`) | code PR |

**Consolidation** (what survives)

| Component | Kind | Where | Tunable by |
|---|---|---|---|
| Consolidation agent | Model (`memoryV2Consolidation`) | `substrate/consolidation-job.ts` | training, model swap |
| Consolidation prompt (v3 article shape, placeholders `{{CUTOFF}}`, `{{BUFFER_ENTRIES}}`, ...) | Prompt | `substrate/prompts/consolidation.ts`, override `memory.substrate.consolidation_prompt_path` | GEPA (surface `consolidation`) |
| Consolidation scheduling: interval, buffer-size trigger, staleness override, backoff, per-run cap | Mechanical | `jobs-worker.ts`, `substrate/tuning.ts` (`consolidation_*` keys) | config |
| Tools the consolidation agent may use | Mechanical | `substrate/consolidation-tool-surface.ts` | code PR |
| Buffer consume after a verified page write | Mechanical | `buffer-file.ts`, `memory-run-evidence.ts` | code PR |
| Concept pages, frontmatter, links and edges, page index, dangling-link repair | Mechanical | `substrate/page-store.ts`, `page-index.ts`, `page-links.ts`, `edge-index.ts`; `frontmatter.ts` | code PR |
| Aggregate views (`essentials`, `threads`, `recent`) | Mechanical (written by the consolidation model) | `memory/` workspace files | via the consolidation prompt |
| Deterministic ingest (not used by the eval) | Mechanical | `substrate/ingest.ts` | n/a |

**Indexing**

| Component | Kind | Where | Tunable by |
|---|---|---|---|
| Dense embeddings of pages and sections | Embedding | `embeddings.ts`, `persistence/embeddings/` (config `memory.embeddings.provider`, default `auto`; local default `Xenova/bge-small-en-v1.5`, Ollama default `nomic-embed-text`) | config (model swap), and needs a re-embed |
| Section-level dense store | Embedding | `v3/section-dense-store.ts` | config |
| Sparse BM25 vectors | Mechanical | `substrate/sparse-bm25.ts` (`bm25_k1`, `bm25_b`) | config |
| Qdrant collection | Mechanical | `substrate/qdrant.ts` | n/a |
| Re-embed and v3 maintain jobs (learned edges, lanes version) | Mechanical | `substrate/reembed-job.ts`, `v3/maintain-job.ts`, `v3/learned-edges.ts` | config |

**Retrieval and injection** (what the chat model sees)

| Component | Kind | Where | Tunable by |
|---|---|---|---|
| Lean-profile gate (fewer than 10 pages means inject everything, no selector) | Mechanical | `v3/gate.ts`, `v3/tuning-profile.ts` | config, code PR |
| Lanes: hot, fresh, core, entity, rare-term, needle, dense, span query, edges | Mechanical | `v3/hot-set.ts`, `fresh-set.ts`, `core-set.ts`, `entity-lane.ts`, `rare-term-lane.ts`, `section-needle.ts`, `dense.ts`, `span-query.ts`, `edge.ts` | config (`memory.v3.*` lane sizes, edge caps) |
| Hybrid scoring (dense and sparse weights, ANN limit) | Mechanical | `substrate/sim.ts`, `substrate/tuning.ts` | config |
| Pool building, cards, sections | Mechanical | `v3/orchestrate.ts`, `v3/card.ts`, `v3/sections.ts`, `v3/page-content.ts` | code PR |
| Selector | Model (`memoryV3SelectL2`) | `v3/pool-select.ts` | training, model swap, config (`selectorEnabled`) |
| Selector system prompt | Prompt | `v3/pool-select.ts` (`SYSTEM_PROMPT`), override `memory.v3.selectorPromptPath` | GEPA (surface `selector`) |
| `<memory>` rendering, per-section dedup, prune valve, `<memory_pointer>` | Mechanical | `v3/render-injection.ts`, `v3/ever-injected-store.ts`, `v3/prune.ts`, `v3/injector.ts` | code PR |
| Static `<info>` block (essentials, threads, recent, buffer) | Mechanical | `substrate/static-context.ts` | code PR |
| `recall` search agent | Model (`recall`) | `context-search/agent-runner.ts` | training, model swap |

**Answering**

| Component | Kind | Where | Tunable by |
|---|---|---|---|
| Chat model answering from injected memory | Model (`mainAgent`) | `daemon/conversation.ts` | training, model swap |
| System prompt around memory | Prompt | `assistant/src/prompts/` | code PR, last resort (`AGENTS.md`: system prompt minimalism) |

**Measurement** (frozen: never tuned)

| Component | Kind | Where |
|---|---|---|
| Opus judge with the official ConvoMem judge prompts | Model + Prompt | convomem-arena `judge_client`, judge card in spec v2 |
| Spec, record, gate, diagnose | Mechanical | `rsi/eval/spec.toml`, `rsi/src/rsi/{spec,record,gate,diagnose}.py` |
| Logs and traces (`memory_v3_pool_inputs`, selection log, MLflow spans) | Mechanical | `v3/pool-log-store.ts`, `v3/selection-log-store.ts`, `telemetry/mlflow/` |

**Out of scope:** the v1 and v2 engines (`v1/`, `v2/`, the `memoryRouter`, `memoryExtraction`
and `memoryRetrieval` call sites) and procedural skill authoring by the retrospective.

**Three consequences for planning:**

1. **The two eval tools exercise different capture paths.** `vellum_eval` *imports* each
   persona's history and runs one retrospective per conversation, so its capture is 100%
   `memoryRetrospective`. Replay (`--harness vellum`) sends the user turns live with
   `retrospective_every: null`, so its capture is 100% `mainAgent` calling `remember`.
   Production uses both.
2. **The eval's judge is the same model as the system under test.** Moving to an Opus judge
   for every reported number removes that confound, and it gives every stage the same
   yardstick.
3. **The small model has to handle tool use.** The retrospective and consolidation are agent
   runs with tools, so whichever small model we pick must call tools reliably through
   Ollama or `mlx_lm.server`. That is a hard filter on the candidates in phase 2.

---

## 2. The dataset for each stage

**Source:** Salesforce ConvoMem, synthetic personas (about 60 or more), each with conversations
per category, filler conversations, and question/answer items with evidence pointers. It is
loaded through convomem-arena, pinned in `rsi/eval/spec.toml`. ConvoMem has six categories:
`user_facts`, `assistant_facts`, `changing_facts`, `abstention`, `preferences` and
`implicit_connections`.

**Splits:** `convomem_arena.data.persona_split` hashes the persona file name and puts about 30%
of personas in `test`. The split is stable everywhere. No tuner, optimizer or trainer reads
`test`.

| Stage | Data |
|---|---|
| Upper bound and small-model baseline | spec v2, dev and test (section 4) |
| Training data (phase 3) | **dev personas only**: the Claude upper-bound runs' own traces (retrospective saves, consolidation edits, answers), plus convomem-arena #29's training export with rewards |
| Prompt tuning (phase 4) | the spec v2 dev slice, or a `--max-tasks` subset for GEPA's inner loop |
| Capture and write probes | the same dev builds, read from their snapshots |
| Replay (lane #34) | one dev persona, live turns, to check the `remember` guidance |
| Stage reports | spec v2 **test**, once per stage |

**Teacher data rule.** Distillation data comes only from dev-persona runs. Upper-bound runs on
test personas are scored and nothing else: their traces are never exported for training.

**Real data: never** (this repo's `CLAUDE.md`). The sibling `pensieve-traces` builds
ConvoMem-format datasets from the maintainer's own history. Under this policy that data can only
be used as a **report-only split**: the maintainer runs it locally on local models and shares
aggregates. Agents never see it, and it is never sent to Claude.

**Known dataset caveats** (convomem-arena data-quality report): a few gold answers are computed
totals, a few depend on world knowledge, and a few `changing_facts` items have filler that
conflicts with the evidence. A larger spec dilutes these.

---

## 3. Which categories to optimize (decided: option A)

Baseline accuracy, M4, qwen judge, dev, 2 seeds: abstention 0.92, changing_facts 0.67,
user_facts 0.58, preferences 0.25.

**Targets: `user_facts`, `changing_facts`, `preferences`.**

- Together they hold every baseline miss with headroom.
- They cover all three failure stages: capture and consolidation for the two fact categories,
  answering for preferences.
- The two fact categories have a deterministic `exact_match` reward for RL. Preferences gets
  DPO from judged pairs.
- The existing tooling (#11, #49, #14, #17) already targets them.

**Guardrail: `abstention`.** It is scored in every run and may not drop by more than its noise
band. It catches a change that "remembers" by hallucinating.

Options B (`changing_facts`, `preferences`, `implicit_connections`) and C (`user_facts`,
`changing_facts`, `abstention`) were considered. `implicit_connections` and `assistant_facts`
can join in a later spec once these three move.

---

## 4. Measurement plan

### 4.1 Spec v2: the bigger, fixed yardstick

Today each category gets 6 questions per seed, so one question moves a score by 0.17, and seeds
disagree by up to 0.33. That is too coarse to report progress. Spec v2 lands in a PR of its own,
because the evaluator is frozen.

| Field | v1 | v2 (`rsi/eval/spec.toml`, #54) |
|---|---|---|
| Categories | 4 | the 3 targets + abstention |
| Dev personas | 3 | **6** |
| Test personas | 3 | **6** |
| Questions per category per persona | 2 | **3** |
| Seeds | 3 (2 recorded) | 3 |
| Questions per category, per split | 18 | **54** |
| History size, max evidence | 16, 2 | 16, 2 (unchanged, so builds stay comparable) |
| Judge | `qwen3:30b-a3b` | **the frozen Opus judge card (below)** |
| Qdrant | shared across personas | reset per persona (convomem-arena #59) |

At n = 54 and p = 0.6, the standard error per category is about 0.07, half of v1's. The gate's
noise band is re-measured on v2 with an A/A run: the unchanged baseline run twice.

**The judge is frozen for every eval.** It is defined once as a **judge card**, a small file
next to `spec.toml` whose hash is part of the spec hash. A record whose judge card hash differs
can't be compared or gated. The card pins:

- **Model:** `claude-opus-5-5` (Opus 5.5), never the `opus` alias, which
  Claude Code can move to a newer model.
- **Route:** the loopback shim over Claude Code, and the Claude Code CLI version.
- **Prompts:** the official ConvoMem judge prompt per category, taken from the pinned
  convomem-arena version, with a hash of each prompt.
- **Settings:** effort, thinking off, maximum output tokens, and the verdict parser (RIGHT or
  WRONG). Claude Code doesn't expose temperature, so the card records that it is the default.
- **Calibration set:** 40 fixed (question, answer) pairs from dev personas, with verdicts
  frozen when the card is created.

Two things guard the freeze:

- **A calibration check at the start of every eval.** The judge re-grades the calibration set,
  bypassing the verdict cache. Under 95% agreement with the frozen verdicts, the run stops. That
  catches silent model drift behind a fixed ID, or a CLI change (`rsi judge check`).
- **A verdict cache** keyed by (judge card hash, request hash). The request is the rendered judge
  prompt, which holds the question, the gold answer and the reply. Re-scoring the same answers
  never calls the judge again, and a changed judge can't mix into old numbers.

Changing the card is a spec change: its own PR, then every anchor is re-judged from saved
answers (`rsi judge regrade`). The judge prompts and answers are kept, so re-judging needs no
rebuild. `rsi/README.md` ("The judge card", "`rsi judge`") has the commands and fields.

**One judge for everything.** The frozen Opus judge **replaces the `qwen3:30b-a3b` judge in
`rsi/eval/spec.toml`** (the `[judge]` table points at the judge card instead). It grades every
eval: the upper bound, every small-model stage, every `rsi eval` behind the gate, GEPA's scored
candidates, the judged pairs for DPO (#18), and `rsi eval-model` for adapters. No step uses a
second judge, so the signal a tuner optimizes and the score we report can't drift apart. The
verdict cache keeps the subscription cost down, because an answer is only ever judged once.
Where no judge is needed at all (capture and write probes, `exact_match`), those signals are
used as well, but never instead of the judge for a reported number.

### 4.2 Signals

| Signal | What it measures | Judge? |
|---|---|---|
| Capture probe | share of evidence facts in the buffer after the retrospectives (the PR #47 check, made a command) | no |
| Write probe | share of evidence facts in concept pages after consolidation | no |
| `exact_match` | answer contains the gold fact (`user_facts`, `changing_facts`) | no |
| Frozen Opus judge | RIGHT/WRONG for every category: every eval, GEPA candidate, DPO pair and reported score | subscription, cached per answer |

### 4.3 The progress metric: gap closed

For each target category, and for the mean of the targets:

```
gap closed = (stage score - small-model baseline) / (Claude upper bound - small-model baseline)
```

Every stage report gives accuracy per category, gap closed, paired per-question flips against
the previous stage, and abstention as the guardrail. All on spec v2 test, aggregates only. If
the small model ever beats the upper bound on a category, report it as above 100%. Don't cap it.

### 4.4 Cost and time

| Run | Where | Time (estimate) |
|---|---|---|
| Small model, one spec v2 split (6 personas x 3 seeds = 18 builds) | Mac, local | about 10 h with `qwen3:30b-a3b` (about 34 min per build today); **unknown** for a 4B model, probably faster |
| Claude upper bound, one split | Mac, Claude Code | **unknown**: bounded by subscription rate limits, not compute. Per build, about 16 retrospectives, a few consolidation runs, 12 questions and 12 Opus judgements |
| Replay, one persona, one seed | Mac | about 4.3 h |

**Subscription budget.** The upper bound runs once per split, and again only if Vellum's prompts
change in a way that would move it. Run it overnight with `acp.maxConcurrentSessions` at 1 or 2,
and with back-off and resume, as `docs/vellum-rsi-plan.md` section 1.1 plans. The number of
calls per build is unknown until phase 1 measures it.

### 4.5 Experiment tracking: every run in MLflow, readable without it

**The rule:** the run directory on disk is the source of truth, MLflow is the index and the UI,
and both live under `~/.vellum-rsi/`. Nothing is lost if the server is down, and anything can be
re-logged later.

**What is stored:**

| Layer | Contents | Format | Readable without the server? |
|---|---|---|---|
| Run directory, `~/.vellum-rsi/runs/<run id>/` | `record.json`, `summary.json`, `failures.jsonl`, per-question answers and verdicts, `build.json`, the candidate folder copy, the judge card, the model and adapter manifest, timings and Claude call counts | JSON, JSONL and plain text | yes: plain files |
| Run ledger, `~/.vellum-rsi/runs.jsonl` | one line per run: run id, kind (eval, gepa, train, probe, replay), phase, spec hash, judge card hash, candidate hash, git SHAs (Vellum, convomem-arena), model per call site, adapter hash, metrics per category and seed, gap closed, status, and whether MLflow logging worked | JSONL, append-only | yes: `jq`, pandas, DuckDB |
| MLflow tracking store | experiments `vellum-rsi-eval` (runs), `vellum-rsi-train`, `vellum-rsi-gepa` and `vellum-rsi` (turn traces), with params, metrics and tags; the run directory's path is the `rsi.run_dir` tag, and the folder itself stays on disk | SQLite `~/.vellum-rsi/mlflow/mlflow.db`, artifacts in `~/.vellum-rsi/mlflow/mlartifacts/` | yes: `mlflow ui` or `mlflow.search_runs()` with `sqlite:///` as the tracking URI read the same files with no server running |
| Exports | `rsi export` writes all runs to `exports/<date>/runs.csv` plus a copy of the ledger (Parquet, if wanted, from the CSV in MLflow's own venv, so rsi stays stdlib) | CSV | yes |
| Backups | `rsi backup`, run nightly: SQLite's online backup of `mlflow.db` (safe while the server runs), plus a copy of the ledger, the runs and optionally the artifacts, to `~/.vellum-rsi/backups/<date>/` (and Time Machine, if on) | SQLite, files | yes |

**How runs get in:**

1. Every `rsi` command that produces a run (eval, gepa, optimize, train, eval-model, compare,
   and later probe and the call-site runs) writes its run directory and ledger line **first**.
2. It then logs to MLflow. A failure is noted in the ledger (`mlflow: pending`) and never fails
   the run.
3. `rsi mlflow sync` re-logs every pending run from its run directory, so a run made while the
   server was down shows up later, and it is idempotent by run id. That also backfills runs
   recorded before this existed (`--backfill`), such as the M4 baseline.
4. The HTTP 405 in #42 came from calling MLflow's `experiments/get-by-name` with POST; it is a
   GET. Fixed with the ledger (#51).

**Privacy:** the run directories hold ConvoMem-derived synthetic text (answers, saves, pages).
They stay local. They're never committed or uploaded, and MLflow listens on loopback only.

**Other suggestions:**

- **Content hashes everywhere:** spec, judge card, candidate folder, adapter weights and dataset
  slice. Two runs are comparable exactly when their hashes say so, whichever tool reads them.
- **One MLflow parent run per stage report** (phase 2 anchors, phase 3 adapters, phase 4
  prompts), with child runs per eval. The gap-closed numbers then roll up in one view.
- **Don't add a second tracker** (W&B, DVC). It would need a service or a dependency, and the
  ledger plus SQLite already make the data portable.
- **Keep model weights and adapters outside MLflow artifacts** (`~/.vellum-rsi/adapters/`).
  Record their hash and path, so the database stays small and backups stay fast.

---

## 5. Phased roadmap

**Current scope (maintainer, 2026-11-30): stop at per-call-site evals.** Phases 0, 1 and 2 are in
scope. Phase 2 ends with a breakdown of how much each call site contributes to the gap between
the small model and Claude. The maintainer then decides the improvement steps. **Phases 3 to 5
(training, prompt tuning, the loop) are pending that decision.** They stay here as the candidate
path, not as committed work.

Each phase ends with a recorded result in `docs/vellum-rsi-plan.md` (aggregates only), even when
the result is REJECT.

### Phase 0: settle the yardstick (about 2 nights)

- Merge PR #47. Land spec v2 in its own PR: 6 + 6 personas, 3 questions per category, the chosen
  categories, Qdrant reset per persona (convomem-arena #59).
- Add the capture and write probes as `rsi` commands over existing snapshots.
- **Re-grade the 0.60 M4 baseline with the frozen Opus judge.** This works from the saved
  `answers.jsonl` of the two baseline runs, with no rebuild. Record it next to the qwen-judged
  numbers, with the per-category agreement between the two judges. From then on, the
  Opus-judged number is the baseline. (It needs the phase 1 judge shim, so this step runs as
  soon as that lands.)
- Experiment tracking (4.5): fix Vellum #42 (MLflow 405), add the run ledger, `rsi mlflow sync`
  and `rsi export`, set up nightly backups, and backfill the M4 runs.

**Accept when:**
- spec v2 is merged with its hash
- the probes reproduce the PR #47 counts on the v1 builds
- the M4 baseline has an Opus-judged score per category, recorded with the judge card hash and
  the agreement with the qwen judge
- #59 and #42 are closed
- with the MLflow server stopped, a new eval still finishes and writes its ledger line, and
  after a restart `rsi mlflow sync` logs it
- `rsi export` produces a CSV that holds every run, including the backfilled M4 baseline

### Phase 1: Claude plumbing (about 1 to 2 weeks of build)

- **M5 for the memory call sites:** `claude-code` open tool use with Vellum owning the loop (#56),
  in the order `memoryRetrospective`, then `memoryV2Consolidation`, then `mainAgent`. Claude
  Code's own tools and settings stay off, and Vellum still does the memory injection.
- **Opus judge shim and judge card:** a loopback OpenAI-compatible endpoint that answers judge
  prompts through Claude Code on the pinned full model ID, plus the judge card with its
  calibration set (4.1). It goes in `rsi/` and adds no paid endpoint. convomem-arena stays
  unchanged and only gets a new base URL.
- **Back-off and resume** on rate limits, so a long run picks up where it stopped.

**Accept when:** on a fresh test instance with synthetic data, a retrospective on Sonnet calls
`remember`, a consolidation on Sonnet writes a page, a chat turn on Sonnet answers with a v3
injection, and the shim returns parseable RIGHT/WRONG verdicts on the judge card's calibration set,
which then becomes the frozen reference. The calls per build and the wall time per build are recorded.

### Phase 2: the anchors and the per-call-site breakdown (about 1 to 2 weeks of nights)

**2a. Choose the small model.** Run a tool-use smoke test (a retrospective plus a consolidation
on one dev persona) on each candidate:

- `Qwen3-4B-Instruct-2507`: the project's pick, trainable on the Mac with mlx-lm.
- `Qwen3-1.7B`: the "even smaller" point.
- `gpt-oss:20b`: a reference point. Whether it can be fine-tuned on 48 GB is **unknown**.
- `qwen3:30b-a3b`: today's model.

Carry one model forward. The default is the smallest one that passes the smoke test.

**2b. The two anchors** on spec v2, dev and test, with the frozen Opus judge:

- **Small-model baseline:** every call site on the chosen small model, untrained.
- **Upper bound:** Sonnet and Haiku as in section 1.

**2c. Per-call-site breakdown** on spec v2 dev. Start from the Claude anchor and move one call
site group at a time to the small model (swap-out):

| Run | On the small model | Everything else | Answers |
|---|---|---|---|
| C-retro | `memoryRetrospective` | Claude | how much weak capture costs |
| C-cons | `memoryV2Consolidation` | Claude | how much weak filing costs |
| C-answer | `mainAgent` | Claude | how much weak answering costs |
| C-read | `memoryV3SelectL2` and `recall` | Claude | the read path. Likely a no-op while memories stay under 10 pages; the page counts say whether the selector ran |

Swap-in runs (one site on Claude, the rest small) are not run (maintainer decision,
2026-12-01): with a weak model on every other site, errors compound, so a strong site's gain is
masked (better capture is worth little if weak consolidation then drops the facts). Swapping out
from the upper bound measures each site against strong neighbours. `rsi callsites plan` still
writes the `s-` candidates, unused.

Each run reports:

- accuracy per target category and gap lost (its drop from the Claude anchor, as a share of the
  Claude minus small gap)
- the capture probe (facts in the buffer) and write probe (facts in pages)
- `rsi diagnose` labels (capture, consolidation, retrieval, answer) and page counts
- Claude calls and wall time

**Cost.** The `mainAgent` swap changes only answering, so it reuses the Claude anchor's cached
memory snapshots and is fast. The other three rebuild memory: the read-path swap too, because
consolidation calls `recall` and its turns get v3 selection while memory is built. Each rebuild is
about one spec v2 split, run in parallel on three test instances (`rsi eval --pool`). The swaps run on dev only, and the anchors on dev and test.

**Tables.** `rsi report anchors --small RUN --claude RUN` writes the anchor table, and
`rsi report callsites --small RUN --claude RUN --run c-retro=RUN ...` adds each swap's gap
lost. Both refuse runs from different specs, splits, personas or seeds, and leave a share out where the anchor gap is within noise (`rsi/README.md`).

**Interactions.** Swaps don't add up: each C-run is the loss from leaving that one site weak
while the others stay strong, so the shares can sum to more or less than one.

**Accept when:**
- both anchors are recorded per category on dev and test
- every C run is recorded on dev, with gap lost, the probes, the diagnose labels and the
  cost
- every run is in MLflow and the ledger, and shows up in `rsi export`
- a one-page **call-site report** in `docs/vellum-rsi-plan.md` (aggregates only) ranks the call
  sites by contribution, for the maintainer's decision

**End of current scope.**

### Phase 3 (pending decision): improve the model (fine-tuning and RL, about 2 to 3 weeks)

Train the chosen small model on the call sites the phase 2 report ranks highest. The likely order,
going by the M4 evidence:

1. **Distil capture (SFT):** the Sonnet retrospective runs on dev personas give
   conversation-to-saves pairs. QLoRA trains the small model to make the same `remember` calls
   for `memoryRetrospective`.
2. **Distil consolidation (SFT):** buffer-to-page edits from the Sonnet consolidation runs, for
   `memoryV2Consolidation`.
3. **Answering:** `exact_match`-rewarded GRPO (#17) for `user_facts` and `changing_facts`, and
   DPO from judged pairs (#18) for preferences, for `mainAgent`.

Serve each adapter with `mlx_lm.server` through the `openai-compatible` provider (#15). Start
with one adapter per call site, and merge or route them later (#16). Training reads dev
personas only.

**Accept when:** the trained model beats the untrained one on spec v2 dev **and** test (Opus
judge) on at least two target categories by more than the v2 noise band, with abstention not
regressing. Gap closed is reported per category. A REJECT is recorded per adapter that doesn't
help.

### Phase 4 (pending decision): tune Vellum's memory prompts on the fixed trained model (about 2 weeks)

The trained model and its adapters are frozen. The surfaces, cheapest signal first:

1. **Retrospective prompt** (#49): GEPA against the capture probe, finalists through spec v2.
2. **Consolidation prompt** (#11): GEPA against the write probe.
3. **`remember` guidance:** check it with one replay persona. Change it only on evidence.
4. **Selector prompt and retrieval config** (#10, #12): only once memories pass 10 pages.
5. **Write-path config** (#13): consolidation caps and `sweep_enabled`.

GEPA's reflection model can be Sonnet through Claude Code (D2 below). It reads only failing
synthetic traces.

**Accept when:** each promoted prompt passes `rsi compare` on spec v2 dev and test with the Opus
judge. The phase report gives gap closed for phase 2, then 3, then 4.

### Phase 5 (pending decision): the loop and the transfer check (#19)

- Run observe, diagnose, propose, gate, promote unattended overnight on the trained model.
- Re-run the upper bound with the phase 4 prompts. If they also lift Claude, the upper bound
  moves, and the report says so: the gap is measured against the bound in force at each stage.

**Accept when:** one unattended night produces a recorded PROMOTE or REJECT, and the final
report shows gap closed per stage.

### What this changes in the existing issues

- **#49 and #11 move to phase 4.** They run on the trained model, not on `qwen3:30b-a3b`. Their
  acceptance criteria change to spec v2 and the Opus judge.
- **#14, #17 and #18 move to phase 3.** #14 is rescoped from "answering adapters per category" to
  "adapters per call site" (capture, consolidation, answering).
- **New issues are needed:**
  - spec v2
  - capture and write probes
  - M5 for the memory call sites
  - the Opus judge shim and judge card
  - experiment tracking (ledger, sync, export, backups)
  - the small-model tool-use smoke test and baseline
  - the upper-bound run
  - capture and consolidation distillation
  - the stage report (gap closed)

  None are filed yet. Each will have Background / problem, What to fix and Acceptance criteria.

---

## 6. Decisions for the maintainer

| # | Decision | Status |
|---|---|---|
| D1 | Target model setup | **Decided:** small open model; Claude (Sonnet + Haiku, Opus judge) as the upper bound |
| D2 | May the Claude route run tuning helpers too (GEPA reflection on Sonnet, synthetic traces only)? | Recommend yes. It's the same subscription path as the upper bound. |
| D3 | Grow the eval | **Decided:** yes. The spec v2 shape in 4.1 needs a nod |
| D4 | Ever score on personal data from pensieve-traces? | Recommend report-only, local models only, after phase 4 |
| D5 | Which three categories | **Decided:** A (`user_facts`, `changing_facts`, `preferences`), abstention as a guardrail |
| D9 | Judge | **Decided:** Opus, frozen through a judge card for every eval |
| D10 | Tracking | **Decided:** every run in MLflow and readable without it (4.5). The ledger, export and backup design needs a nod |
| D6 | Merge PR #47? | Recommend merging |
| D7 | Sonnet/Haiku split per call site (section 1) | Recommend as proposed, plus one all-Sonnet run |
| D8 | Which small model to carry forward | Decided by phase 2's numbers. The default is Qwen3-4B |

---

## 7. What we don't know yet

- How many Claude calls one build takes, and whether the subscription allows a full spec v2
  split per night.
- How much work M5 is for agent call sites. The bridge design is in the RSI plan, but nothing is
  built.
- Whether a 4B or 1.7B model can drive the retrospective and consolidation agents through tool
  calls at all.
- Whether `gpt-oss:20b` can be fine-tuned on a 48 GB Mac with MLX.
- How big the gap between the small model and Claude is. If it's small, training matters less
  than prompts.
- Whether the Opus judge and the qwen judge disagree enough to change past conclusions. Phase 0
  re-grades the M4 baseline to find out.
- Whether distilled capture generalizes to personas outside ConvoMem's style. Only the
  report-only personal split (D4) can tell.
