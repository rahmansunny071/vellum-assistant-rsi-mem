# rsi: score and tune the assistant's memory

`rsi` is the Python side of the self-improving memory work (`docs/vellum-rsi-plan.md`). It scores a
dedicated Vellum test instance on a frozen ConvoMem slice and writes one comparable **score record**
per run. Later commands (compare, candidates, optimizers, trainers) build on those records.

It is a uv project of its own, so Python and ML dependencies never enter the Bun workspace. The core
is stdlib only (Python 3.11+).

## Setup

```bash
cd rsi
uv sync                       # dev tools; rsi itself needs no packages (extras: gepa, train)
```

The evaluator is convomem-arena's `vellum_eval`, installed separately so it can't be changed from this
repo. `rsi` calls it as a command:

```bash
# A convomem-arena checkout at the version pinned in eval/spec.toml
export RSI_VELLUM_EVAL="uv run --project ../../convomem-arena python -m convomem_arena.vellum_eval.run"
```

Set `RSI_VELLUM_EVAL`: without it, `rsi` runs `python -m convomem_arena.vellum_eval.run` in its own
interpreter, where convomem-arena isn't installed, so the eval fails.

Evals run only against a dedicated, freshly hatched instance (`vellum hatch --disable-platform`),
never an everyday assistant: building memory restores snapshots over the instance's workspace. The
judge is the frozen Opus 5.5 judge card (`eval/judge-card.toml`), served by `rsi judge-serve` over
Claude Code on the maintainer's subscription; no paid endpoints. Start it before `rsi eval`. The
instance needs
convomem-arena's `vellum_eval` setup (MLflow tracing on, a profile for every memory call site; see
convomem-arena's "evaluate a personal assistant" guide), and convomem-arena from `main` after
issue #49 (the candidate overlay).

Once the instance is set up, save it as the **clean bundle**, which `vellum_eval` restores before
every build so each run starts from the same empty memory and config:

```bash
vellum backup vellum-rsi-eval --output ~/.vellum-rsi/eval/baseline.vbundle
```

## `rsi eval`

```bash
uv run rsi eval --instance vellum-rsi-eval --source .. [--seeds 0,1] [--split test] \
  [--local-root ~/data/convomem] [--candidate <folder>] [--clean-bundle <vbundle>] \
  [--mlflow-url http://127.0.0.1:5055]
```

Without `--candidate` it scores the untuned instance (candidate `baseline`). `--clean-bundle`
defaults to `~/.vellum-rsi/eval/baseline.vbundle`; `rsi eval` stops if it is missing.

For each persona and seed in the spec it runs `vellum_eval` into
`~/.vellum-rsi/runs/<run-id>/vellum-eval/<persona>-s<seed>/`, then merges the runs into
`~/.vellum-rsi/runs/<run-id>/record.json` and prints a per-category table. `RSI_HOME` moves
`~/.vellum-rsi`.

It refuses to run when the evaluator has uncommitted or untracked changes: `rsi/eval/`, the code
that loads the spec and scores runs (`src/rsi/spec.py`, `src/rsi/record.py`) and the gate
(`src/rsi/gate.py`). A record must name the exact evaluator that produced it (its `git_sha`). Change
any of these in a PR of its own.

**Resume and parallel builds.** `--run-id <run>` resumes an eval run: every (persona, seed)
folder that already holds a finished `vellum_eval` run (`summary.json` and `scores.jsonl`) is
reused (and their snapshots cached when the candidate stores snapshots), and only the rest are
built. A build stopped part way is built again, and so is one whose
ask errors, limit notice in a reply, or build summary show a usage or rate limit: such a
build stops the run (exit 3, `UsageLimitError`) so no new build starts into the limit. Resume with
`--run-id` after the limit resets. A limit that shows only as a wrong answer is not caught.
Answered questions the judge gave no verdict (a judge error, such as `judge-serve` refusing
with a 502 at a Claude usage limit) are judged again right after the build and again on every
resume, from the saved answers and without rebuilding; the first fill keeps the original scores
as `scores.pre-fill.jsonl`. While the judge still fails for a passing reason (an HTTP error from
`judge-serve`, no connection, a timeout, a limit notice) the run stops with exit 3 and the build
is kept; a question the judge can't grade for another reason (such as an unreadable verdict) stays
without a verdict and counts as wrong.
`--pool INSTANCE=BUNDLE` (repeatable) adds another dedicated test instance with its own clean
bundle. Hatch it with `vellum hatch --disable-platform`, give it the same setup as the primary
instance (MLflow tracing on, the provider connections and profiles every call site uses; see
Setup), and only then `vellum backup <instance> --output <bundle>`: a bundle with tracing off
times out every question. The builds then run in parallel, one per instance, and each persona stays on one instance (the
cache key holds the instance's bundle, so its builds and later runs share snapshots). Later runs
hit the cache only with the same primary instance and the same `--pool` list in the same order.
A reused build's snapshot is cached only when its folder's `built-on-instance` file names the
instance it is pinned to. Each instance has its own
workspace, Qdrant and ports. The record is the same as a serial run's (items in persona, seed
order). The first failed build stops new builds from starting; builds already running finish,
and `--run-id` picks up from there. `wall_seconds` counts only the resumed part.

**Frozen splits.** `rsi splits freeze <run> [<run> ...]` stores what one spec asks on one split,
taken from finished records of that spec and split (it refuses records whose plans disagree or
are incomplete). It writes `rsi/eval/splits/<split>-<spec hash>.json`, which holds ids only: per
persona file and seed, the question ids, categories and evidence counts, the history's
conversation ids in order, and a sha256 of the plan without its timestamps. Commit it in a PR of
its own, like the rest of `rsi/eval/`: until it is committed, `rsi eval` refuses to score (the
evaluator has uncommitted changes). A test-split manifest holds test question ids only, never
their text, so it doesn't give a tuner the held-out questions. It also writes a local copy with each build's full
`plan.json` under `~/.vellum-rsi/splits/<split>-<spec hash>/`, which is never committed (it holds
ConvoMem text). Once a manifest exists, `rsi eval` on that spec and split checks each build's plan
against it and stops with exit 2 at the first one that differs, so later runs ask exactly the same
questions over the same histories. `rsi splits check <run>` checks a finished record.

**Claude Code token.** A restore wipes the test instance's vault, so call sites on the
`claude-code` provider lose their token at every persona. Keep the token in
`~/.vellum-rsi/claude-token` (`chmod 600`, never in the repo): `rsi eval`, `rsi smoke`,
`rsi gepa` and `rsi optimize` then pass it to `vellum_eval` as
`--credential acp:claude_oauth_token=<file>`, which stores it again after every restore
(convomem-arena's `--credential`). `--credential SERVICE:FIELD=FILE` (repeatable) passes others or
another token file. Credentials are not part of the snapshot cache key.

## Stage A cache

Building memory is the slow half of an eval (about an hour per history on a local 30B model). A
read-path candidate sees the same memory as the baseline, so `rsi eval` keeps the snapshots
`vellum_eval` builds under `~/.vellum-rsi/cache/snapshots/<key>/` and starts later runs from them
(`vellum_eval --reuse-snapshot`). The key covers everything that shapes the built memory:

- the persona, the seed and the slice settings (categories, `per_category`, `history_size`,
  `max_evidence`);
- the candidate's write-path signature (write-path prompt hashes and keys; empty for the baseline
  and read-path candidates, so they share snapshots);
- the vellum-assistant commit of `--source`;
- the SHA-256 of the clean bundle;
- the convomem-arena version and the dataset (the Hub or the `--local-root` path).

The judge and the split are not in the key: they don't change memory. A snapshot keeps the config and files that were active when
it was built, so only runs without read-path changes (the baseline, pure write-path candidates)
store snapshots; read-path candidates only reuse them. The exception is a candidate whose
`[models]` sets every memory call site (the `rsi callsites plan` anchors and swaps): its overlay
re-sets every read-path key after a restore, so it stores snapshots too, under a key marked
`every_site` that only such candidates share. That key also holds the models of `recall` and
`memoryV3SelectL2`, which run while memory is built (consolidation calls `recall`, and its turns
get v3 selection), so only `mainAgent` stays out: `c-answer` reuses the Claude anchor's memory, and
`c-read` builds its own. When `--source` has
uncommitted changes under `assistant/`, `cli/`, `packages/` or `gateway/` there is no trustworthy
key, so memory is built fresh. `--no-snapshot-cache` always builds fresh. Delete the cache folder
to drop every snapshot.

## Candidates

A candidate is a folder with `candidate.toml` and the prompt files it names. Optimizers only write
these folders; they never touch Vellum code.

```toml
id = "selector-v2"                # lowercase, not "baseline"
parent = "baseline"               # what it was derived from
description = "Shorter selector prompt"

[prompts]                         # surface = file in this folder
selector = "selector.md"

[config]                          # memory.* keys, set with `assistant config set`
"memory.v3.someLaneSize" = 12
```

| Prompt surface | Config key it sets | Path |
|---|---|---|
| `selector` | `memory.v3.selectorPromptPath` | read |
| `router` | `memory.v2.router.router_prompt_path` | read |
| `consolidation` | `memory.substrate.consolidation_prompt_path` | write |
| `retrospective` | `memory.retrospective.promptPath` | write |

`rsi eval --candidate <folder>` passes the candidate to `vellum_eval` as an overlay: the prompt files
are copied to `rsi-candidate/<id>/` in the workspace and the keys are set, after every restore of the
clean bundle. Each run starts from the clean instance, so nothing has to be undone afterwards.

Rules: config keys must be under `memory.`, can't be the keys the harness sets to build and freeze
memory (`memory.retrospective.enabled`, the sweep keys, `consolidation_max_buffer_lines`), and can't
be the prompt-path keys (use `[prompts]`). Prompt files must be regular files in the folder, not
empty, at most 1 MiB. A candidate that changes a write-path surface or any key outside `memory.v3.`
and `memory.v2.router.` is a write-path candidate: its snapshots are keyed by those changes, so it
never starts from the baseline's memory.

The record keeps the candidate's id and parent, and in `candidate_meta` its surfaces, config, the
write-path flag and a SHA-256 of each prompt file, never the prompt text. `rsi compare` works on it
unchanged.

### Call-site models: `[models]` and `rsi callsites plan`

A candidate can also route LLM call sites to profiles defined in `eval/profiles.toml`
(`claude-sonnet` is Sonnet 5.5 and `claude-haiku` is Haiku 5.5, both through Claude Code on the
subscription; `small` is the local small model):

```toml
id = "s-retro"
[models]                          # call site = profile in eval/profiles.toml
memoryRetrospective = "claude-sonnet"
mainAgent = "small"
```

The sites are `mainAgent`, `memoryRetrospective`, `memoryV2Consolidation`, `memoryV2Sweep`,
`memoryV3SelectL2` and `recall`. After every restore the overlay sets `llm.profiles.rsi-<name>` to
each profile's table (the prefix keeps them apart from the instance's managed profiles), then the
whole `llm.callSites.<site>` entry to `{"profile": "rsi-<name>"}`, so a model pinned on the
instance can't override it. For `mainAgent` it also sets `llm.activeProfile`, which the resolver
checks before the call-site profile. Routing a memory-writing site
(`memoryRetrospective`, `memoryV2Consolidation`, `memoryV2Sweep`) makes a write-path candidate:
its snapshots are keyed by the site and the full profile. The record's `candidate_meta.models` keeps
the site, profile, provider and model. `profiles.toml` is part of the eval setup; change it in a PR
of its own.

`rsi callsites plan [--out DIR] [--force]` writes the phase 2c swap candidates (default
`~/.vellum-rsi/candidates/callsites/`): `anchor-small` (every site small), `anchor-claude` (the
upper bound), and for each group (`retro`, `cons`, `answer`, `read` = `memoryV3SelectL2` and
`recall`) `s-<group>` (small, with that group on Claude) and `c-<group>` (Claude, with that group
small). Run each with `rsi eval --candidate <folder>`. A hand-edited candidate file is kept unless
`--force`. Changing a profile in `profiles.toml` (for example `small`, a placeholder until #57)
changes the write signature of every candidate that routes a write site to it, so their snapshots
are rebuilt.

The Claude side needs the `claude-code` provider's open tool use (#56): `mainAgent`,
`memoryRetrospective` and `memoryV2Consolidation` all offer tools.

### `rsi smoke --profile <p>`: can one model drive the memory agents?

`rsi smoke --profile small --instance <test instance> --source <checkout> [--seed N]` runs one dev
persona at one seed (the spec's first unless `--seed`) with every call site above, and the main
agent, on that profile. It goes through the normal `rsi eval` path (judge check, Opus-judged
record, ledger) and then the probe, and writes `smoke.json` next to `record.json` with counts,
rates and times only: retrospectives done of wanted, buffer entries before consolidation (what the
retrospectives captured with `remember`), concept pages, unanswered questions, judged accuracy,
capture and write rates, and the build, retrospective, consolidation and ask seconds. The ledger
gets a `<run>-smoke` entry with the profile's provider and model. A build with no retrospective or
no concept page is `stalled` and exits 1; snapshots are never cached for a smoke run. Phase 2 uses
it to pick the `small` profile (#57).

### `rsi report anchors` and `rsi report callsites`: the phase 2 tables

`rsi report anchors --small <run> --claude <run>` reads two finished records (run ids or folders)
and writes `report.json` and `report.md` to `~/.vellum-rsi/reports/report-anchors-<id>/` (or
`--out`). Per category: each anchor's accuracy, the gap (Claude minus small), and the noise band
(the larger of the two runs' per-seed spreads, at least the spec's `gate_noise_floor`). It also
lists each run's per-seed accuracy, the probe's capture and write rates (when `rsi probe` ran) and
the `rsi diagnose` labels (when it ran). A target category (`user_facts`, `changing_facts`,
`preferences`) where Claude is not above small beyond noise is flagged, and so is the
`abstention` guardrail when Claude is below small beyond noise.

`rsi report callsites --small <run> --claude <run> --run s-retro=<run> --run c-retro=<run> ...`
adds the swap runs from `rsi callsites plan`. An `s-` run gets the share of each gap it closes,
(acc - acc_small) / (acc_claude - acc_small); a `c-` run gets the share it loses,
(acc_claude - acc) / (acc_claude - acc_small). The share is left out (`-`) where the anchor gap is
within noise. Swaps don't add up, so the table is a ranking aid, not a decomposition.

Both refuse runs whose spec hash, split, personas or seeds differ, hold aggregates only (no
questions, answers or memory content), and add a `report` entry to the ledger and MLflow with the
run ids as params and the accuracies, gaps and shares as metrics.

## `rsi gepa`: evolve a memory prompt

```bash
uv sync --extra gepa
uv run rsi gepa --surface selector --instance vellum-rsi-eval --source .. \
  --budget 60 --hours 8 [--minibatch 2] [--seed-prompt FILE] [--run-id <id>] \
  [--reflection-model qwen3:30b-a3b] [--mlflow-url http://127.0.0.1:5055]
```

[GEPA](https://github.com/gepa-ai/gepa) (MIT, `gepa==0.1.4`, no dependencies of its own) evolves a
memory prompt on the spec's **dev** slice; it refuses the test split. Read-path surfaces are
`selector` and `router`; write-path surfaces are `consolidation` and `retrospective`.

- A task is one (persona, seed); its score is judged accuracy, errors counted as wrong.
- It starts from Vellum's bundled prompt (read from `--source` with `bun`), or `--seed-prompt`.
- Every proposed text becomes a candidate folder under `~/.vellum-rsi/gepa/<run-id>/candidates/`,
  scored with the same overlay as `rsi eval --candidate`. Read-path candidates reuse the baseline's
  memory snapshots, so each task costs only Stage B.
- GEPA's feedback is the wrong answers with their failure labels, questions, gold answers and
  replies. It goes only to the reflection model, which must be local (a loopback URL; Ollama by
  default).
- `--budget` caps task evaluations and `--hours` wall time. Scores are cached per (prompt, task) in
  `evals.jsonl` and GEPA keeps its state in the run folder, so `--run-id <id>` resumes a stopped run.
- `summary.json` lists candidate ids with their dev scores, the seed's and the best; no prompt text.

Run `rsi eval` for the baseline on the same spec first: it stores the memory snapshots GEPA's
read-path candidates start from. Without them every evaluation rebuilds memory. `--hours` caps each
invocation; a resumed run gets a fresh clock.

**Write-path surfaces** shape the memory itself, so each new prompt rebuilds memory (Stage A) for
every task it is scored on: hours per proposal. Keep the run small and overnight:

```bash
uv run rsi gepa --surface consolidation --article-shape v3 --max-tasks 2 --budget 12 --hours 10 \
  --instance vellum-rsi-eval --source ..
```

- `--article-shape v3|v2` picks Vellum's bundled consolidation template: `v3` when the test
  instance runs `memory.v3.live`, `v2` otherwise. `retrospective` has no bundled reader yet; pass
  `--seed-prompt`.
- `--max-tasks N` keeps the first N (persona, seed) tasks.
- A proposal that drops a placeholder of the seed (`{{CUTOFF}}`, `{{BUFFER_ENTRIES}}`, ...) scores
  0 without running: Vellum fills them in at run time.
- Memory built for a write-path candidate is cached under its own signature, so a resumed run or a
  later `rsi eval --candidate` of the same prompt reuses it.

The best candidate is only a proposal: score it with `rsi eval --candidate`, gate it with
`rsi compare`, and confirm a PROMOTE once on `--split test` before keeping it.

## `rsi optimize`: search the retrieval config

```bash
uv sync --extra gepa
uv run rsi optimize --surface retrieval-config --method gepa --instance vellum-rsi-eval \
  --source .. --budget 60 --hours 8 [--max-tasks N] [--run-id <id>] [--seed 0]
uv run rsi optimize --method random ...      # the comparison baseline, same budget
```

- **The artifact** is a JSON object of memory-v3 read-path keys: `hotSet.k`, `freshSet.k`,
  `needleK`, `denseK`, `replyQueryK`, `spanQueryK`, `selectorEnabled`, `edge.seedCount`,
  `edge.perSeed`, `edge.cap` and `learnedEdges.cap`. Their bounds are in `SPACE`
  (`rsi/src/rsi/retrieval_opt.py`): inside the config schema and around its defaults. The search
  starts from Vellum's defaults.
- A proposal with an unknown key, a wrong type or an out-of-bounds value scores 0 and never runs.
- Each config becomes a candidate folder with a `[config]` table under
  `~/.vellum-rsi/optimize/<run-id>/candidates/`, scored like `rsi eval --candidate`. All keys are
  read path, so candidates reuse the baseline's memory snapshots (Stage B only).
- `--method gepa` uses GEPA's `optimize_anything` with the local reflection model and the same
  failure feedback as `rsi gepa`, one evaluation at a time (one test instance). `--method random`
  samples uniformly inside the bounds after scoring the defaults. Both cache scores in
  `evals.jsonl` and resume with `--run-id`.
- Vellum applies the configured v3 values only on an instance with `memory.v3.live` on and once
  its memory holds 10 concept pages; below that it uses a fixed new-user profile, and every
  candidate scores the same.
- `summary.json` lists candidate ids with dev scores, the seed's and the best. As with `rsi gepa`,
  the best is a proposal for `rsi eval`, `rsi compare` and a test-split confirmation.

## Local models: `rsi train sft` and `rsi eval-model`

QLoRA adapters on a small model, one per memory category, trained and scored on the Mac before
anything touches Vellum. mlx-lm (MIT) runs on Apple Silicon only.

```bash
uv sync --extra train                                   # mlx-lm==0.32.2 on Apple Silicon
export RSI_ARENA_PYTHON="uv run --project ../../convomem-arena python"
A="$RSI_ARENA_PYTHON -m convomem_arena.train_export --history-size 12"
$A --split dev  --categories changing_facts,abstention,preferences --out ~/.vellum-rsi/models/export-dev
$A --split test --allow-test --categories changing_facts,abstention,preferences \
   --out ~/.vellum-rsi/models/export-test

uv run rsi train sft --category changing_facts --export ~/.vellum-rsi/models/export-dev
uv run rsi eval-model --base mlx-community/Qwen3-4B-Instruct-2507-4bit \
  --adapter ~/.vellum-rsi/models/adapters/<name> \
  --rows ~/.vellum-rsi/models/export-test/changing_facts.jsonl [--limit 50]
```

- **Config:** `rsi/train/sft.toml` (base model, LoRA rank/scale/dropout/layers, iterations,
  learning rate, sequence length, seed). It is written as mlx-lm's YAML config into the adapter
  folder with a `manifest.json` (config, row counts, train time). `--base` and `--config` override.
- **Data:** `train_export` rows of one category, split into `train.jsonl` / `valid.jsonl` by
  persona (prompt, completion; loss on the answer only). Any row of a test persona stops training:
  trainers read dev only, checked here with the same hash as convomem-arena's `persona_split`.
- **Scoring:** `eval-model` serves the base model (then base plus adapter) on `mlx_lm.server`
  (loopback) and runs convomem-arena's `score_export`: the context-mode prompt, graded by the
  official judges on local Ollama. It refuses rows of dev personas. Results go to
  `~/.vellum-rsi/models/evals/<name>/` (`base/`, `adapter/`, `comparison.json` with per-category
  base, adapter, delta and n).
- `RSI_MLX_PYTHON` sets the Python that has mlx-lm (default: this one).
- Training loss and exact-match rewards are not results; only judged accuracy on test personas is.
  Data, adapters and scores stay under `~/.vellum-rsi/models/`.

### GRPO: `rsi train grpo`

```bash
export RSI_MLX_PYTHON="uv run --extra train --with ../../convomem-arena python"   # both packages
$A --split dev --categories changing_facts,user_facts --out ~/.vellum-rsi/models/export-dev
uv run rsi train grpo --categories changing_facts,user_facts --export ~/.vellum-rsi/models/export-dev
uv run rsi eval-model --base mlx-community/Qwen3-1.7B-4bit \
  --adapter ~/.vellum-rsi/models/adapters/<name> --rows <test export>/changing_facts.jsonl
```

- **Config:** `rsi/train/grpo.toml` (base `mlx-community/Qwen3-1.7B-4bit`, group size, completion
  length, temperature, KL beta, iterations, learning rate, the system prompt). Written as
  mlx-lm-lora's YAML (`train_mode: grpo`, `fuse: false`) into the adapter folder with a
  `manifest.json`. Keys mlx-lm-lora can't take from a config file (group size, completion length,
  temperature) are also passed as flags. A run that ends without `adapters.safetensors` fails.
- **Reward:** `rsi/train/grpo_rewards.py` registers `convomem_exact`, convomem-arena's
  `exact_match` on the reply with any `<think>` block dropped. The training Python loads it, so
  `RSI_MLX_PYTHON` needs mlx-lm-lora and convomem-arena. Only fact categories are accepted
  (`user_facts`, `assistant_facts`, `changing_facts`), since exact_match scores nothing else.
- **Data:** the same persona split and test-persona refusal as SFT; each row is
  `{prompt, answer, system, type}`, with `type` holding the category, question and evidence as
  JSON for the reward.
- exact_match can be gamed (hedged lists, echoed questions). Report judged accuracy from
  `eval-model` only, never the training reward.

### DPO from judged pairs: `rsi train dpo`

```bash
uv run rsi train dpo --categories changing_facts,abstention,preferences \
  --export ~/.vellum-rsi/models/export-dev [--limit 100]
uv run rsi eval-model --base mlx-community/Qwen3-1.7B-4bit \
  --adapter ~/.vellum-rsi/models/adapters/<name> --rows <test export>/changing_facts.jsonl
```

- **Pairs:** the base model (`mlx_lm.server`, no adapter) answers each dev row `sample.samples`
  times at `sample.temperature` through convomem-arena's `score_export --samples` (it needs
  convomem-arena with #53), and the official judges label every reply. A row with a judged-right
  and a judged-wrong reply gives one pair, `{prompt, chosen, rejected}`; replies without a verdict
  are never used. Any category works, since the judges score them all.
- **Config:** `rsi/train/dpo.toml` (base `mlx-community/Qwen3-1.7B-4bit`, the GRPO base, so the two
  compare on one model; sampling; DPO beta and loss; LoRA; iterations). Written as mlx-lm-lora's
  YAML (`train_mode: dpo`, `fuse: false`); the reference model is the base.
- **Data:** test personas are refused before any sampling; pairs are split into train and valid by
  persona like SFT. Sampled replies stay in `~/.vellum-rsi/models/data/<name>/samples/`.
- Sampling costs `samples` model replies plus judge calls per row: use `--limit` for a first run.

## `rsi compare` and the baseline

```bash
uv run rsi baseline set ~/.vellum-rsi/runs/<run-id>/record.json   # the untuned instance's record
uv run rsi compare --candidate <record> --target changing_facts [--baseline <record>] [--json]
uv run rsi baseline show
uv run rsi baseline rollback                                      # back to the previous baseline
```

`rsi compare` prints PROMOTE or REJECT with per-category deltas and the reasons; it exits 0 for
PROMOTE, 1 for REJECT and 2 when the records can't be compared. The rules (spec `[gate]`):

- Both records have the same `spec_hash`, or the comparison is refused.
- Questions are paired by (persona, seed, question id); only pairs in both records count, and the
  number left out is reported.
- At least `min_seeds` paired seeds, or the comparison is refused.
- Each category's noise band is max(`noise_floor`, the spread of the baseline's per-seed accuracy
  for that category).
- The target category gains at least max(`margin`, its own noise band); `margin` defaults to +0.05.
- No other category drops by more than its noise band, and none may be missing from the candidate.
- A record whose `spec` doesn't hash to its `spec_hash` (hand-edited) is refused.
- A PROMOTE on `dev` is kept only after one `rsi eval --split test` run confirms it.

`~/.vellum-rsi/baseline.json` points at the current baseline record and keeps every previous one.
`rsi baseline set` takes dev records only, from the same spec as the current baseline; a spec change
starts a new history (move `baseline.json` aside).

## `rsi diagnose`

```bash
uv run rsi diagnose <run-id>      # or a run folder
```

Labels every wrong answer in a run with where memory failed, from what `vellum_eval` measured per
question by string matching (no LLM):

| Label | Meaning |
|---|---|
| `write_miss` | Fact categories: the answer is in no concept page after memory was built |
| `retrieval_miss` | It is in a page but not in the injected memory |
| `answer_miss` | It was injected (or, for other categories, memory was injected) and the reply is still wrong |
| `over_injection` | An abstention question was answered wrongly while memory was injected |
| `no_memory` | A non-fact question was answered wrongly with nothing injected |
| `error` | No verdict (ask or judge error) |

It writes `failures.jsonl` (persona, seed, question id, category, label) into the run folder and adds
per-category label counts to `record.json` under `failures`. Text stays in the run folders.

## `rsi judge-serve`

```bash
uv run rsi judge-serve [--port 8765] [--concurrency 2] [--claude claude] [--card-hash H]
```

Serves the frozen judge, Opus 5.5 (`claude-opus-5-5`), as a loopback OpenAI-compatible endpoint, so
convomem-arena's judges can call it: point them at `http://127.0.0.1:8765/v1` (the spec's
`judge.base_url`). Claude runs only through Claude Code on the maintainer's subscription, never a
paid API. Each `POST /v1/chat/completions` becomes one call, with the prompt on stdin, run in an
empty temporary directory with `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` and
`CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`, so no settings, hooks, memory or CLAUDE.md file (the user's
included) reaches the judge:

```bash
claude -p --model claude-opus-5-5 --output-format json --tools "" --setting-sources "" \
  --settings '{"disableAllHooks": true}' --strict-mcp-config \
  --disable-slash-commands --no-session-persistence \
  --system-prompt "You are a grader. Follow the grading instructions in the user's message exactly."
```

- A request naming another model gets HTTP 400. A reply whose `modelUsage` lacks
  `claude-opus-5-5`, or shows another model writing more output tokens, gets 502, so a mistyped or
  swapped judge never yields a verdict. Small helper calls Claude Code makes are recorded in
  `served_models`, not refused; a `[1m]` suffix is ignored.
- Replies are cached under `~/.vellum-rsi/judge/cache/<card hash>/<request hash>.json`. The card
  hash defaults to the sha256 of `rsi/eval/judge-card.toml` ("none" until it exists). Claude Code
  has no temperature flag, so the cache is what makes a re-grade repeat its verdicts. Errors are
  never cached.
- At most `--concurrency` calls run at once. A rate-limit reply is retried after 5 s, doubling up
  to 120 s, five times, then the request fails with 503.
- It binds loopback only (`--host` must be `127.0.0.1`, `::1` or `localhost`). `GET /v1/models`
  lists the one model.

## `rsi probe`

```bash
uv run rsi probe <run-id> [--mlflow-url URL]      # or a run folder
```

Splits a `write_miss` into its two causes, without a judge: the fact was never **captured** (not in
the buffer `memory/buffer.md` nor the archive `memory/archive/*.md`), or it was captured and
**consolidation** dropped it (not in any concept page). It runs convomem-arena's probe
(`python -m convomem_arena.vellum_eval.probe`, or the command in `RSI_VELLUM_PROBE`) on each
(persona, seed) run of the record. That probe reads the build's `.vbundle` snapshot in place, checks
every `user_facts` and `changing_facts` question with the same `contains_answer` matcher the run
uses, and writes `probe.json` into that run directory. It needs a convomem-arena that has
`vellum_eval.probe` (added after 0.1.4).

`rsi probe` pools those files into `probe.json` next to `record.json`, with counts and rates only:

| Field | Meaning |
|---|---|
| `capture_rate`, `write_rate` | Share of fact questions whose answer is in the buffer or archive, and in a page |
| `never_captured`, `lost_in_consolidation` | Fact questions in neither, and in the buffer but in no page |
| `wrong_never_captured`, `wrong_lost_in_consolidation` | The same, for wrongly answered questions only; their sum is `rsi diagnose`'s `write_miss` when the pages didn't change while questions were asked (the probe reads the build snapshot, `answer_in_memory` the live pages) |
| `categories`, `per_seed`, `overall` | The fields above per category, per seed and category, and pooled |
| `counts` | Runs, runs probed, runs without a snapshot (`--no-snapshot`), runs the probe failed on |
| `sizes` | Buffer entries, archive entries and pages, summed over the probed runs |

The result goes into the run ledger as `<run-id>-probe` (kind `probe`, MLflow experiment
`vellum-rsi-eval`), so a second probe of the same run updates that entry.

## The frozen spec: `eval/spec.toml`

| Section | Keys |
|---|---|
| `[slice]` | `split` (`dev` or `test`), `categories`, `personas` (first N of the split, sorted) or an explicit `persona_list`, `per_category`, `history_size`, `max_evidence`, `seeds` |
| `[judge]` | `card = "judge-card.toml"` (spec v2); a v1 spec has `model` and `base_url` here instead |
| `[evaluator]` | `convomem_arena_version`: every run's `summary.json` must match it |
| `[gate]` | `margin`, `noise_floor`, `min_seeds` for `rsi compare` |

The spec hash (first 16 hex digits of SHA-256 over the parsed spec) changes when any setting changes
and ignores comments and formatting. Two records are comparable only when their hashes match.

Spec v2 (`docs/memory-gameplan.md` 4.1) scores `user_facts`, `changing_facts` and `preferences`
(the targets) and `abstention` (the guardrail) on 6 personas, 3 questions per category and 3
seeds, history 16, max evidence 2. Its `[judge]` table names the judge card, and the whole parsed
card is part of the spec hash (`spec.judge_card`, `spec.judge_card_hash`), so records judged by a
different card never compare or gate. A v1 spec keeps its old hash, so v1 records stay readable.

### The judge card: `eval/judge-card.toml`

| Key | Meaning |
|---|---|
| `model`, `route`, `base_url` | `claude-opus-5-5` through `rsi judge-serve` at `http://127.0.0.1:8765/v1` |
| `claude_code_version` | `claude --version` of the grading machine; `rsi judge-serve` refuses another once set |
| `convomem_arena_version`, `[prompts]` | The pinned scorer and the sha256 of each official judge prompt (`python -m convomem_arena.vellum_eval.grade --prompt-hashes`) |
| `effort`, `thinking`, `max_output_tokens`, `temperature`, `verdict_parser` | Settings; Claude Code exposes no output cap or temperature, so those say `cli-default` |
| `[calibration]` | `items` (40), `agreement_min` (0.95) and the `sha256` of the calibration set |

### `rsi judge`

```bash
uv run rsi judge calibrate <dev-run-id> [...] [--seed 0] [--force]   # once, on the Mac
uv run rsi judge check                                              # what rsi eval runs first
uv run rsi judge regrade <run-id> [--mlflow-url URL]                 # re-judge saved answers
```

All three grade through convomem-arena's `python -m convomem_arena.vellum_eval.grade` (or the
command in `RSI_VELLUM_GRADE`), with the card's model and URL, so the official prompts and the
verdict parser have one copy. Start `rsi judge-serve` first.

- **calibrate** takes the saved answers of dev records, picks `items` of them spread over the
  spec's categories (round-robin, shuffled by `--seed`), grades them and freezes the verdicts in
  `~/.vellum-rsi/judge/calibration.jsonl` (synthetic ConvoMem text, never committed). Items the
  judge can't grade are replaced. It prints the file's sha256 and the Claude Code version: commit
  both in the card, in a PR of its own. A test record is refused, and an existing set is kept
  unless `--force`.
- **check** re-grades the set through `/nocache/v1`, so the verdict cache can't hide a drifted
  judge, and fails below `agreement_min`. `rsi eval` (and every evaluation inside `rsi gepa` and
  `rsi optimize`) runs it once per process and records the agreement as `judge_calibration`. An
  uncalibrated card, or a set whose sha256 doesn't match, stops the run.
- **regrade** re-judges every saved answer of a record without rebuilding memory or asking again.
  It writes `scores.<card hash>.jsonl` next to each run's `scores.jsonl` (left untouched), with
  `judge_card_hash` on every row, and `regrade-<card hash>.json` next to `record.json`: per category
  the old and new accuracy over answered questions, the judge errors of each, and the agreement
  where both judges gave a verdict (counts and rates only; unanswered questions are `ask_errors`). The ledger gets `<run-id>-regrade-<card hash>` (kind `regrade`).

## Record schema (`record.json`, schema 1)

| Field | Meaning |
|---|---|
| `schema`, `run_id` | Format version and run folder name |
| `candidate`, `parent`, `candidate_meta` | What was scored (`baseline` for the untuned instance) |
| `spec_hash`, `spec`, `split` | The evaluator settings |
| `git_sha` | This repo's commit |
| `personas`, `seeds` | What ran |
| `categories` | Per category: `n`, `right`, `errors`, `accuracy` |
| `overall` | `n`, `right`, `accuracy` |
| `per_seed` | Accuracy per category for each seed (the noise band for `rsi compare`) |
| `items` | One row per question: `persona`, `seed`, `question_id`, `category`, `right`, and the booleans `answer_in_memory`, `answer_in_injection`, `error` when present |
| `wall_seconds` | Wall time of the whole eval |
| `failures` | Added by `rsi diagnose`: per category, the count of each failure label |
| `judge_calibration` | Spec v2: the calibration agreement the judge reached before this eval |

Questions with no verdict (an ask or judge error) count as wrong, so a candidate can't gain by timing
out. A record holds ids and booleans only, never question text, answers or memory content; those stay
in the run folders. Records stay local; PRs and issues quote aggregates only.

## Run tracking: the ledger, MLflow, export and backup

Every run is kept on disk first and in MLflow second, so the data stays readable when the MLflow
server is down and nothing is lost if logging fails.

1. A command that produces a run (`eval`, `gepa`, `optimize`, `train`, `eval-model`, `compare`)
   writes its run folder, then appends one line to the **run ledger**, `~/.vellum-rsi/runs.jsonl`.
   The line holds the run id, kind, folder, params (candidate, spec hash, judge card hash, split,
   git SHA, models per call site) and metrics (accuracy per category and per seed), plus
   `mlflow: pending`. The ledger is append-only: a later line for the same run id updates it, and
   readers fold the lines.
2. It then logs to MLflow when a URL is set (`--mlflow-url` or `RSI_MLFLOW_URL`, loopback only), as
   one run per rsi run in `vellum-rsi-eval`, `vellum-rsi-gepa`, `vellum-rsi-optimize` or
   `vellum-rsi-train`, tagged `rsi.run_id`, `rsi.kind` and `rsi.run_dir`. On success the ledger
   gets `mlflow: logged`. A failure only prints a warning. A resumed or re-judged run logs to the
   same MLflow run; MLflow refuses to change a param, so a param whose value changed (such as
   `git_sha`) keeps its first value and the new one goes to the tag `rsi.param.<name>`.

```bash
uv run rsi mlflow sync [--mlflow-url http://127.0.0.1:5055] [--backfill]
uv run rsi export [--out DIR]          # default ~/.vellum-rsi/exports/<date>/
uv run rsi backup [--out DIR] [--mlflow-db FILE] [--with-artifacts]
```

- **`rsi mlflow sync`** logs every pending run. It is idempotent: a run already in MLflow (found by
  its `rsi.run_id` tag) is linked, not logged again. `--backfill` first adds every
  `runs/*/record.json` the ledger doesn't know, such as runs made before the ledger existed.
- **`rsi export`** writes `runs.csv` (one row per run, `param.*` and `metric.*` columns) and a
  copy of the ledger. Load it with any tool, for example `pandas.read_csv`, or convert it to
  Parquet in MLflow's own venv.
- **`rsi backup`** copies the MLflow SQLite database with SQLite's online backup (safe while the
  server runs), the ledger and `runs/`, and with `--with-artifacts` the MLflow artifact folder.
  Run it nightly, for example from `cron` or `launchd`.
- **Without a server**, the MLflow store is still readable: `mlflow ui --backend-store-uri
  sqlite:///$HOME/.vellum-rsi/mlflow/mlflow.db`, or `mlflow.search_runs()` with that tracking URI.

The ledger and MLflow hold ids, hashes and numbers only. Answer and memory text stays in the run
folders, which stay local and are never committed.

## Checks

```bash
uvx ruff@0.17.4 format --check .
uvx ruff@0.17.4 check .
uv run --no-sync pytest -q        # offline: a fake runner stands in for vellum_eval
```
