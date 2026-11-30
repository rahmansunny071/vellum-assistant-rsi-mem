---
name: factory
description: >-
  Run this repo's agent factory end to end from Claude Code or GitHub Copilot. Brainstorm a feature or roadmap with the
  maintainer and turn it into prioritized swim lanes of ordered, dependency-linked GitHub issues; then take each ready issue from
  plan to merged PR with one builder agent and a fresh reviewer, fixing only what blocks the main path
  and filing the rest as improvements. Questions for the maintainer go on the PR as inline comments while
  the run continues; "resume" picks up their answers. Use this whenever the user wants to plan or break
  down work into issues, "run the factory", "resume the factory", work through open issues, pick up issue
  #N, go from idea to merged PRs, or says the label-by-label factory is too slow, even if they don't name
  the skill.
---

# Factory

This repo is built by an issue-driven agent factory (see `README.md` → "Getting started" and
`CLAUDE.md`). This skill runs it from a Claude Code or GitHub Copilot session (the CLI or the app). You
are the **orchestrator**: a **builder** subagent plans and codes, a fresh **reviewer** checks the result,
and you merge when the gates pass. Each role runs on the model that `CLAUDE.md` → "Models" names for your
harness, and "Claude Code and Copilot" below maps each action onto your harness's tools. The maintainer
answers questions **asynchronously on the PR**; the run never sits waiting.

Five principles shape everything below. All of them came out of real runs:

1. **Urgency over completeness.** Before the project's first release (`Release phase: mvp` in
   `CLAUDE.md`), the goal is a main path that works end to end, then iteration. Only **blockers** are
   fixed inside a PR; everything else becomes an `improvement` issue.
2. **Don't pay for context twice.** The agent that plans is the agent that builds and fixes: you
   message the same builder again for each phase. Only reviewers are fresh, once per issue. When an
   agent has to be replaced (a new session), it starts from the PR's **Handoff**, not from scratch.
3. **Flag and continue.** When the maintainer must decide something, put the question on the PR, label
   it, and move on to other work. Never block the run waiting for an answer, unless nothing else can
   proceed.
4. **Lanes give the work its shape.** A **lane** is a feature or swim lane: a parent issue labelled
   `lane` whose native GitHub **sub-issues, in order**, are processed one at a time. Independent lanes
   can run in parallel. Priorities (`P0`–`P3`) rank lanes and issues; native **"blocked by"** links
   (and the body's "Depends on #N" line as a fallback) express dependencies between issues or whole lanes.
5. **Proposals become issues.** Work you propose becomes issues, not an ad-hoc fix in the session. This
   covers what steps 5-7 don't already route: audit results, recommended follow-ups, fixes you would
   offer at the end of a turn or in the final report. Propose the structure: a sub-issue of the lane that
   fits, a new lane (`lane` + a `P` label) if none does, a doc-debt sub-issue for doc todos, naming the
   lane, title and priority. One confirmation covers it: create them with `gh issue create` (as in Mode 1
   step 5) and wire them with `lanes.py` (`priority`, `sub-add` (it appends to the lane; `order` moves
   issues forward), `block`, `project-add`; `doc-debt add` for doc todos); then the work goes through the
   queue. Findings inside a run keep their routes (step 7, doc-debt, PR questions). Problems in the
   factory template repo are `lesson` issues. **Every issue you file or refine says why, what and when
   it's done:** a `### Background / problem`, a `### What to fix` and an `### Acceptance criteria`
   section, each with real content (`references/issue-format.md`); `lanes.py spec-check` checks it.

## Claude Code and Copilot

Both harnesses read this skill, `.claude/commands/` and `CLAUDE.md`, so the factory runs the same way in
each. The steps below say what to do ("spawn the builder", "message the same builder", "ask the
maintainer"); this table says how. Always pass the role's model from `CLAUDE.md` → "Models".

| To | Claude Code | GitHub Copilot (CLI or app) |
|---|---|---|
| Spawn a role with its model | a subagent with `model:` set to the role's Claude Code model | the `task` tool with `agent_type: "general-purpose"` and `model:` set to the role's Copilot model; the builder with `mode: "background"`, so it stays available for the next phase |
| Message the same builder again | `SendMessage` to its agent id | `write_agent` to its `agent_id` (it wakes an idle agent, or steers a running one) |
| Read a subagent's result | its final message, returned to you | `read_agent` with its `agent_id` after Copilot says it finished (`wait: true` waits only up to a timeout and may return `running`: read again later) |
| Ask the maintainer in the session | `AskUserQuestion` | `ask_user`; in autopilot and `-p` runs it answers "user not available": take the safe default (one lane, create nothing) or flag the question on the PR |
| Wait on a long command | the shell tool's timeout, or a background run | `bash` in sync mode with a long `initial_wait`, or in async mode; you're told when it finishes |

Never wait with `sleep` loops. Copilot's custom agents load `CLAUDE.md` only when their frontmatter asks
for it, so roles run as general-purpose agents and every brief tells the subagent to read `CLAUDE.md`. A
`CLAUDE.md` without a "Models" section (rendered before it existed) gets one from `copier update` or the
`sync-root-factory` skill; until then, use the defaults: `opus` / `claude-opus-5.5` for the orchestrator
and reviewers, `sonnet` / `claude-sonnet-5.5` for builders and issue writers.

## Where knowledge lives

| What | Where | Why |
|---|---|---|
| Decisions, plans, handoffs, review threads, status, lessons | **GitHub and the repo**: issues, PRs, labels, `.factory/designs/issue-N.md`, `CLAUDE.md` | Shared, durable, visible to the maintainer and every agent. **The source of truth.** |
| Progress and cost of a run | **The run log** (`.factory/runs/*.jsonl`, gitignored, local) | A cache and cost ledger. It **points** at GitHub (PR, commit, thread ids) and never copies content. Delete it and nothing breaks. |
| The maintainer's preferences, where to look | **The harness's memory**: Claude Code's (`~/.claude/projects/…/memory`, local and private) or Copilot Memory (GitHub-hosted; repository memories are shared with everyone who uses it in the repo) | A pointer, not a record. If a preference is really a project rule, it belongs in `CLAUDE.md`. |

When the run log or memory disagrees with GitHub, GitHub wins.

## Before you start

0. **Where CI runs.** Run `python3 .claude/skills/factory-ci/scripts/setup.py doctor --repo <slug>`, with
   the repo slug from step 4. Act on its exit code:
   - `0`: go on. If it printed any `warning:` line (a pool that still runs jobs on the Mac, or
     lets them reach its services), relay those lines to the maintainer in one message first.
   - `2` with the line `setup: FACTORY_RUNNER is unset`:
     CI runs on GitHub-hosted runners, the default. Go on, and don't ask. If a PR's CI run never
     starts (an account with GitHub-hosted runners off, such as an EMU account), tell the
     maintainer once: the `factory-ci` skill sets up a runner pool on this Mac ("set up CI
     runners"), or `gh variable set FACTORY_CI --body off` gates merges on the `CLAUDE.md` checks
     instead.
   - `2` otherwise: `FACTORY_RUNNER` is `local`, but this Mac's pool doesn't serve the repo yet, so CI
     runs wait in the queue. Tell the maintainer once: finish the setup with the `factory-ci` skill
     ("set up CI runners"), run the factory on the Mac that has the pool, or go back to GitHub's
     runners (`gh variable set FACTORY_RUNNER --body github`).
   - `3`: the pool isn't running, or in container mode Docker isn't. Do what the `next:` line says: ask
     the maintainer to start Docker Desktop, or ask whether to start the pool (`setup.py service install --yes`).
   - `4`: CI is off on purpose. Gate 1 then runs the `CLAUDE.md` checks on each PR's head and records
     them as a `factory/local-checks` commit status (`references/gates.md` → "Bounded CI waits").
   - `1`: say what failed, and go on.
1. **Model.** You should be on the orchestrator model (`CLAUDE.md` → "Models", in your harness's
   column; `/model` shows and changes it in both). If not, tell the user before orchestrating.
2. **Repo state.** `gh auth status` is OK, `main` is clean and up to date, and the `CLAUDE.md` checks pass
   on `main`. If `main` is red, stop.
3. **Read** `CLAUDE.md` (context, "Release phase", "Real data", "Models", "Definition of checks pass", hard
   rules, "Where knowledge lives") and the stage prompts in `.claude/commands/`.
4. **Repo slug.** `gh repo view --json nameWithOwner -q .nameWithOwner`. Paste that exact value into
   every brief; never type it from memory.
5. **What's waiting.** Run `python3 .claude/skills/factory/scripts/queue.py`. It shows issues in progress,
   **issues waiting on the maintainer and whether they've replied**, and the ready queue.
   `runlog.py status` shows the local log's view. If anything is in progress or has new replies, handle
   that first (see "Resume"). Clear stale labels: `gh issue list --state closed --label
   factory:ready-to-merge`, then `gh issue edit <N> --remove-label factory:ready-to-merge` for each.
   Merged PRs keep it too: `gh pr list --state merged --label factory:ready-to-merge`, then
   `gh pr edit <N> --remove-label factory:ready-to-merge`.
6. **Documentation tech-debt.** `python3 .claude/skills/factory/scripts/lanes.py doc-debt find` prints the
   tracking issue's number (an open issue titled exactly "Documentation tech-debt", labelled
   `documentation`), creating it if it's missing, so repos bootstrapped before v0.6.0 work too. Every
   documentation todo that isn't fixed in the PR at hand becomes a sub-issue of it (`doc-debt add`).
7. **Long runs.** Your own context grows with every step. After 2–3 issues, or when the session feels
   long, finish the current step, write the run summary and suggest a fresh session. GitHub and the run
   log let it pick up cleanly.

## Mode 1: Brainstorm → lanes → issues

A two-level conversation with the maintainer (you, the orchestrator, in the main session), then one
confirmation.

1. **Ideate the lanes.** Goals, users, constraints, out of scope, how they'll know it works. Read the code it
   touches. Group the work into **lanes**: coherent features or swim lanes that one builder could carry
   from start to finish. For each lane, agree on:
   - **priority** (`P0` must-have now … `P3` later): which lanes matter most;
   - **lane dependencies:** does a lane need another lane (or one issue in it) finished first? Keep them
     minimal, because every dependency removes parallelism;
   - which lane is the **main path** (the smallest chain that makes the thing work end to end). It's `P0`.
2. **Break each lane into ordered issues.** The order within a lane is the processing order, so dependencies
   come first, then priority. Use **rolling-wave** detail: fully write only the **next one or two issues per
   lane**; later ones are short stubs that get detailed when they come close (a stub still has the three
   required sections, a few lines each). Polish and hardening go in a
   low-priority lane (or carry the `improvement` label at the end of their lane).
3. **Show the plan as a lane table:** lane, priority, lane dependencies, then its issues in order (slug,
   title, one-line goal, size S/M, risk tier, issue-level dependencies across lanes). Point out which lanes
   could run in parallel.
4. **Get one confirmation** ("create these N lanes and M issues?"). Issues are visible to others, so ask
   the maintainer in the session here.
5. **Create, in this order:**
   - the lane issues (label `lane`, its `P` label, body in the lane format of `references/issue-format.md`:
     background, what to fix, acceptance criteria, the ordered list, lane dependencies, out of scope);
   - the issue bodies (several: spawn "Issue writers" on the builder model in parallel; one or two: write
     them yourself), each passing `lanes.py spec-check --body-file <draft>` before it's created,
     created in dependency order, replacing `{{slug}}` with real `#N`;
   - then wire it with `scripts/lanes.py`: `priority` on every issue, `sub-add <lane> <issues in order>`,
     `block <issue> --by <issue>` for every dependency (lane-level ones on the lane issue), and
     `project-add … --project <N>` if the repo has a factory Project board (see `CLAUDE.md` or `gh project
     list`).
   Check with `queue.py` that the lanes, order and dependencies come out as agreed, and that no issue is
   marked `needs spec`.
6. **Documentation todos** that come up while planning (a stale README section, a missing docstring) go
   under the tracking issue with `lanes.py doc-debt add --title … --body-file …`, not as loose issues or
   lane issues. A doc change that a planned issue makes necessary belongs in that issue's acceptance
   criteria instead (the hard rule: docs ship with their code).

## Mode 2: Run the factory

### Pick the work

`queue.py` shows every lane with its **current issue** (the first open sub-issue) and that issue's state.
Lanes are ranked by priority, and the table ends with **"Work now"** for the given number of lanes in
parallel (`--lanes`, default **1**). Issues not in any lane are listed separately.

- **One lane at a time by default.** When `queue.py` says **"More lanes ready … ask the maintainer"**, ask
  the maintainer once per run (in the session, at the start): "Lanes #A and #B are both ready. Run them
  in parallel?" Use their answer as `--lanes` for the rest of the run. Never raise it on your own.
- **Within a lane, strictly in order.** Take the current issue; when it merges, the next sub-issue
  becomes current. Don't skip ahead inside a lane, even if a later issue looks ready. If the order seems
  wrong, raise it with the maintainer (`scripts/lanes.py order` fixes it).
- **Lanes that answered first.** A lane whose current issue the maintainer has replied on (`replied`) goes
  before starting new work. A lane that's `asked` is paused and uses no slot; resume it when they reply.
- **Collision guard.** Before starting a second lane's issue, compare its plan's "Files & interfaces
  touched" with the files the other active lane is changing. If they overlap, hold it and say so.
- **Merges are always one at a time**, whatever the number of lanes.

### Risk tiers

| Tier | When | Subagents |
|---|---|---|
| **Standard** | most S/M issues | builder (plans, builds, fixes) + 1 code reviewer = **2** |
| **Critical** | privacy or security code; a new external dependency; a data contract other issues build on | + 1 **design reviewer** between plan and build = **3** |

### For each issue N

Create a worktree on a **`local/issue-N`** branch: `git worktree add ../<repo>-issue-N -b local/issue-N
origin/main`. The `local/` prefix keeps the GitHub Actions factory (which reviews `factory/issue-*`
branches) from also reviewing skill PRs. Pass subagents **absolute paths**. Set `factory:designing`. Log
each step with `runlog.py add`.

**0. Spec check.** Run `lanes.py spec-check N`. If it fails (`queue.py` showed `needs spec`: a stub that
became current, an issue opened by hand), **refine the issue first**: rewrite its body in the format of
`references/issue-format.md` from what GitHub and the repo hold (the lane, linked PRs and issues, docs,
the code), checking each claim against the code, then `gh issue edit N --body-file <file>` and check
again. Refining edits the issue's text only: it needs no confirmation, and it keeps everything the body
already said. If the problem or the acceptance criteria can't be established from what's recorded,
**flag and continue** with the question on the issue (the options and your recommendation) instead of
planning a guess. A stub that passes but is still thin gets the full quality bar the same way.

**1. Plan (builder, phase 1).** Run `lanes.py doc-debt list` and paste the open doc todos into the
brief's ride-along slot. Spawn the builder (in Copilot, in the background) with the "Builder" brief, phase
1: it writes `.factory/designs/issue-N.md`, commits on `local/issue-N`, pushes, opens a **draft PR** ("feat:
… (#N)", `Closes #N`) and **stops**, returning the plan. Keep the agent's id: the same agent builds and
fixes.

**2. Plan check.**
- **Standard tier:** you skim the plan yourself. Does it meet the acceptance criteria and fit the code?
  Does it add scope the issue didn't ask for? Does it rest on an unverifiable assumption about real data
  (see "Reality check")? Message any corrections to the same builder.
- **Critical tier:** spawn a fresh "Design reviewer". Send `REVISE` changes to the builder; you check
  they landed (no second review). Reviewer `notes` go to the builder as guidance.
- **If the plan needs a maintainer decision** (a product or priority call, or an unverifiable assumption):
  **flag and continue** (below), with the question anchored on the relevant line of the plan file in the
  draft PR. Don't build until it's answered.
- Otherwise record the approval as a PR comment. It replaces the human `design:approved` label; never add
  that label, because it starts the GitHub Actions build. Set `factory:building`.

**3. Build (same builder, phase 2).** Message the same builder: "plan approved, build it" (plus notes). It
implements, **updates the docs the change affects** (new docs for new behaviour; any README, CHANGELOG,
docstring or `.factory/designs/` text the change makes wrong or stale), runs every `CLAUDE.md` check until
green, fills in the PR body (**Handoff** with its **Docs** line, "Checks run", "Deviations"), marks the PR
ready for review and sets `factory:review`. **Ride-alongs:** if the PR already touches a file that an open
doc-debt sub-issue is about, the builder fixes that todo too and the PR body says `Closes #<todo>`; it
never opens other files just for doc-debt. Verify all of that, especially that the Handoff section and
its Docs line exist.

**4. Review ∥ CI.** Start a fresh "Code reviewer" **while CI runs**. It posts **one review with
inline, line-anchored comments**, each tagged `blocker`, `improvement`, `doc-debt` or `question`. It also
checks that **docs and code agree in the changed area**: a mismatch the PR causes (a doc it should have
updated, or a doc it changed wrongly) is a `blocker`, because it breaks a hard rule; a mismatch that was
already there before the PR is `doc-debt`. Wait on CI with a bounded run-level watch
(`references/gates.md` → gate 1).

**5. Fix blockers (same builder).** Message the blocker list, with reproductions, to the same builder. It
fixes them, adds a failing-without-the-fix test for each, re-runs the checks, pushes, **updates the
Handoff**, and replies on each blocker thread saying what changed. You verify each blocker with its
reproduction plus green CI (no re-review) and **resolve its thread**. Allow two fix rounds; if blockers
persist, flag and continue.

**6. Questions.** If the review raised `question`s, or you need the maintainer to decide anything: **flag
and continue**. Otherwise go on.

**7. Improvements.** Write **one** `improvement` issue yourself listing the non-blocking findings (with
links to their review threads), `Depends on #N`, labelled `improvement`, in the three-section format
(`references/issue-format.md` → the `improvement` paragraph). Then resolve those threads with a
reply pointing at the issue. Never make a main-path issue depend on it. **`doc-debt` findings don't go in
it:** file each as a sub-issue of the tracking issue (`lanes.py doc-debt add --title … --body-file …`,
body: which doc, what's wrong, the fix, a link to the thread), then resolve its thread with a reply
linking the sub-issue.

**8. Merge.** Check every gate in `references/gates.md` on the PR's current commit, **including "all
review threads resolved"**. Append the Handoff's gist to `.factory/designs/issue-N.md` (one commit on the
branch, so the rationale lands on `main` next to the code). Then try the merge (the stacked-PR check, the
command and when `--admin` applies are in `references/gates.md` → "Merge"). If it goes through, post the
merge note, log it, pull `main`, remove the worktree, and run `queue.py` again. **If it is refused** (the
harness denies the command, or GitHub rejects it), that is not an error: follow "Ready to merge and
continue" below. **Never work around a refusal**: no retry through `gh api .../pulls/N/merge`, other flags
or another tool.

### Flag and continue

When the maintainer has to decide something, don't wait in the session:

1. Make sure the question is **on the PR, anchored to the line it's about**: an inline review comment
   (the reviewer's `question`, or your own via the API in `references/gates.md` → "Posting questions").
   Each question states **the options and your recommendation**, so a one-word reply is enough. Questions
   that aren't about one line go in a single PR comment.
2. Add `factory:needs-maintainer` to the **issue and the PR**. Remove the in-progress label.
3. Log a `needs-maintainer` step with the thread ids in `refs`.
4. **Move on.** This pauses only **this lane**: its later issues wait. Other lanes, and anything that
   doesn't depend on this issue, carry on.

Ask the maintainer in the session (see "Claude Code and Copilot") **only** if nothing else can proceed and
the maintainer is clearly present. Even then, put the question and the answer on the PR too, so the record
is complete.

These go to the maintainer this way:
- a design reviewer's `ASK`, or a plan that needs a product or priority decision;
- a reviewer's `question`, or a reviewer below high confidence on a blocker;
- blockers that remain after two fix rounds, or checks that can't go green;
- a gate failure (workflows, dependencies the plan didn't name, version, `CLAUDE.md`);
- two consecutive rounds with blockers in the same area (the premise may be wrong);
- an unverifiable assumption about real data (see "Reality check");
- a subagent that added `factory:blocked`.

### Ready to merge and continue

When every gate passes but the merge itself is refused, the maintainer merges it, not you:

1. Re-check `gh pr view <PR> --json state` once. If the PR is still open, hand it off. **Do not try any
   other way to merge it.**
2. Add `factory:ready-to-merge` to the **issue and the PR**. Remove the in-progress label.
3. Post **one** PR comment: the line `Ready to merge: all gates pass on <sha>.`, the exact merge command in
   a code block (the one that fits `mergeStateStatus`, see `references/gates.md` → "Merge"), and the
   gate summary from the merge note.
4. Log a `ready-to-merge` step.
5. **Move on.** The issue stays open, so its lane's later issues wait; other lanes carry on.
   `queue.py` lists these under "Waiting for you to merge", and "When you're done" reports them so the
   maintainer can merge them in one batch. Once the PR is merged the issue closes and the lane advances;
   a label left on a closed issue is cleared in "Before you start" (step 5).

The maintainer can let the skill merge itself by opting in (README → "Letting the factory merge for
you"): a permission rule in Claude Code, or a personal hook that runs a copy of `scripts/merge_hook.py`
in Copilot. The template ships neither. The Claude Code rule matches only commands that end in
`--merge --admin --delete-branch`; the Copilot hook matches only
`gh pr merge <N> --merge [--admin] --delete-branch`, typed exactly so. Run the merge exactly as
`references/gates.md` → "Merge" shows; don't add `-R` or other flags. In Copilot, a "No" at the
approval prompt, or a denial in autopilot or a `-p` run, is a refusal like any other: hand the PR off.

### Resume

"Resume the factory", or the start of any run where `queue.py` shows replies. **Work from GitHub state**;
the run log only speeds this up.

1. For each PR labelled `factory:needs-maintainer` **with new maintainer replies**: read its open threads,
   the replies, the PR's **Handoff** and the diff.
2. Decide how to apply each answer:
   - **A small, clear edit** (roughly under 20 lines, no plan change): apply it yourself, run the
     `CLAUDE.md` checks, push, and reply on the thread.
   - **A real code change:** spawn a **resume builder** (`references/briefs.md`) with the Handoff, the diff,
     the threads and only the files the Handoff names. It reuses no earlier context, so the Handoff is its
     starting point.
   - **A decision that changes the plan:** update `.factory/designs/issue-N.md` first, then as above.
   - **"Do it your way"** or an approved recommendation: apply the recommendation.
3. **Check it.** CI is green, and each answered thread is addressed: you verify small edits yourself. For a
   builder's changes, run a fresh code reviewer **scoped to those threads and the diff since the
   question** (the "Code reviewer" brief with the resume scope).
4. Resolve the addressed threads, remove `factory:needs-maintainer`, set `factory:review`, log `resume`,
   and continue from step 7 (improvements, then merge).

If the repo has the Actions mode (`.github/workflows/factory-*.yml`) and the maintainer used `@claude` on the PR
(the `factory-chat` workflow), its commits are already there: treat them like a builder's changes and check them.

### Parallel lanes

With `--lanes 1` (the default) there's no overlap: one lane's current issue at a time; while it waits on the
maintainer, the next lane in the queue may start, since a paused lane uses no slot. With the maintainer's OK
for `--lanes N`, up to N lanes are **active** at once, each with **its own worktree and its own builder**,
after the collision guard. Merge one at a time; after each merge, update every other active lane's branch
with `main` (`gh api -X PUT repos/<owner/repo>/pulls/<PR>/update-branch`) before its review, so it's
reviewed against current code.

### Reality check

The level of real-data access is a per-repo choice. Read it from `CLAUDE.md` **on `main`** (the session
checkout), never from a PR branch, so a builder's edit can't loosen its own run (a PR that changes the
line also fails the `CLAUDE.md` gate). The first line under `## Real data` must match
`^Real data: (never|with-approval|allowed)\.`. **Anything else means `never`:** a missing section (repos
rendered before this release, or a repo that adopted the skill by hand), a typo, or two such lines. A
stricter hard rule in `CLAUDE.md` (for example "never read ~/.codex") overrides the level.

- **`never`:** agents can only *assume* how external formats look. When a plan or review rests on an
  assumption about real data that the code, the issue or a cited spec can't verify (a file layout, a field
  that "probably" exists), **don't build on it.** Flag it as a question: ideally the maintainer runs a
  local script that prints only the **shape** of their data (record types, field names, counts), never
  values, and replies with the output.
- **`with-approval`:** ask first, through "Flag and continue" (an inline PR question, or in the session if
  the maintainer is present). An approval counts only if it is the **maintainer's** reply, names **one data
  source** (a path or an export; "read my data" doesn't count), and is **recorded on GitHub** on the
  issue or PR thread. If it was given in the session, post it on the PR before any read. It covers that
  source for **that issue/PR only**; the next issue asks again. Standing access means choosing `allowed`.
  Subagents can't ask: put the approved source and a link to the approval in their brief. Then read locally.
- **`allowed`:** read locally as needed.

At every level: read real data where it lives. Never copy it into the repo or worktree; use a scratch
directory outside the repo. Record **only shapes** (field names, counts, types) in plans, issues, PR
bodies, Handoffs, review comments, commit messages, run-log `--note` text and subagent RESULT blocks. Put
no real data in fixtures, commits or GitHub text. Where the data was read locally, say "verified locally,
shapes only".

## Coexisting with the GitHub Actions factory

Only repos with `.github/workflows/factory-*.yml` (Copier's `actions_agent: claude` or `copilot`) have it; with
`actions_agent: none` this section doesn't apply. The two modes never trigger each other by accident:
skill branches are `local/issue-N` (the Actions review only matches `factory/issue-*`), and the skill never adds `factory:design` or `design:approved` or writes
`@claude`. In Claude mode, the maintainer **may** write `@claude` on a skill PR on purpose, to have `factory-chat` apply an
answer right away; resume handles it.

## When you're done

`python3 .claude/skills/factory/scripts/runlog.py summary` prints per-issue wall time, rounds and tokens by
model and role. Report:
- issues merged (PR links);
- **issues waiting on the maintainer**, with links to their open threads;
- **PRs ready to merge** (`factory:ready-to-merge`), with the merge command for each, so the maintainer
  can merge them in one batch;
- improvements and doc-debt sub-issues filed;
- follow-ups you recommend, each proposed as an issue, sub-issue or lane (principle 5), not as an offer
  to fix it in the session;
- decisions made on the maintainer's behalf;
- the cost summary.

If a problem was a factory problem rather than a project problem, say so: it belongs in the factory
template as a `lesson` issue. Use the `factory-lesson` skill to file it (it checks for duplicates,
keeps real data out of the body and asks the maintainer once); don't file it by hand.

## Reference files

- `references/issue-format.md`: the three required sections, the Factory-task issue body, refining an
  issue, and the quality bar.
- `references/briefs.md`: prompts for every subagent, the builder's follow-up messages, and the Handoff
  format.
- `references/gates.md`: merge gates (including all threads resolved), bounded CI waits, posting and
  resolving review threads, and the merge command and what to do when it is refused.
- `scripts/queue.py`: the lane-aware queue (each lane's current issue and state, "Work now" for
  `--lanes N`, PRs waiting for you to merge, issues outside lanes; the doc-debt tracking issue is left out).
- `scripts/lanes.py`: create and maintain lanes with native GitHub features (`sub-add`, `order`, `block`,
  `priority`, `project-add`, `show`), the documentation tech-debt issue (`doc-debt find|add|list`), and
  `spec-check` (an issue's three required sections).
- `scripts/runlog.py`: the run log (`add`, `status`, `summary`).
- `scripts/merge_hook.py`: the Copilot opt-in that lets the skill merge, a `permissionRequest` hook that
  approves only the merge command. Inert until the maintainer adds the hook (README → "Letting the factory
  merge for you").
