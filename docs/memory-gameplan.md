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
- **Optimize a subset of categories:** three are chosen from the options in section 3.

**In short:**

- Memory in Vellum is **mostly model calls**. A model decides what to save (the retrospective
  pass and the `remember` tool), another model call files saved notes into concept pages
  (consolidation), and the chat model has to use what gets injected. So "the model behind
  Vellum" is really one model per call site, and every one of them is a memory lever.
- **Every stage is scored on one yardstick:** spec v2, with Opus as the judge. Progress is
  reported as **gap closed**: how far the score has moved from the small-model baseline (0%)
  toward the Claude upper bound (100%).
- **The upper bound needs one build first.** Vellum's `claude-code` provider (M1) serves plain
  completions and forced single-tool calls, but it refuses open tool use. The chat model,
  retrospective and consolidation are all tool-using, so they can't run on Claude until M5 (the
  Vellum tools over MCP bridge) lands. An Opus judge also needs a small local
  OpenAI-compatible shim over Claude Code. Both are phase 1 (section 5).
- **Order:** spec v2 and the Claude plumbing come first. Then the upper bound and the
  small-model baseline, then training (distilled from the Claude runs, plus RL), then prompt
  tuning on the fixed trained model.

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
| `mainAgent` | `qwen3:30b-a3b` on Ollama | `balanced`: a hosted flash-class model, thinking on | **Sonnet** |
| `memoryRetrospective` | `qwen3:30b-a3b` | `cost-optimized`: a cheaper flash-class model | **Sonnet** (capture is the bottleneck) |
| `memoryV2Consolidation` | `qwen3:30b-a3b` | `balanced` | **Sonnet** |
| `memoryV3SelectL2` | `qwen3:30b-a3b` (never runs below 10 pages) | `balanced`, low effort | **Haiku** |
| `recall`, `memoryV2Sweep`, titles, summaries | `qwen3:30b-a3b` | `balanced` / `cost-optimized` | **Haiku** |
| Judge | `qwen3:30b-a3b` (`rsi/eval/spec.toml`) | n/a | **Opus** |

The Sonnet and Haiku split above is a proposal. Sonnet goes where the evidence says quality is
lost (capture, filing, answering). Haiku goes on the per-turn and housekeeping calls, where
latency and subscription budget matter more. One extra upper-bound run with everything on Sonnet
shows whether the Haiku sites cost anything.

**What the Claude route can do today** (`assistant/src/providers/claude-code/client.ts`): the
`claude-code` provider serves plain completions and forced single-tool calls (so the selector
works), but throws `ClaudeCodeToolsUnsupportedError` on open tool use. That rules out
`mainAgent`, `memoryRetrospective` and `memoryV2Consolidation`, which are the calls that matter.
The fix is M5 in `docs/vellum-rsi-plan.md`: Claude Code owns the tool loop, and Vellum's tools
are exposed to it over MCP. The Opus judge has a separate gap. The convomem-arena judges call an
OpenAI-compatible endpoint (`JudgeEndpoint`), so an Opus judge needs a loopback shim that serves
that API over Claude Code.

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

## 3. Which categories to optimize: three options

Baseline accuracy, M4, qwen judge, dev, 2 seeds: abstention 0.92, changing_facts 0.67,
user_facts 0.58, preferences 0.25. `assistant_facts` and `implicit_connections` have not been
measured.

| Option | Target categories | Why | Trade-off |
|---|---|---|---|
| **A (recommended)** | `user_facts`, `changing_facts`, `preferences` | They hold every baseline miss with headroom, and together they cover all three failure stages: capture and consolidation for the two fact categories, answering for preferences. Two of them have a deterministic `exact_match` reward for RL, and preferences gets DPO from judged pairs. All the existing tooling (#11, #49, #14, #17) already targets them. | Doesn't push into multi-hop reasoning. |
| **B: the harder memory skills** | `changing_facts`, `preferences`, `implicit_connections` | These test what separates real memory from search: updates, applying a taste, and linking facts the user never connected. They're the most impressive gains if they come. | `implicit_connections` is unmeasured and needs a judge reward. Expect slow, noisy progress and an extra baseline run before we know the headroom. |
| **C: the RL-friendly set** | `user_facts`, `changing_facts`, `abstention` | Each has a cheap, deterministic or near-deterministic reward, which makes the fine-tuning and RL phase fastest to iterate on. Abstention guards against hallucinated memory. | Abstention is already at 0.92, so little headroom, and the weakest category (preferences) is left alone. |

Whatever is chosen, **`abstention` stays in every run as a guardrail** (no regression beyond its
noise band), even when it isn't a target. Under option A, spec v2 scores four categories: the
three targets plus abstention.

---

## 4. Measurement plan

### 4.1 Spec v2: the bigger, fixed yardstick

Today each category gets 6 questions per seed, so one question moves a score by 0.17, and seeds
disagree by up to 0.33. That is too coarse to report progress. Spec v2 lands in a PR of its own,
because the evaluator is frozen.

| Field | v1 (now) | v2 (proposed) |
|---|---|---|
| Categories | 4 | the 3 targets + abstention |
| Dev personas | 3 | **6** |
| Test personas | 3 | **6** |
| Questions per category per persona | 2 | **3** |
| Seeds | 3 (2 recorded) | 3 |
| Questions per category, per split | 18 | **54** |
| History size, max evidence | 16, 2 | 16, 2 (unchanged, so builds stay comparable) |
| Judge | `qwen3:30b-a3b` | **Opus via the Claude Code shim** |
| Qdrant | shared across personas | reset per persona (convomem-arena #59) |

At n = 54 and p = 0.6, the standard error per category is about 0.07, half of v1's. The gate's
noise band is re-measured on v2 with an A/A run: the unchanged baseline run twice.

**The judge is fixed for the whole plan.** Every reported number (upper bound, every
small-model stage) uses the Opus judge on spec v2. For GEPA's inner loop and RL rewards, where
thousands of judgements would burn the subscription, use the cheap signals in 4.2 and a local
judge. Only finalists and stage reports go through Opus.

### 4.2 Cheap signals for inner loops

| Signal | What it measures | Judge? |
|---|---|---|
| Capture probe | share of evidence facts in the buffer after the retrospectives (the PR #47 check, made a command) | no |
| Write probe | share of evidence facts in concept pages after consolidation | no |
| `exact_match` | answer contains the gold fact (`user_facts`, `changing_facts`) | no |
| Local judge (`qwen3:30b-a3b`) | RIGHT/WRONG for preferences and abstention | local |
| Opus judge | the reported score | subscription |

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

---

## 5. Phased roadmap

Each phase ends with a recorded result in `docs/vellum-rsi-plan.md` (aggregates only), even when
the result is REJECT.

### Phase 0: settle the yardstick (about 2 nights)

- Merge PR #47. Land spec v2 in its own PR: 6 + 6 personas, 3 questions per category, the chosen
  categories, Qdrant reset per persona (convomem-arena #59).
- Add the capture and write probes as `rsi` commands over existing snapshots.
- Fix Vellum #42 (MLflow 405), so records log.

**Accept when:** spec v2 is merged with its hash, the probes reproduce the PR #47 counts on the
v1 builds, and #59 and #42 are closed.

### Phase 1: Claude plumbing (about 1 to 2 weeks of build)

- **M5 for the memory call sites:** `claude-code` open tool use through Vellum's tools over MCP,
  in the order `memoryRetrospective`, then `memoryV2Consolidation`, then `mainAgent`. Claude
  Code's own tools and settings stay off, and Vellum still does the memory injection.
- **Opus judge shim:** a loopback OpenAI-compatible endpoint that answers judge prompts through
  Claude Code (`opus`). It goes in `rsi/` and adds no paid endpoint. convomem-arena stays
  unchanged and only gets a new base URL.
- **Back-off and resume** on rate limits, so a long run picks up where it stopped.

**Accept when:** on a fresh test instance with synthetic data, a retrospective on Sonnet calls
`remember`, a consolidation on Sonnet writes a page, a chat turn on Sonnet answers with a v3
injection, and the shim's judge agrees with the qwen judge's verdict format on 20 sample
answers. The calls per build and the wall time per build are recorded.

### Phase 2: the two anchors (about 3 to 4 nights)

- **The upper bound:** spec v2 dev and test with Sonnet and Haiku as Vellum's models (section 1)
  and the Opus judge. Optionally, one all-Sonnet run to price the Haiku split.
- **The small-model baseline**, untrained, on spec v2 dev and test with the Opus judge.
  Candidates, filtered first by a tool-use smoke test (retrospective plus consolidation on one
  persona):
  - `Qwen3-4B-Instruct-2507`: the project's pick, trainable on the Mac with mlx-lm.
  - `Qwen3-1.7B`: the RL pick, and the "even smaller" point.
  - `gpt-oss:20b`: a reference point. Fine-tuning it on 48 GB with MLX is **unknown**.
  - `qwen3:30b-a3b`: today's model, as a reference only.
- Pick **one** model to carry forward. The default is the smallest one that passes the tool-use
  smoke test and scores within reach of `qwen3:30b-a3b`.

**Accept when:** both anchors are recorded per category on dev and test. The upper bound is
above the small model on every target category (if not, that category has nothing to close and
is dropped). The failure labels (`rsi diagnose`: capture, consolidation, retrieval, answer) are
recorded for both, so the gap is attributed to stages.

### Phase 3: improve the model (fine-tuning and RL, about 2 to 3 weeks)

Train the chosen small model where phase 2's failure labels say the gap is. The likely order,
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

### Phase 4: tune Vellum's memory prompts on the fixed trained model (about 2 weeks)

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

### Phase 5: the loop and the transfer check (#19)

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
  - the Opus judge shim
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
| D5 | Which three categories | **Open:** options A, B and C in section 3. A is recommended |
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
- Whether the Opus judge and the qwen judge disagree enough to change past conclusions. The M4
  baseline should be re-judged with Opus once the shim exists.
- Whether distilled capture generalizes to personas outside ConvoMem's style. Only the
  report-only personal split (D4) can tell.
