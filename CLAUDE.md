@AGENTS.md

# vellum-assistant-rsi-mem: factory guide

This is a fork of the Vellum assistant (`vellum-ai/vellum-assistant`), set up so the assistant's
memory improves itself: measure memory with ConvoMem-style tasks, propose a change (config, prompt,
model or code), score it, and keep it only if it beats the assistant's own previous score. The plan is
`docs/vellum-rsi-plan.md`. `AGENTS.md` (imported above) is the upstream guide for the monorepo and
still applies in full; this file adds what the agent factory needs.

Work runs through the amplifactory agent factory (skill-only adoption, see `docs/factory.md`):
`.claude/skills/factory/` plans lanes of issues and takes each one to a reviewed PR.

Sibling repos: `rahmansunny071/convomem-arena` (the evaluator: tasks, official judges,
`vellum_eval`) and `rahmansunny071/pensieve-traces` (builds ConvoMem-format datasets from sessions).

## Release phase
mvp. In mvp, only blockers are fixed inside a PR: the main path breaks on realistic
input; private data leaks on realistic input; a hard-rule violation; irreversible loss or overwrite of
the user's existing data (source files, history, remote repos) on a plausible invocation, even a
mistaken one, when a cheap guard would prevent it; or a test that falsely passes. Everything else is
filed as an `improvement` issue. Change this line to `hardening` before a first formal release.

## Real data
Real data: never. Agents do not read real user data. The maintainer runs shapes-only scripts (record
types, field names, counts, never values) and replies with the output.

At every level: never commit real data, and never quote values from it in issues, PRs or commits (field
names, counts and shapes only). Tests use synthetic fixtures only. Read real data where it lives; never
copy it into the repo or worktree (use a scratch directory outside the repo). A stricter hard rule in
this file overrides the level.

## Where knowledge lives
- **GitHub and the repo are the source of truth:** issues, PRs, review threads, labels, plans and
  implementation notes in `.factory/designs/`, `docs/vellum-rsi-plan.md`, and this file. Decisions and
  their reasons go here, where the maintainer and every agent can see them.
- **Each PR's "## Handoff" section** says what changed and why, the key decisions, how to test, and
  what's open. Keep it current after every change, so the next agent or reviewer starts from it.
- **The factory run log** (`.factory/runs/`, gitignored) is a local cache and cost ledger. It points at
  PRs, commits and threads and never holds decisions.
- **Experiment results** (scores, MLflow runs) stay local under `~/.vellum-rsi/`. Issues and PRs quote
  only aggregate scores (accuracy per category, counts), never questions, answers or memory content.
- **Questions for the maintainer** go on the PR as inline review comments, with options and a
  recommendation. Work continues elsewhere until they're answered.

## Models
The factory skill (`.claude/skills/factory/`) runs in Claude Code or GitHub Copilot (the CLI or the app)
and gives each role its own model. Pass the role's model explicitly whenever you spawn it; the names
differ by harness.

| Role | Claude Code | GitHub Copilot |
|---|---|---|
| **Orchestrator**: your session; plans lanes, checks plans, runs the gates, merges | `opus` | `claude-opus-5.5` |
| **Builder**: plans, builds and fixes one issue; also the resume builder and issue writers | `sonnet` | `claude-sonnet-5.5` |
| **Reviewer**: the design reviewer and the code reviewer, fresh for each issue | `opus` | `claude-opus-5.5` |

`/model` shows and changes the session's model in both. To use other models, the maintainer edits this
table. An organization's policy can limit the models on offer: if a role's model isn't available, use the
closest one that is and say so in the run summary.

## Setup
```bash
export PATH="$HOME/.bun/bin:$PATH"
bun install --frozen-lockfile --filter=@vellumai/assistant --filter=@vellumai/vellum-gateway
bun run meta/sync-bundled-copies.ts      # from the repo root, before lint/typecheck
```

## Definition of "checks pass" (run all that apply, in order)
GitHub Actions does not run on this fork, so these local checks are the merge gate
(`FACTORY_CI=off`: the factory records them as the `factory/local-checks` commit status). They mirror
`.github/workflows/pr-assistant.yaml`.

Always, from `assistant/`:
1. `bun run lint`
2. `bun run lint:unused`
3. `bunx tsc --noEmit` (or `bun run typecheck:fast` where memory is tight)
4. `bun run generate:openapi -- --check`
5. `bun test <file>`, one file per process, for every test file the PR adds or changes and every
   `*.test.ts` in a directory whose source it changes. Never run `bun test` unscoped or on a whole
   directory in one process (see `AGENTS.md` → Testing): `mock.module` is process-global, so files
   break each other (`scripts/test.ts` explains it).
6. When the PR changes memory or telemetry code, all of their test files, one per process:
   `find src/plugins/defaults/memory src/plugins/defaults/mlflow-tracing src/telemetry -name '*.test.ts' | xargs -P 8 -n 1 bun test`
   (about 190 files, under a minute on 8 cores). Run it as a normal user: two tests in
   `buffer-file.test.ts` and `consolidation-job.test.ts` check permission errors and fail as root.

When the PR changes another workspace package, also run that package's
`.github/workflows/pr-<package>.yaml` steps locally.

When the PR changes `rsi/` (the Python subproject), from `rsi/`:
1. `uv sync --locked`
2. `uvx ruff@0.17.4 format --check .`
3. `uvx ruff@0.17.4 check .`
4. `uv run --no-sync pytest -q` (offline: no model, no Vellum instance, no network; trainers and
   `vellum_eval` are faked)

Never "fix" a failure by changing lint rules, skipping tests or turning a test into `test.todo` to get
green (except the documented `test.todo` pattern for unfixed bugs in `AGENTS.md`).

## Hard rules
- **This is a fork.** Never open PRs, issues or comments against `vellum-ai/vellum-assistant`, and never
  push there. Always pass `--repo rahmansunny071/vellum-assistant-rsi-mem` (or `-R`) to `gh` commands
  that create PRs or issues: in a fork, `gh pr create` targets the upstream repo by default.
- **Never cut or promote a release** and never dispatch `create-release-branch.yml`, `release.yml` or
  `dev-release.yaml` (see `AGENTS.md` → Cutting Releases). Factory runs never touch release tooling.
- **The evaluator is frozen.** convomem-arena's judges, datasets, harness and metrics are pinned by
  version and never changed from this repo. A tuning candidate may not modify them, the dataset split,
  or the scoring code under `rsi/eval/`; those change only in a PR of their own that the maintainer
  approves.
- **Held-out test split.** Tune on `dev`, report on `test`. No candidate, prompt optimizer or trainer
  reads `test` items. A score claim in a PR names the split, the personas and the seed count.
- **No paid endpoints without asking.** Models run on local Ollama or MLX on the maintainer's Mac, or on
  Claude Code over ACP on the maintainer's subscription (`docs/vellum-rsi-plan.md` → Decisions).
  Anything else needs the maintainer's yes on the issue first. Code that needs an LLM takes an
  injectable client, and tests use a fake one.
- **Raw transcripts are read only by local models** (Ollama or MLX), for redaction and labeling. Cloud
  models, including the factory's own agents, see redacted data only.
- **Evals run against a dedicated, freshly hatched test instance** (`vellum hatch --disable-platform`),
  never the maintainer's everyday assistant: building memory restores snapshots over the workspace.
- **Never commit** secrets, credentials, personal data, datasets, model weights or adapters, eval
  outputs or MLflow stores. They live under `~/.vellum-rsi/`.
- Never upload anything to an external service (package indexes, dataset or model hubs, the Prime
  Environments Hub), and never ask for or use credentials beyond what the task needs.
- New dependencies only when the approved design lists them, with exact pins and licenses checked as
  `AGENTS.md` → Dependencies says. Heavy ML dependencies (MLX, training libraries) live in the `rsi/`
  Python subproject, never in the Bun workspace.
- Never touch `.github/workflows/` unless the approved design says so explicitly. Such changes go in a
  PR of their own.
- Every issue an agent files or refines (lanes, stubs, `improvement` issues, doc todos, lessons) has
  `### Background / problem`, `### What to fix` and `### Acceptance criteria` sections with real
  content: why it's needed with the evidence, what should be true when it's done, and checkable
  criteria (`.claude/skills/factory/references/issue-format.md`). Check with
  `python3 .claude/skills/factory/scripts/lanes.py spec-check`; refine an issue that fails before
  planning it.
- Every code change ships its docs in the same PR: new docs for new behaviour, and updates to any doc it
  makes wrong or stale (`docs/vellum-rsi-plan.md`, `ARCHITECTURE.md`, domain docs, `.factory/designs/`).
  Docs that disagree with the PR's code break this rule, so they're a blocker even in `mvp`. Mismatches
  outside the PR's diff aren't fixed in it: file them as sub-issues of the "Documentation tech-debt"
  issue.

## Style
- `AGENTS.md` is the style guide: no em dashes, Zod at unknown boundaries, braces on every block,
  generic examples only.
- Small, reviewable diffs. No drive-by refactors.
