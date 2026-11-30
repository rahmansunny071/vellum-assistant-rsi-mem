# Factory-task issue format

Work is organised in **lanes** (parent issues) holding **ordered issues** (native sub-issues). Both use
the formats below. Priority is exactly one label: `P0` (must have now), `P1` (next), `P2` (later),
`P3` (someday or hardening). A missing label counts as `P2`.

## Every issue has three sections

Every issue an agent files or refines (a lane, a lane issue, a stub, an `improvement` issue, a doc todo,
a `lesson`) has these three headings, each with real content:

- **`### Background / problem`**: what is wrong or missing today and why it matters, with the evidence
  (a PR, a doc section, a measured number, a review thread). A reader who has never seen the
  brainstorm understands why this issue exists.
- **`### What to fix`**: what should be true when this is done (behavior, not implementation), and the
  approach where one has been agreed.
- **`### Acceptance criteria`**: checkable `- [ ]` statements a reviewer can tick off.

`scripts/lanes.py spec-check <N…>` (or `--body-file F`) checks that the three headings are there and
not empty, and `queue.py` marks a current issue that fails it `needs spec`. Fix the issue (refine it,
below) before planning it. The doc-debt tracking issue is exempt: it is never work.

**Refining an existing issue** (a stub that became current, an issue opened by hand, one that fails
`spec-check`): rewrite its body into the format below from what GitHub and the repo already hold (the
lane, linked PRs and issues, docs, the code). Check every claim against the code before writing it,
keep what was already there, and mark anything you can't establish as open rather than guessing. Then
`gh issue edit <N> --body-file <file>` and run `spec-check <N>` again.

## Lane issue (label `lane` + a `P` label)

```markdown
### Background / problem
Why this lane exists: what users can't do today, or what's broken, with the evidence.

### What to fix
The feature this lane delivers, in user-visible terms.

### Acceptance criteria
- [ ] How we'll know the lane is done (the end-to-end behavior, checkable).

### Issues, in order
1. #A: <title> (one line)
2. #B: <title>
3. #C: <title> (stub, detailed when it gets close)

### Depends on
- Lane #X (why), or issue #Y (why), or "none". These are also native "blocked by" links.

### Out of scope
What this lane deliberately leaves to other lanes.
```

## Issue (a sub-issue of a lane)

Every issue uses the same sections as `.github/ISSUE_TEMPLATE/factory-task.yml`, so issues from this
skill and issues opened by hand look the same. Write the body in Markdown with these headings, in this
order (the first three are required, see above):

```markdown
### Background / problem

What is wrong or missing today, and why it matters now. Name the evidence: the PR, doc section, review
thread or measurement it comes from (aggregates only where `CLAUDE.md` restricts data). One or two
short paragraphs.

### What to fix

What should be true when this is done, in terms of user-visible behavior, plus a usage example (a
command or code snippet) when there is one. If an approach has been agreed, say it here as steps.

### Acceptance criteria

- [ ] Checkable statements: names of functions/classes/CLI flags, behaviors, error handling.
- [ ] What the tests prove, using offline fixtures only.
- [ ] Docs updated, named exactly: e.g. `README.md` "Usage" section, `CHANGELOG.md`, the docstring of
      `pkg.writer.write_sts`. Every doc the change makes wrong or stale counts, not just new ones.

### Context & pointers

- Depends on #A (short name) and #B (short name).        ← omit the line if there are none
- The modules, files and docs it touches, with paths.
- Specs or external references, with exact URLs. If something is unverified, say so explicitly
  ("schema not verified — the design must cite the official docs or block").
- Reuse opportunities and known pitfalls from the brainstorm.
- Lane and position: "Lane #L, step 2 of 3" (also visible from the native parent link).
- Verified against real data? Say which assumptions about external formats or data were confirmed
  (and how) and which are assumptions. Unverified ones are for the maintainer's reality check. Where `CLAUDE.md` allows reading
  real data, "verified locally, shapes only" is a valid answer.
- Risk tier: standard | critical (privacy/security code, a new external dependency, a data contract
  other issues build on).

### Out of scope

What this issue deliberately doesn't do, and which issue does it instead (`#N`) if any.

### Areas affected

One or more of the options in the issue template's "Areas affected" dropdown.
```

Issues that are polish or hardening rather than the main path get the `improvement` label. A
main-path issue never depends on an `improvement` issue. An `improvement` issue that collects review
findings still has the three sections: the background is the PR and why the findings didn't block it,
what to fix lists each finding with its review-thread link, and each acceptance criterion is one
finding fixed.

## Documentation todo (a sub-issue of "Documentation tech-debt")

A doc that's wrong or stale and isn't fixed by the PR at hand (a reviewer's `doc-debt` finding, or one
noticed while planning). File it with `scripts/lanes.py doc-debt add --title … --body-file …`, which
labels it `documentation`, `improvement`, `P2` and links it under the open issue titled exactly
"Documentation tech-debt" (created if missing). The body says:

```markdown
### Background / problem
`<path>` (<section>) says <what it says>, but <what the code does, with a file:line or command>.
Found in <review thread / PR / planning link>.

### What to fix
<the exact change>. Can ride along with the next PR that touches `<path>`.

### Acceptance criteria
- [ ] `<path>` (<section>) says <what it should say>, matching <file:line or command>.
```

`doc-debt add` refuses a body that fails `spec-check`.

## Quality bar

An issue is ready to create when a designer who has read only this issue, `CLAUDE.md` and the code
could write a design without asking anything. In practice:

- **The background stands on its own.** Someone who missed the brainstorm learns what is wrong, why it
  matters and where that is recorded. "See the plan" alone isn't background.
- **The goal is behavior, not implementation.** "Read a Claude Code session file into the canonical
  model" rather than "write a parser class".
- **Every acceptance criterion is checkable**, and most are testable offline. Avoid "works well",
  "is robust" or "handles edge cases" unless they're spelled out.
- **Dependencies are real**: B depends on A only if B needs A's code or decisions. False dependencies
  serialize work for nothing.
- **Scope is one PR.** If the criteria list runs past roughly 8 items, or spans several subsystems, split
  it.
- **Docs are named.** The "Docs updated" criterion lists the specific files and sections, so the
  reviewer can check them.
- **Hard rules are reflected.** If `CLAUDE.md` says redaction is on by default or data is never
  committed, the issue's criteria say how that applies here.
- **Nothing is invented.** Where the brainstorm left something open, the issue says it's open and makes
  it part of the design, or leaves it for the maintainer. Don't guess at it.

## Rolling-wave detail

Only the next one or two issues per lane need the full format and quality bar above. Later issues in a
lane can be **stubs**, but a stub still has the three required sections, each a few lines: the
problem, what to fix and the acceptance criteria as known today, plus its dependencies. Context,
paths and the full criteria come when it becomes the lane's next issue but one: refine it then (with
an Issue writer, or yourself). Plans written too early go stale; an issue with no stated problem or
criteria can't be planned at all.

## Dependency placeholders

When drafting several issues at once, refer to the others as `{{slug}}` (e.g.
`Depends on {{canonical-model}} (canonical model)`). The orchestrator creates the issues in dependency
order and replaces each placeholder with the real `#N`. `scripts/queue.py` reads dependencies from the
"Depends on #A, #B" line, so keep them on that one line.
