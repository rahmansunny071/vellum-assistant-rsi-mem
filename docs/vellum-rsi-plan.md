# Vellum-RSI: plan

**Status:** written 2026-11-15. M1 and M2 are done; the rest is tracked as factory lanes (see "Approaches and lanes").

Vellum-RSI is this fork of Vellum, set up so the assistant's memory system improves itself
in a loop: observe real conversations, measure memory quality with ConvoMem-style metrics
and user feedback, propose a change (config, prompt, or code), test it, and keep it only if
it measurably helps. The aim is a personal assistant whose memory gets better per
personalization **topic**: `tech-learning`, `finances`, `home-care`, `home-buying` and
`business` to start, with more added over time.

The plan has three parts:

1. **Vellum pre-requisites** (this repo): Claude Code as the model provider over ACP, and
   full instrumentation of every conversation and memory decision.
2. **Dataset pre-requisite** (`personalmem-arena`, a local-only sibling project next to
   `convomem-arena`): a ConvoMem-format dataset built from your own Claude Code history.
   Planned separately in `personalmem-arena/docs/personal-dataset-plan.md`. That project
   has no GitHub remote yet, so the plan is only on your machine.
3. **Memory tuning** (this repo + personalmem-arena): the improvement loop itself.

```mermaid
graph LR
    CHAT["Conversations<br/>(Vellum on Claude Code)"] --> TRACE["MLflow traces<br/>+ Vellum logs"]
    FB["User feedback"] --> TRACE
    HIST["~/.claude/projects<br/>history"] --> DS["Personal ConvoMem<br/>dataset (per topic)"]
    TRACE --> DS
    TRACE --> DIAG["Diagnose failures<br/>(write / retrieve / answer)"]
    DS --> EVAL["Eval harness<br/>(convomem-arena judges)"]
    DIAG --> PROP["Propose candidate<br/>(config / prompt / code)"]
    PROP --> EVAL
    EVAL --> GATE{"Beats baseline,<br/>no regressions?"}
    GATE -- yes --> PROMOTE["Promote<br/>(config / prompt / PR)"]
    GATE -- no --> DIAG
    PROMOTE --> CHAT
```

---

## 0. What already exists (verified in this checkout)

| Need | Already in Vellum | Gap |
|---|---|---|
| Talk to Claude Code over ACP | `assistant/src/acp/`: `AcpSessionManager`, agent resolution with bundled `claude`/`codex` profiles, auto-install of the adapter binary, Claude OAuth/token refresh, `model-config.ts` | ACP is used only as a **spawned sub-agent** (`acp_spawn` tool, `/v1/acp/spawn`). It is not a `Provider`, so the main agent and memory jobs can't run on it. |
| Pluggable model providers | `Provider` interface (`assistant/src/providers/types.ts`, `sendMessage`), registry, and **per-call-site routing** (`llm.callSites.<id>.provider`, `providers/call-site-routing.ts`) | No ACP-backed provider. |
| Per-call LLM logging | `llm_request_logs` table: full request/response payloads, `callSite`, latency breakdown (`persistence/schema/infrastructure.ts`) | Stored as raw blobs in SQLite, with no trace tree, no feedback and no experiment tracking. |
| Memory diagnostics | `memory_recall_logs` (memory DB), v3 `selection-log-store.ts` / `pool-log-store.ts`, `memory_recalled` SSE event | Not joined to the answer or to feedback. |
| Memory tuning surface | `substrate/tuning.ts` (dense/sparse weights, BM25 k1/b, consolidation interval/caps, `consolidation_prompt_path`), `v3/tuning-profile.ts` (lane K's, selector, edge lanes, 10-page lean-profile threshold), `prompt-override.ts` | No harness that scores a change. |
| Memory-relevant call sites | `memoryV2Consolidation`, `memoryV3SelectL2`, `memoryRetrospective`, `memoryV2Sweep`, `recall` (`config/schemas/llm.ts`) | Run on whatever the default provider is. |

---

## Part 1: Vellum pre-requisites

### 1.1 Claude Code (Opus 5.5, high effort) as Vellum's provider over ACP

**Goal:** any Vellum call site, and in particular the main agent and the memory call sites,
can run on a Claude Code session using `claude-opus-5-5` at `high` effort, selected per call
site in config.

**The core design problem.** Vellum's `Provider` contract is "give me a completion,
possibly with tool calls that *I* (Vellum's agent loop) execute." Claude Code over ACP is
the opposite: a full agent that runs its own loop and executes its own tools. It streams
`session/update` notifications back and never hands a raw `tool_use` to the client.
Bridging this needs a decision about who owns the tool loop.

**Chosen design (2026-11-30, #56): Vellum owns the loop, with prompted tool calls.** The
`claude-code` provider (`assistant/src/providers/claude-code/`) renders Vellum's offered tools
(name, description, JSON Schema) and the transcript, including earlier tool calls and results
with their ids, into one prompt, and asks for one JSON object `{"text", "tool_calls"}`. Calls to
offered tools come back as `tool_use` blocks with fresh ids and stop reason `tool_use`; Vellum's
agent loop runs them as for any provider, so permissions and the memory tools stay Vellum's.
Calls to tools that weren't offered are dropped and logged. On long agentic prompts (such as
consolidation) Claude sometimes answers in its native `<invoke name=...><parameter name=...>`
markup instead, chaining many calls as if their results were known; the provider takes the first
complete call to an offered tool as a `tool_use` block (string-typed parameters raw, others as
JSON), keeps the text before it and drops the rest, so the model continues from the real result.
Any other reply comes back as text. Claude Code's own tools and settings stay off, and each request is a fresh,
stateless ACP session. This needs no MCP bridge, no ACP session per conversation and no
mapping of Claude Code tool notifications, at the cost of prompted (not native) tool calling. A
full model ID such as `claude-sonnet-5-5` is pinned through the session meta and accepted when
the adapter serves its family. A model the adapter doesn't serve fails the call, and so does a
session the adapter moved to another family (`ANTHROPIC_MODEL` or a model in Claude Code's own
settings, which the adapter reads despite `settingSources: []`). `rawResponse.servedModel` is the
pinned ID after that check, not a value Claude Code reports; the adapter's own option is in
`rawResponse.adapterModel`. This is M5's state now: every call site can run on
`claude-code`.

The MCP design below was the earlier recommendation and is kept for reference.

**Earlier design: Claude Code owns the loop; Vellum's tools are exposed to it over MCP.**

- New provider `acp` (`assistant/src/providers/acp/`) implementing `Provider`.
- One ACP session per Vellum conversation, reused across turns, managed by the existing
  `AcpSessionManager` (respects `acp.maxConcurrentSessions`).
- On `session/new`, pass an **MCP server that exposes Vellum's tool registry** (`memory`
  tools such as `remember`, plus the rest of Vellum's tools). Claude Code then calls Vellum
  tools through MCP, so Vellum's permissions/approvals stay in force inside Vellum's tool
  executor.
- Turn off Claude Code's own built-in file/shell tools for the assistant role (allow-list
  only the Vellum MCP tools), so the model can't bypass Vellum's sandbox.
- Pass Vellum's assembled system prompt, including the v3 `<memory>` injection and the
  static `<info>` block, as the session's system prompt / turn prefix. **Memory injection
  must stay Vellum's job**, or the memory system being tuned is no longer in the path.
- Map ACP `agent_message_chunk` → Vellum text deltas, ACP tool-call notifications →
  Vellum `tool_progress` events, and the stop reason → `stop-reasons.ts`.
- Model and effort: set `claude-opus-5-5` + `high` through the ACP session config path that
  `acp/model-config.ts` already uses.
- `countInputTokens` is not available, so leave it unset; callers already fall back to the
  local estimator.

**Rollout in three steps, cheapest first:**

1. **One-shot call sites** (no tools): `memoryV3SelectL2`, `conversationTitle`,
   `conversationSummarization`. Each request is a single ACP prompt turn on a fresh or
   pooled session. This proves the transport and the latency budget.
2. **Memory agent call sites**: `memoryV2Consolidation` and `memoryRetrospective`. These are
   background agent runs that write concept pages through file tools, so they need the MCP
   bridge for the page-writing tools.
3. **`mainAgent`**: full chat on Claude Code with Vellum tools over MCP.

Config example for the target state:

```jsonc
"llm": {
  "callSites": {
    "mainAgent":             { "provider": "acp", "model": "claude-opus-5-5", "effort": "high" },
    "memoryV2Consolidation": { "provider": "acp", "model": "claude-opus-5-5", "effort": "high" },
    "memoryV3SelectL2":      { "provider": "acp", "model": "claude-opus-5-5", "effort": "low" }
  }
}
```

**Risks and open questions**

- **Latency:** session start plus Claude Code's own system prompt add time to first token.
  Measure in step 1 before committing `mainAgent`. The v3 selector runs on every turn, so
  it may need a cheaper model even if everything else is Opus.
- **Usage terms and limits (decided: Claude Code only, see Decisions):** all model calls,
  including automated eval and tuning runs, go through Claude Code on your subscription.
  That makes subscription rate limits the main constraint on how fast the loop can run, so
  the plan has to budget for them:
  - a global request budget per tuning run, and `acp.maxConcurrentSessions` of 1–2 for
    eval runs
  - back-off and resume: a run that hits a rate limit pauses and continues later from
    its last finished item, instead of failing
  - Stage A snapshots are cached hard (Part 3.1), so the expensive memory-building runs
    happen rarely
  - cheap call sites (the per-turn selector, topic classifier) at `low` effort, and
    no-LLM metrics (evidence recall) used for most tuning decisions
  - long eval runs scheduled overnight, when you aren't using the subscription
  - re-check the current Claude Code usage terms for this kind of automated use before
    M6. The existing `anthropic` provider stays available as a fallback, with no code
    changes, if limits or terms become a blocker.
- **Double memory:** Claude Code has its own memory (`CLAUDE.md`, auto-memory). Disable it
  for these sessions, or ConvoMem scores will reflect Claude Code's memory instead of
  Vellum's.
- **Alternative if ACP proves awkward:** the Claude Agent SDK, which gives a programmatic
  agent loop with custom tools in-process. Keep the `Provider` boundary the same so the
  choice can be swapped.

**Done when:** a Vellum chat on `mainAgent = acp` can call `remember`, the next turn
shows a v3 `<memory>` injection, and the turn appears in `llm_request_logs` with
`provider = acp`.

### 1.2 Instrument and store every chat (MLflow)

**Goal:** every turn, memory decision, background memory job and piece of feedback is
recorded in one place that can be queried, joined and used to score candidates.

**Why MLflow fits:** MLflow 3 Tracing records trace trees (spans with inputs, outputs and
timing), has a TypeScript tracing SDK built on OpenTelemetry, and supports **assessments**
(human feedback and LLM-judge scores attached to a trace). MLflow also does
experiment tracking (runs, params, metrics, artifacts), which the tuning loop needs anyway.

**Storage:** MLflow stores traces and runs in its **backend store**, which is a SQL
database (SQLite or Postgres) out of the box, with large payloads in an artifact store.
A separate database is **not** needed for v1. Use:

```bash
mlflow server --backend-store-uri sqlite:///$HOME/.vellum-rsi/mlflow.db \
  --default-artifact-root $HOME/.vellum-rsi/mlartifacts --host 127.0.0.1 --port 5000
```

Move to Postgres only if you start running SQL joins across Vellum's own tables and MLflow
data. Vellum's SQLite stays the system of record. MLflow is the analysis copy.

**Trace shape (one trace per user turn):**

```
turn  (conversationId, messageId, topic, memoryTier, configHash, gitSha)
├─ memory.retrieve          lanes → pool → selector → injected sections (+ token count)
│  ├─ lane.<name>           candidates with scores
│  └─ llm.memoryV3SelectL2
├─ llm.mainAgent            request/response (redacted), latency breakdown
│  └─ tool.<name>           e.g. tool.remember with the saved fact
└─ assessments              user thumbs/correction, judge scores, evidence recall
```

Background jobs (`memory_v2_consolidate`, `memory_v3_maintain`, retrospective) get their
own traces, linked by `conversationId` and the buffer entries they consumed. This makes
"the fact was said → buffered → filed into page X → retrieved on turn Y" traceable end to end.

**Implementation:**

- A small `assistant/src/telemetry/mlflow/` module: OTel exporter config, span helpers,
  and redaction. No-op when `telemetry.mlflow.enabled` is false.
- Spans are emitted from the code that already writes `llm_request_logs`,
  `memory_recall_logs` and the v3 selection/pool logs, so there's one hook per existing log.
- **Feedback capture:** thumbs up/down, a free-text correction and a "you forgot X"
  action in the chat UI. Store each in a local table and as an MLflow assessment on the
  turn's trace.
- **Implicit feedback:** an LLM pass over recent turns flags corrections ("no, I said…"),
  repeated questions and abstentions, and logs them as assessments with
  `source = auto`.
- **Backfill:** a one-off script that replays existing `llm_request_logs` rows into MLflow.
- **Redaction:** secrets, account numbers and financial amounts are replaced with
  placeholders before export, using the same reversible scheme and private value store as
  the dataset (personalmem-arena plan, step 3). MLflow listens on localhost only, and nothing
  leaves the machine.

**Done when:** one chat turn shows up in the MLflow UI as a trace with the
retrieve/agent/tool spans, a thumbs-down in the UI appears as an assessment on it, and a
consolidation run is visible as its own linked trace.

### 1.3 Topics as a first-class concept

The tuning targets are per topic, so Vellum needs to know which topic a turn belongs to.

- A topic registry (`~/.vellum-rsi/topics.yaml`): id, description, example phrases. Adding a
  topic is a registry edit, not a code change. The same file drives dataset labeling in
  personalmem-arena.
- A cheap per-turn topic classifier, multi-label with an `other` label. It writes `topic` onto the trace
  and the conversation.
- Optional later step (a harness-level candidate, Part 3): topic-aware memory, such as
  topic tags on concept pages, a topic lane, or per-topic consolidation guidance.

---

## Part 2: Dataset pre-requisite (summary)

Planned in detail in the local-only `personalmem-arena` project
(`personalmem-arena/docs/personal-dataset-plan.md`). In short: parse
`~/.claude/projects/**/*.jsonl` into user/assistant dialogue, split it into episodes,
redact it, label episodes by topic, generate questions for the six ConvoMem categories
with evidence pointers, validate them, and write them in ConvoMem's file layout.
personalmem-arena then exposes the dataset as its own verifiers environment, reusing
convomem-arena as a library (`EvidenceStream` / `mix()` / judges) with convomem-arena
itself left unchanged.
Once Vellum is instrumented, Vellum's own conversations become a second source for the
same pipeline.

---

## Part 3: Memory tuning (the RSI loop)

### 3.1 Evaluation harness

This supersedes `benchmarking/assistant-benchmarking-dimensions.md` §6a, which needs these
corrections for v3:

- Wait on `memory_v2_consolidate`, `memory_v2_reembed` and `memory_v3_maintain`, not
  `graph_extract` / `embed_segment`. Those are v1 jobs and are suppressed under the
  substrate.
- Replaying turns does not write memory by itself. Memory is written only when the agent
  calls `remember` or `memory.substrate.sweep_enabled` is on. Consolidation then runs on
  an 8h interval or at 100 buffer lines, so force it with `POST /v1/consolidation/run-now`.
- v3 recall is an automatic `<memory>` injection, not a tool call. Read the injected
  sections from the v3 selection log (or the new MLflow span) instead of a `recall`
  `tool_result`.
- Below 10 concept pages (`MEMORY_V3_FULL_PROFILE_MIN_PAGES`) v3 runs the lean profile
  (no dense lane, no selector). Small histories never exercise the full retrieval path, so
  either use contexts large enough to cross it or report the two profiles separately.

**The harness has two stages, so the expensive half is cached:**

- **Stage A, build memory (slow, cached):** for each dataset history: start a fresh
  instance (`vellum hatch --disable-platform`), replay the conversations as real turns,
  force consolidation, wait for the jobs to finish, and **snapshot the workspace**. The
  cache key is `(history id, write-path config hash, git sha)`.
- **Stage B, recall and answer (fast, repeatable):** restore the snapshot, apply a recall
  config, ask each question, and score it. Only re-run Stage A when a candidate changes
  the write path.

**Metrics, all recorded per topic × ConvoMem category:**

| Metric | What it isolates | Cost |
|---|---|---|
| **Evidence recall@injection**: share of evidence conversations whose content appears in the injected `<memory>` sections | Saving + retrieval, with no answering model involved | Cheap, no LLM |
| **Write recall**: share of evidence facts that exist anywhere in concept pages after Stage A | Saving only (did consolidation keep the fact?) | Cheap (string/LLM match) |
| **Judged accuracy**: convomem-arena `judge_for(category, …)` RIGHT/WRONG | End-to-end | Judge call |
| **Abstention precision**: correctly says "not mentioned" | Over-recall or hallucination | Judge call |
| **Injection cost**: tokens injected per turn, selector latency | Efficiency guardrail | Free (from traces) |
| **Online**: thumbs-down rate, correction rate, "you forgot" rate per topic | Real-world quality | From MLflow assessments |

The low-vs-high evidence-recall split (borrowed from convomem-arena's `tools` mode) tells
a **memory failure** (evidence never injected) apart from an **answering failure**
(evidence injected, answer still wrong). Only memory failures are targets for memory
tuning.

`rsi diagnose <run-id>` (#8, `rsi/README.md`) labels every wrong answer from what `vellum_eval`
measured per question with string matching: `write_miss` (answer in no concept page),
`retrieval_miss` (in a page, not injected), `answer_miss` (injected, still wrong),
`over_injection` (abstention answered wrongly while memory was injected), `no_memory` (non-fact
question, nothing injected) and `error`. Labels go to `failures.jsonl` and per-category counts into
the record; write and retrieval misses are the memory failures to tune.

### 3.2 What gets tuned, cheapest first

1. **Config parameters**, by black-box search (Optuna-style) over Stage B:
   `dense_weight`, `sparse_weight`, `bm25_k1`, `bm25_b`, `ann_candidate_limit`, the v3 lane
   sizes (`hotSetK`, `freshSetK`, `needleK`, `denseK`, `spanQueryK`, edge caps), and
   `selectorEnabled`. Write-path parameters (`sweep_enabled`, consolidation caps) need
   Stage A per trial, so search those on a small subset.

   `rsi optimize --surface retrieval-config` (#12) searches the v3 read-path keys (lane sizes,
   edge caps, `selectorEnabled`) inside documented bounds, with GEPA's `optimize_anything` or a
   seeded random search as the baseline. The substrate keys (`dense_weight`, `sparse_weight`,
   `bm25_k1`, `bm25_b`, `ann_candidate_limit`) are not in it yet: rsi classes `memory.substrate.*`
   as write path, so they go with #13's Stage A search. The v3 values only apply once a memory has
   10 concept pages.

2. **Prompts**, by reflective prompt optimization (the GEPA / "optimize-anything" style:
   an LLM reads failing traces and judge feedback, proposes a revised text, and the
   harness scores it):
   - the consolidation prompt (`consolidation_prompt_path`). This is the biggest lever on
     write recall.
   - the v3 selector prompt (`memoryV3SelectL2`)
   - the `remember` tool description and the system guidance on *when* to remember
   - the retrospective prompt and the per-topic consolidation guidance

Candidates (#9, `rsi/README.md` "Candidates") carry both kinds: a folder with `candidate.toml`,
prompt files for the selector, router, consolidation or retrospective surface, and `memory.*` config
keys. `rsi eval --candidate` hands them to `vellum_eval` as an overlay applied after every restore of
the clean bundle (convomem-arena#49), so scoring a candidate needs no manual setup or undo.

`rsi gepa --surface selector` (#10) runs GEPA on the dev slice with that evaluator: each proposed
selector prompt is a candidate folder, scored per (persona, seed) with failure labels as GEPA's
feedback, reflected on by a local model, and resumable. The first real run's aggregates go here
once it has run on the Mac.

`rsi gepa --surface consolidation --article-shape v3 --max-tasks 2` (#11) does the same for the
consolidation prompt, the write-path lever for `changing_facts`. Every proposal rebuilds memory
(Stage A) per task, so it runs on a small dev subset overnight. A proposal that drops one of the
template's placeholders (`{{CUTOFF}}`, `{{BUFFER_ENTRIES}}`, ...) scores 0 without running. The
retrospective prompt works the same way from `--seed-prompt`.

3. **Harness-level changes**, proposed as code: topic-aware page tagging, a topic lane,
   changes to how sections are split, new lanes, or different scoring. Claude Code (the same
   Opus 5.5 that runs Vellum) proposes a patch in a git worktree, runs the unit tests and the
   memory-tier boundary guard test, and runs Stage A+B. A passing candidate becomes a PR
   for **your** review. Code changes are never merged automatically.

### 3.3 The loop

Each iteration is one MLflow experiment run (params = candidate, metrics = harness
scores, artifacts = prompt text or diff).

1. **Observe:** pull the last N days of traces and assessments. Re-run dataset generation
   on new conversations (incremental).
2. **Diagnose:** cluster failures by topic × category × failure type (write miss,
   retrieval miss, answer miss, over-injection). Pick the largest memory-failure cluster.
3. **Propose:** generate k candidates at the cheapest level that could fix that cluster
   (config → prompt → code).
4. **Evaluate:** Stage B on the **dev** split, plus Stage A if the write path changed.
5. **Gate:** promote only if the candidate
   - beats the current baseline on the target cluster by a set margin, with repeated
     seeds to separate signal from noise
   - shows no significant regression on any other topic or category (the per-topic
     guardrail that keeps `finances` from getting worse while `tech-learning` improves)
   - stays within the injection-token and latency budgets
   - passes the existing test suite (code candidates)
6. **Promote:** config and prompt changes are committed to a `vellum-rsi` config
   directory, and code goes up as a PR. Only then is the **test** split run, and the result
   recorded. Baseline = the promoted candidate.

### 3.4 Guardrails (the parts that keep "self-improvement" honest)

- **The evaluator is frozen.** Candidates can't modify the judges, dataset, harness or
  metrics. Those change only by your commit, and the loop refuses to run when they're dirty.
- **The test split is held out.** Tune on dev, report on test, and refresh test
  periodically from conversations newer than anything the tuner has seen.
- **Judge independence:** where possible the judge model differs from the candidate
  generator, and a sample of judge calls is checked by hand each cycle.
- **Budget caps** on each run for tokens and wall-clock, and a kill switch.
- **Rollback:** every promoted change records its baseline, and one command restores it.
- **Privacy:** all data stays local (`~/.vellum-rsi/`). The dataset and MLflow store are
  never pushed to a remote or a hub.

---

## Milestones

| # | Milestone | Done when |
|---|---|---|
| M1 | ACP provider, one-shot call sites | **Done 2026-11-16** (branch `vellum-rsi-m1-acp-provider`): the selector, titles and summaries run on the `claude-code` provider; see "M1 results" |
| M2 | MLflow tracing + feedback | **Done 2026-11-16** (branch `vellum-rsi-m2-mlflow`): turn traces with retrieve/model/tool spans, CLI thumbs-down as an assessment, and a consolidation job as its own trace; the UI thumbs is still to do. See "M2 results" |
| M3 | Personal dataset v0 | `vf-validate personalmem-arena` passes on the local dataset (see personalmem-arena plan) |
| M4 | Stage A/B harness | Baseline scores per topic × category with snapshot caching. **Done:** `rsi eval`, the score record, `rsi compare`, `rsi baseline set` and the snapshot cache are in; the first baseline is recorded (see "M4 results") |
| M5 | ACP provider, memory agents + main agent | Consolidation and chat run on Opus 5.5 high via ACP |
| M6 | Loop v1: config + prompt tuning | One promoted candidate with a dev gain and no test regression, logged in MLflow |
| M7 | Loop v2: harness-level proposals | Claude Code opens a memory-code PR that passes the gate |
| M8 | Online loop | Weekly run driven by new conversations and feedback |

M1–M2 and M3 are independent and can run in parallel.

## Approaches and lanes (2026-11-29)

Work from here runs through the agent factory (`docs/factory.md`). **The goal:** the assistant beats
its own previous ConvoMem score on the dev split, with no category regressing, and the gain holds on the
held-out test personas. "Score" is judged accuracy per ConvoMem category from convomem-arena's
`vellum_eval` with the official judges, on a frozen spec (categories, persona split, seeds, judge
model). Each split's questions and histories are frozen per spec in `rsi/eval/splits/` (ids
and plan hashes; `rsi splits freeze`, checked by every `rsi eval`). Starting categories: `changing_facts`, `abstention`, `preferences`, plus `user_facts` for RL.

Three ways to beat the score, cheapest first, all scored by the same evaluator and gated by the same
`rsi compare`:

1. **Memory-prompt tuning with GEPA:** the selector prompt (read path, cheap), then the consolidation
   prompt (write path). Vellum already loads these prompts from override files
   (`assistant/src/plugins/defaults/memory/prompt-override.ts`), so candidates are text, not code.
2. **`optimize_anything` over the memory config:** retrieval weights, BM25 and v3 lane sizes, later the
   write-path keys and small code-level changes (always a PR for review).
3. **Small local models:** QLoRA adapters per memory type on Qwen3-4B-Instruct-2507 (mlx-lm), and RL
   (GRPO with mlx-lm-lora on Qwen3-1.7B, or DPO from judged pairs) on the M5 Pro. Prime's RL trainer
   needs NVIDIA GPUs, so it is out. A winning adapter is served with `mlx_lm.server` and reached
   through the existing `openai-compatible` provider for one call site.

   `rsi train sft` and `rsi eval-model` (#14, `rsi/README.md`) train one QLoRA adapter per category
   with mlx-lm from `rsi/train/sft.toml` and score base against base plus adapter on test-persona
   rows with the official judges (convomem-arena's `score_export`). Results table: pending the first
   run on the Mac.

   `rsi train grpo` (#17) trains a GRPO adapter on Qwen3-1.7B with mlx-lm-lora from
   `rsi/train/grpo.toml` on `changing_facts` and `user_facts`, rewarded by convomem-arena's
   `exact_match` (`rsi/train/grpo_rewards.py`). It is scored the same way with `rsi eval-model`;
   the reward itself is never reported. Results table: pending the first run on the Mac.

   `rsi train dpo` (#18) is the cheaper preference route on the same base: the base model answers
   each dev row several times, the official judges label the replies, and one judged-right and one
   judged-wrong reply per row make a DPO pair (mlx-lm-lora, `rsi/train/dpo.toml`). Scored with
   `rsi eval-model` against GRPO on the same test personas. Results table: pending the first run.

The Python side (eval runner, optimizers, trainers) lives in a new `rsi/` uv subproject, so ML
dependencies never enter the Bun workspace. The evaluator stays in convomem-arena, pinned by version,
which keeps it frozen from this repo's point of view.

| Lane | Priority | Issues, in order | Depends on |
|---|---|---|---|
| #20 Score the assistant and record its baseline (main path) | P0 | #5 eval runner and score record, #6 `rsi compare` and first baseline, #7 snapshot cache | convomem-arena#28 |
| #21 Diagnose memory failures | P1 | #8 failure labels (write, retrieval, answer, over-injection), #2 OpenTelemetry phase 1 (P3) | #5 |
| #22 Tune memory prompts with GEPA | P1 | #9 candidates, #10 GEPA on the selector prompt, #11 GEPA on the consolidation prompt | #6, #8 |
| #23 Optimize the memory config with optimize_anything | P2 | #12 retrieval config, #13 write-path and code candidates | #9 |
| #24 Fine-tune small models with QLoRA adapters | P2 | #14 adapters per memory type, #15 serve and route a call site, #16 route or merge adapters | convomem-arena#29, #5 |
| #25 RL-train a small model on the Mac | P2 | #17 GRPO, #18 DPO from judged pairs | convomem-arena#29, #14 |
| #26 Close the self-improvement loop | P3 | #19 the loop | #6, #8, one promoted candidate |

convomem-arena lane #30 adds what this repo needs from the evaluator: `vellum_eval` categories, a
persona-level dev/test split, local datasets and `summary.json` (#28), and a training export plus
reward function for local trainers (#29). Lanes #20 and #21 can start once #28 lands; #24 and #25 need
#29. Lanes #22, #24 and #25 can run in parallel once their dependencies are in.

## M1 results (2026-11-16)

**What was built** (`assistant/src/providers/claude-code/`): a keyless `claude-code`
provider (catalog models `opus` / `sonnet` / `haiku`, Claude Code's own aliases).
The design differs from 1.1's "Claude Code owns the loop" target, because M1 only needs
completions:

- One shared `claude-agent-acp` process. Each call opens a fresh ACP session with `_meta`:
  - `systemPrompt`: Vellum's prompt replaces Claude Code's
  - `disableBuiltInTools: true`
  - `claudeCode.options.settingSources: []`, so the user's `~/.claude` settings,
    CLAUDE.md and Claude Code memory never load

  The session is pinned to the profile's model and effort, prompted, and always closed.
  Token usage comes from the ACP prompt response.
- **Forced single-tool calls are emulated:** the model is asked for JSON matching the tool
  schema, and the reply is returned as a `tool_use` block. This is how the v3 selector
  (`tool_choice` on `select_pages`) works unchanged. Open tool use is refused with a clear
  error until M5.
- Credentials come from the existing ACP spawn path (`acp/claude_oauth_token` in the
  assistant vault). A snapshot restore wipes it, so `rsi` passes `~/.vellum-rsi/claude-token`
  to `vellum_eval --credential`, which stores it again after every restore (`rsi/README.md`).

**Live test** on `vellum-rsi-m1` (hatched from the M1 worktree, `--disable-platform`):
chat stays on `qwen-local` (Ollama), and `memoryV3SelectL2`, `conversationTitle` and
`conversationSummarization` are routed to a `claude-opus` profile (Opus, effort `high`).
Twelve fictional concept pages were ingested so v3 leaves its under-10-page lean profile
and runs the selector.

| Measurement | Result |
|---|---|
| Direct `inference send` × 4 (wall time, including ~1 s CLI start) | 3.8 / 5.9 / 3.8 / 4.0 s, all correct |
| v3 selector (`memoryV3SelectL2`) on a chat turn | **~4.3 s**, `selector_ran = 1`, 162 candidates → 3 chosen; the JSON parsed into a valid selection |
| Conversation title | ~3.4 s, title generated |
| Main reply (qwen, for comparison) | 27.8 s |

**Findings:**

- **The selector sits on the time-to-first-token path:** about 4.3 s at Opus/high before the
  main model starts. Before M5 moves chat to Claude, try the selector at `low` effort or on
  `sonnet` / `haiku` (a separate profile), and measure again.
- **A first memory-quality miss, of the `changing_facts` kind.** Asked "what is my grocery
  budget now and what was it before?", the pool held the page lead and its `Budget` section
  (needle and dense lanes), but **not** its `History` section (520 → 640). So the answer
  had the current value and correctly said memory had no earlier one. The selector chose
  well from what it was offered; the gap is in section-level retrieval. This is an early
  test case for the tuning loop (Part 3).
- **Noise, not failure:** Vellum's ACP code logs every adapter stderr line at ERROR
  (`[session/create] … phase=settings`). Worth downgrading before MLflow traces count
  errors.
- **Pre-existing config gap:** the background `memoryRetrospective` agent routes to a
  seeded Anthropic profile whose connection doesn't exist on this instance, so it fails
  with `ConnectionResolutionError`. It is a tool-using agent run, so M1 can't take it;
  route it to `qwen-local` for now, and to `claude-code` in M5.
- **Not covered by M1:** ACP calls don't write `llm_request_logs` rows (only
  conversation-model calls do), so their timings come from daemon logs and the provider's
  `rawResponse.timings`. Request-level tracing of these calls is M2's job.

## M2 results (2026-11-16)

**Server:** MLflow 3.17.2 (the newest release older than two weeks) in
`~/.vellum-rsi/mlflow/.venv`, run as
`mlflow server --backend-store-uri sqlite:///$HOME/.vellum-rsi/mlflow/mlflow.db --host 127.0.0.1 --port 5055`
(port 5000 is taken by macOS AirPlay). It ingests OTLP/JSON at `/v1/traces` (experiment
chosen by the `x-mlflow-experiment-id` header) and has an assessments API. Both were checked
before writing Vellum code, so **no MLflow SDK dependency was added**; the TypeScript
`mlflow-tracing` package (0.1.x) was judged too immature.

**What was built** (`assistant/src/telemetry/mlflow/`, plugin `defaults/mlflow-tracing`):

- **Config `mlflowTracing`:** `enabled` (default false), `endpoint` (loopback only, enforced
  by the schema), `experimentName` (default `vellum-rsi`), `captureContent`
  (`full` = secret-redacted text through Vellum's `redactSecrets`, or `metadata` = sizes only),
  and `maxContentChars`.
- **Every model call is a span:** a wrapper in `UsageTrackingProvider.sendMessage`, the one
  layer each leaf provider call passes through once. This covers the one-shot call sites
  (selector, title, summaries) that the agent-loop hooks never see. Spans carry the call site,
  provider, model, stop reason and `mlflow.chat.tokenUsage`.
- **Turn traces:** opened at `user-prompt-submit` and closed at `stop`. Spans recorded for a
  conversation shortly before the turn opens (the memory selector runs first) are adopted into
  it; any that no turn adopts within 60 s become standalone `call` traces. `post-tool-use` adds
  `tool.<name>` spans, and v3's `writeTurnLog` adds a `memory.v3.retrieve` span (pool size, lane
  mix, selector ran, chosen sections). `session.id` = conversation id, and searchable trace tags
  are `vellum.kind`, `vellum.conversation_id` and `vellum.user_message_id`.
- **Job traces:** the memory worker's `processJob` wraps each handler, and model calls inside
  nest through AsyncLocalStorage. Only jobs that call a model (or fail) are exported, so
  embedding and indexing jobs don't flood the experiment.
- **Export:** OTLP/JSON over `fetch`, batched, a bounded queue (500 traces), 3 attempts,
  throttled warnings. It never blocks a turn and is a pass-through while disabled.
- **CLI:** `assistant mlflow status` and `assistant mlflow feedback up|down [--trace id] [--note …]`
  (latest turn by tag search; stored as a HUMAN `user_feedback` assessment).

**Tests:** 9 new tracer, exporter and feedback tests (fake `fetch`). 102 existing test files
around the changed code pass. Typecheck, ESLint and Prettier are clean.

**Live check on `vellum-rsi-m1`** (restarted on this branch, tracing enabled):

| Trace | Result |
|---|---|
| Turn 1 (memory question) | `turn` 41.9 s: `llm.memoryV3SelectL2` (claude-code, 6.4 s, adopted from before the turn), `memory.v3.retrieve` (159 candidates; needle 100, dense 45, fresh 9, hot 3, always 2; 3 chosen), `llm.mainAgent` (qwen, 35.5 s, 10,767 / 898 tokens), `llm.conversationTitle` (claude-code, 3.6 s) |
| Turn 2 ("use your remember tool") | `turn` 16.8 s: retrieval, `llm.mainAgent`, `tool.remember` with its input and output |
| Feedback | `assistant mlflow feedback down --note …` → `user_feedback` = false (HUMAN) with the note, read back from MLflow |
| Consolidation job | `memory_job.memory_v2_consolidate` 215.6 s, OK, with 7 nested spans: 3 `llm.memoryV2Consolidation`, `tool.file_read`, `tool.file_write`, plus the agent's own selector call and retrieval |

To trigger that job immediately, the test instance briefly had
`memory.substrate.consolidation_max_buffer_lines = 1`, now back at the default 100.
`memoryV2Consolidation` and `memoryRetrospective` are routed to `qwen-local` on this instance,
which also fixes the M1 finding that the retrospective failed on a missing Anthropic
connection.

**Not done / follow-ups:**

- **The UI thumbs up/down** (clients) is still to do; feedback is CLI-only for now.
- **Tool and retrieval spans have approximate timing:** the hooks carry no start time.
  Retrieval is point-in-time, and the selector's own span gives the real latency.
- **Financial-amount redaction** (the dataset's reversible placeholder scheme) is not applied
  to traces yet; only secrets are redacted. Traces stay on localhost.
- **No backfill** of older `llm_request_logs` rows.

## M4 results (2026-11-29)

The first recorded baseline: the `baseline` candidate (no tuning) on the **dev** split,
3 dev personas × 2 seeds, 48 questions. Every LLM call (chat, consolidation, retrospectives,
judges) ran on local `qwen3:30b-a3b` through Ollama on a dedicated `--disable-platform`
instance. No errors. It took 3.4 hours, with cached snapshots reused where the build spec matched.
`rsi baseline set` points `~/.vellum-rsi/baseline.json` at this record (spec hash
`638dc7e0c027bbf2`). Only aggregates are quoted here.

| Category | Accuracy | Right / n | Seed 0 | Seed 1 |
|---|---|---|---|---|
| abstention | 0.92 | 11 / 12 | 1.00 | 0.83 |
| changing_facts | 0.67 | 8 / 12 | 0.50 | 0.83 |
| preferences | 0.25 | 3 / 12 | 0.33 | 0.17 |
| user_facts | 0.58 | 7 / 12 | 0.67 | 0.50 |
| **overall** | **0.60** | **29 / 48** | | |

Failure labels for the 19 wrong answers (`rsi diagnose`):

| Category | write_miss | retrieval_miss | answer_miss | over_injection | no_memory |
|---|---|---|---|---|---|
| abstention | 0 | 0 | 0 | 1 | 0 |
| changing_facts | 4 | 0 | 0 | 0 | 0 |
| preferences | 0 | 0 | 8 | 0 | 1 |
| user_facts | 5 | 0 | 0 | 0 | 0 |

**Findings:**

- **Every fact miss is a write miss.** For all 9 wrong changing_facts and user_facts answers,
  the answer is in no concept page after the build. Consolidation squeezes 60 to 115 buffered
  facts into only 6 to 8 pages per persona. The first tuning target is the write path
  (the consolidation prompt, `rsi gepa --surface consolidation`).
- **Retrieval is not exercised yet.** With fewer than 10 concept pages, memory v3 stays in its
  lean profile and injects every page, so the selector never runs and there are no retrieval
  misses. The read-path knobs (`rsi optimize`) only matter once the write path keeps more pages.
- **Preferences is the weakest category, and the problem is answering.** In 8 of its 9
  misses, the right memory was injected and the reply still did not apply it.
- **Noise is large.** Seeds disagree by up to 0.33 within a category, with 2 questions per
  category per build. The compare gate's margin needs more seeds or more questions per persona
  before a promotion means much; issue #6 asked for 3 seeds and this run has 2.

**Caveats:** Qdrant is not reset between personas, so later personas ran with earlier
personas' vectors still in the index. Logging the score record to MLflow failed with HTTP 405
(the traces did reach MLflow; the record is kept locally). During restores the memory worker
sometimes did not come back, and a local watchdog restarted it; the build now fails loudly when
no retrospective runs (convomem-arena#57). The import path now stops the memory worker before
the swap and starts it again after, and reopens the daemon log (#40), so the watchdog is no longer
needed.

## M4 re-graded with the frozen Opus judge (2026-11-30)

`rsi judge regrade` re-judged the M4 record's saved answers (dev, 3 personas x 2 seeds,
48 questions) with the frozen judge card (`claude-opus-5-5` through `rsi judge-serve`, card hash
`0966c592702e89ad`), without rebuilding memory. The card's calibration check passed first:
0.975 agreement on its 40 frozen items (bar 0.95), 0 judge errors. Aggregates only:

| Category | qwen judge | Opus judge | Agreement (both judged) |
|---|---|---|---|
| abstention | 0.92 | 0.92 | 1.00 (12 / 12) |
| changing_facts | 0.67 | 0.67 | 1.00 (12 / 12) |
| preferences | 0.25 | 0.17 | 0.92 (11 / 12) |
| user_facts | 0.58 | 0.50 | 0.92 (11 / 12) |
| **overall** | **0.60** | **0.56** | **0.96 (46 / 48)** |

Both disagreements go the same way: the local judge called the reply right and Opus called it
wrong. The local judge was slightly lenient, and it was also the answering model, so the
judge-equals-answerer confound was small on this run. From spec v2 on, every reported number uses
the Opus card, and the M4 baseline to compare against is 0.56. (The M4 run also predates the
per-persona vector index reset of convomem-arena#59.)

## Small-model smoke test (2026-11-30, #57)

`rsi smoke --profile <p>`: one dev persona, seed 0, 17 conversations and 12 questions, every call
site (the main agent and the five memory sites) on one local Ollama model, Opus-judged. Aggregates
only.

| Profile (Ollama tag) | Retrospectives | Buffer entries | Concept pages | Ask errors | Accuracy | Capture / write | Wall time | Result |
|---|---|---|---|---|---|---|---|---|
| `qwen3-4b` (`qwen3:4b-instruct-2507-q4_K_M`) | 17 / 17 | 0 | 0 | 1 / 12 | 0.25 | 0.00 / 0.00 | 24 min | stalled: never called `remember` |
| `qwen3-1-7b` (`qwen3:1.7b`) | 17 / 17 | 46 | 0 | not reached | - | - | 66 min | stalled: consolidation wrote no page in 60 min |
| `gpt-oss-20b` (`gpt-oss:20b`) | 17 / 17 | 122, 37 left | 6 | not reached | - | - | 73 min | stalled: some `file_write` calls failed, it fell back to the shell, the buffer never drained |
| `qwen3-30b` (`qwen3:30b-a3b`) | 17 / 17 | 78 | 5 | 1 / 12 | 0.42 | 0.50 / 0.17 | 45 min | works |

No run logged a dropped tool call or a tool-JSON parse fallback (those are `claude-code`
paths). **Pick: `qwen3:30b-a3b`** (30B total, about 3B active per token), the only candidate
that finishes a build. It stays the `small` profile. gpt-oss-20b is the closest miss: it writes
pages but uses the shell when a file tool call fails. That failure is something phase 3 training
or the consolidation prompt could address, so it is a candidate to revisit, not a dead end.

## Anchors on spec v2 (2026-12-01, #58)

Phase 2b: the untrained small model (`qwen3:30b-a3b` on every call site) and the Claude upper bound
(Sonnet 5.5 for `mainAgent`, `memoryRetrospective` and `memoryV2Consolidation`, Haiku 5.5 for the
selector, recall and housekeeping, through the `claude-code` provider). Spec v2: 4 categories x 3
questions x 6 personas x 3 seeds = 216 questions per run, judged by the frozen Opus card
(`0966c592702e89ad`; its calibration check passed at the start of every run, agreement 1.0). Dev
spec `882379d075fbd3be`, test spec `d4f1e285ddaf62a9`. Aggregates only.

| Category (role) | Dev small | Dev Claude | Dev gap (band) | Test small | Test Claude | Test gap (band) |
|---|---|---|---|---|---|---|
| changing_facts (target) | 0.41 | 0.91 | +0.50 (0.17) | 0.43 | 0.81 | +0.39 (0.17) |
| user_facts (target) | 0.33 | 0.81 | +0.48 (0.22) | 0.26 | 0.85 | +0.59 (0.06) |
| preferences (target) | 0.26 | 0.70 | +0.44 (0.28) | 0.19 | 0.56 | +0.37 (0.11) |
| abstention (guardrail) | 0.80 | 0.96 | +0.17 (0.28) | 0.83 | 0.93 | +0.09 (0.11) |
| **overall** | **0.45** | **0.85** | **+0.40** | **0.43** | **0.79** | **+0.36** |

`rsi report anchors` raises no flag on either split: Claude is above the small model beyond the
noise band on every target category, and abstention doesn't drop.

**Where each side fails** (`rsi probe`, capture / write rate of the fact categories, and the
`rsi diagnose` labels of wrong answers):

| | Dev small | Dev Claude | Test small | Test Claude |
|---|---|---|---|---|
| Capture / write, changing_facts | 0.69 / 0.50 | 0.91 / 0.91 | 0.61 / 0.39 | 0.83 / 0.78 |
| Capture / write, user_facts | 0.48 / 0.28 | 0.85 / 0.85 | 0.57 / 0.22 | 0.96 / 0.81 |
| Fact misses that are write misses | 49 of 68 | 2 of 15 | 57 of 71 | 7 of 18 |
| Preference misses that are answer misses | 32 of 40 | 13 of 16 | 42 of 44 | 23 of 24 |

The small model's fact gap is mostly memory writing (never captured, or captured and lost in
consolidation). Its preference gap, and most of Claude's remaining misses, are at the answer step:
the preference is in memory and the reply doesn't use it.

**Runs.** Dev small `20261130-030808-ba5deb`, dev Claude `20261130-163324-221669`, test Claude
`20261130-232132-d634a3`, test small `20261201-032307-787af9`. Build time (median / max per build):
dev small 28 / 49 min (serial), dev Claude 16 / 55 min, test Claude 14 / 54 min, test small 63 / 89
min (3 instances sharing one Ollama model). Claude runs used 3 test instances in parallel. Claude
calls per build aren't recorded by `rsi` (only as MLflow trace spans); `wall_seconds` in a resumed
record counts only the last resume.

**Incidents, all fixed or filed.** Sonnet consolidation answered in its native tool-call markup
and wrote nothing until #83. The judge returned HTTP 502 at the Claude usage limit for 21 dev
questions; #85 re-judged them from the saved answers (before: overall 0.76 with a false
`user_facts` flag). One test build timed out when Sonnet edited pages through the shell, which the
consolidator doesn't count as a write; its resume passed. The small test run has 3 ask timeouts
(convomem-arena#112), counted as wrong. MLflow refused to re-log a resumed run's changed
`git_sha` until #90.

**Splits.** Both splits are frozen in `rsi/eval/splits/` (#87, #89), and every later run on spec
v2 is checked against them.

**Next** (maintainer, 2026-12-01): the swap-out call-site runs (#59) wait until after the
improvement work (phases 3 to 5), which waits for the maintainer's decision.

## Decisions (2026-11-15)

- **Model access: Claude Code only.** Every call site, including automated eval and
  tuning runs, runs on Claude Code (Opus 5.5) over ACP on your subscription. `mainAgent =
  acp` is the long-term state, not a dev convenience. Rate limits are handled by the
  budgeting rules in 1.1.
- **Topics:** `tech-learning`, `finances`, `home-care`, `home-buying`, `business`.
  `home-buying` and `business` are separate topics, not folded into others.
- **Financial amounts:** redacted in the dataset and traces, with the real values kept in
  a private local database that can restore them (details in the dataset plan, step 3).
  The same applies to anything exported to MLflow (1.2).
- **Raw transcripts:** only a local model (Ollama) reads unredacted text, for
  redaction and topic labeling. Opus 5.5 only sees redacted text.
- **History retention:** `cleanupPeriodDays` raised to 3650, and a raw snapshot taken
  at `~/.convomem-personal/raw/2026-11-15/` (dataset milestone P0 done).

## Decisions (2026-11-16)

- **Thumbs up/down in the app UI: deferred** until you chat with a traced instance daily.
  The plan when it's built: a button in the web client's message hover actions
  (`clients/web/.../message-hover-actions`), a daemon route that maps the assistant message
  to its turn's user message and then to the trace through the `vellum.user_message_id` tag,
  and a local copy of each rating. Until then, `assistant mlflow feedback` covers it.
- **Selector latency: left as is** (Opus, high effort, ~4–6 s before each reply). Revisit
  with M4 numbers, where the speed versus memory-quality trade-off can be measured.
- **Where an everyday instance with real data runs the selector, titles and summaries:
  decided when that instance is set up.** The test instance `vellum-rsi-m1` holds only
  fictional data and keeps using Claude Code for them.

## Open questions

- Should topic be inferred per turn, or set per conversation by the user?
- How much synthetic augmentation is acceptable while real `finances`, `home-care` and
  `home-buying` history is still thin?
- Which memory tier the eval pins: v3 only (recommended, per `memory/AGENTS.md` v1/v2 are
  being retired).
