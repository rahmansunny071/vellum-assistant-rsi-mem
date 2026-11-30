# How this fork is built: the agent factory

This fork develops through [amplifactory](https://github.com/rahmansunny071/amplifactory), an
issue-driven agent factory. Work is planned as **lanes** (parent issues labelled `lane` and `P0` to
`P3`) whose sub-issues are built in order. Each issue gets a plan, a branch `local/issue-N`, a PR with
a `## Handoff` section, and a fresh reviewer, then the maintainer merges.

## What was added (skill-only adoption, amplifactory v0.17.0, now on v0.18.0)

amplifactory is a Copier template for Python projects. This repo is a Bun + TypeScript monorepo, so the
template's Python files (`pyproject.toml`, a package, `tests/`, a Python `ci.yml`) don't fit, and only
the factory itself was copied in from the `v0.17.0` release tag:

| Path | What it is |
|---|---|
| `CLAUDE.md` | The factory's agent guide: release phase, real-data level, models, the "checks pass" list, hard rules. It imports `AGENTS.md`, which stays the monorepo guide. |
| `.claude/skills/factory/`, `factory-ci/`, `factory-lesson/`, `sync-root-factory/` | The factory skills, byte for byte from the tag (`factory/VERSION` records it). |
| `.claude/commands/design-issue.md`, `build-from-design.md`, `review-against-design.md` | The stage prompts, with this repo's design risks filled in. |
| `.factory/designs/` | One plan per issue (`issue-N.md`), written by the builder. |
| `.github/ISSUE_TEMPLATE/factory-task.yml` | The "Factory task" issue form. |
| `.gitignore` | Allow-lists the files above (upstream ignores `/CLAUDE.md`, `.claude/commands/*.md` and unknown `.claude/skills/*`), and ignores `.factory/runs/`. |
| `scripts/check-generic-examples.ts` | Skips the four factory skill folders: they are vendored byte for byte, so a line can't be edited or suppressed there (the next sync would refuse a changed folder). |

Nothing in the assistant, gateway, clients or workflows changed.

Updates come from the `sync-root-factory` skill, which syncs the skill folders from the next release
tag; `CLAUDE.md` and the issue form are ported by hand. v0.18.0 adds the rule that every issue an
agent files or refines has `### Background / problem`, `### What to fix` and `### Acceptance criteria`
sections, checked by `python3 .claude/skills/factory/scripts/lanes.py spec-check`.

## How checks gate merges

GitHub Actions does not run on this fork, so the factory runs with `FACTORY_CI=off`: before a merge,
the orchestrator runs the `CLAUDE.md` checks on the PR's head commit and records the result as a
`factory/local-checks` commit status. Set the variable once:

```bash
gh variable set FACTORY_CI --body off -R rahmansunny071/vellum-assistant-rsi-mem
```

## Day to day

In Claude Code (or GitHub Copilot) at the repo root:

- "organise the open issues into lanes", or "plan lanes for X": the factory proposes lanes and issues.
- "run the factory" or "pick up issue #N": it builds the next ready issue to a reviewed PR.
- "resume the factory": it picks up your answers to questions left on PRs.
- "sync the factory": moves the skills to the newest amplifactory release (`sync-root-factory`).

The memory-improvement roadmap the lanes follow is `docs/vellum-rsi-plan.md`.
