"""`rsi gepa`: evolve a memory prompt with GEPA, scored by the frozen evaluator on dev.

Read-path surfaces (selector, router) reuse the baseline's memory snapshots, so a task costs one
Stage B. Write-path surfaces (consolidation, retrospective) shape the memory itself: every new
prompt rebuilds memory (Stage A) for every task, so they run on a small dev subset (`--max-tasks`),
usually overnight. A proposal that drops one of the seed's `{{PLACEHOLDER}}`s scores 0 unrun.

GEPA (https://github.com/gepa-ai/gepa, MIT, pinned in the `gepa` extra) proposes new prompt texts
by reflecting on failures. Here:

- a **task** is one (persona, seed) of the spec's dev slice; its score is judged accuracy, with
  errors counted as wrong;
- every text GEPA proposes becomes a candidate folder (`candidate.toml` plus the prompt file) under
  `~/.vellum-rsi/gepa/<run-id>/candidates/`, scored with the same `vellum_eval` overlay as
  `rsi eval --candidate`;
- GEPA's feedback for a task is the wrong answers with their failure labels (`rsi diagnose`),
  questions, gold answers and replies. That text stays on this machine: the reflection model is a
  local one (`rsi.lm.LocalLM`).

Scores are cached per (prompt hash, task) in `evals.jsonl`, and GEPA keeps its own state in the
run folder, so a run stopped by its budget or a crash resumes where it was. The best candidate
still has to pass `rsi eval` and `rsi compare` (and a test-split confirmation) before it is kept.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rsi import paths
from rsi.candidate import SURFACES, load_candidate
from rsi.diagnose import label
from rsi.runner import VellumEvalRunner
from rsi.spec import Spec

# Where the bundled prompt of a surface comes from in a vellum-assistant checkout: (module,
# expression) per article shape. The consolidation template depends on `memory.v3.live`: the v3
# template when it is on, the v2 one otherwise. Other surfaces need --seed-prompt.
CONSOLIDATION_MODULE = "assistant/src/plugins/defaults/memory/substrate/prompts/consolidation.ts"
BUNDLED_PROMPTS = {
    ("selector", None): (
        "assistant/src/plugins/defaults/memory/v3/pool-select.ts",
        'm.resolveSelectorPrompt(null, "/nonexistent")',
    ),
    ("consolidation", "v3"): (CONSOLIDATION_MODULE, "m.CONSOLIDATION_PROMPT_V3"),
    ("consolidation", "v2"): (CONSOLIDATION_MODULE, "m.CONSOLIDATION_PROMPT"),
}
PLACEHOLDER_RE = re.compile(r"\{\{[A-Z_]+\}\}")
MAX_EXAMPLES = 8
MAX_FIELD_CHARS = 600


class GepaError(ValueError):
    pass


@dataclass(frozen=True)
class Task:
    persona: str
    seed: int

    @property
    def key(self) -> str:
        return f"{self.persona}-s{self.seed}"


@dataclass
class TaskResult:
    score: float
    feedback: str


# (candidate folder, task) -> result. The real one runs vellum_eval; tests pass a fake.
EvaluateFn = Callable[[Path, Task], TaskResult]


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def bundled_prompt(source: Path, surface: str, shape: str | None = None) -> str:
    """The prompt Vellum ships for `surface` (and article shape), read from a checkout with bun."""
    if surface == "consolidation" and shape is None:
        raise GepaError(
            "the consolidation template depends on memory.v3.live: pass --article-shape"
        )
    key = (surface, shape if surface == "consolidation" else None)
    if key not in BUNDLED_PROMPTS:
        raise GepaError(f"no bundled prompt reader for {surface!r}; pass --seed-prompt")
    module, expr = BUNDLED_PROMPTS[key]
    script = f'const m = await import("./{module}"); process.stdout.write({expr});'
    out = subprocess.run(
        ["bun", "-e", script], cwd=source, capture_output=True, text=True, check=True
    )
    if not out.stdout.strip():
        raise GepaError(f"reading the bundled {surface} prompt from {source} returned nothing")
    return out.stdout


def missing_placeholders(seed_text: str, text: str) -> list[str]:
    """Template placeholders (`{{CUTOFF}}` and the like) of the seed that `text` dropped."""
    return sorted(set(PLACEHOLDER_RE.findall(seed_text)) - set(PLACEHOLDER_RE.findall(text)))


def write_candidate(root: Path, surface: str, text: str, parent: str) -> Path:
    """The candidate folder for one prompt text (idempotent: same text, same folder)."""
    cid = f"gepa-{surface}-{text_hash(text)}"
    folder = root / cid
    if not (folder / "candidate.toml").exists():
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{surface}.md").write_text(text)
        (folder / "candidate.toml").write_text(
            f'id = "{cid}"\nparent = "{parent}"\n'
            f'description = "GEPA proposal for the {surface} prompt"\n\n'
            f'[prompts]\n{surface} = "{surface}.md"\n'
        )
    load_candidate(folder)  # validates
    return folder


def _clip(text: str) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= MAX_FIELD_CHARS else text[: MAX_FIELD_CHARS - 3] + "..."


def feedback_from_run(run_dir: Path) -> tuple[float, str]:
    """Accuracy (errors wrong) and a feedback text from one vellum_eval run folder."""
    scores = [json.loads(x) for x in (run_dir / "scores.jsonl").read_text().splitlines()]
    plan = json.loads((run_dir / "plan.json").read_text())
    questions = {q["id"]: q for q in plan["questions"]}
    replies = {}
    answers = run_dir / "answers.jsonl"
    if answers.exists():
        for line in answers.read_text().splitlines():
            a = json.loads(line)
            replies[a["question_id"]] = a.get("reply") or a.get("error") or ""
    right = sum(1 for s in scores if s.get("right") is True)
    accuracy = right / len(scores) if scores else 0.0
    wrong = [s for s in scores if label(s) is not None]
    lines = [f"{right} of {len(scores)} questions right."]
    for s in wrong[:MAX_EXAMPLES]:
        q = questions.get(s["question_id"], {})
        lines.append(
            f"- [{s['category']}, {label(s)}] Q: {_clip(q.get('question', ''))} | "
            f"expected: {_clip(q.get('answer', ''))} | "
            f"reply: {_clip(replies.get(s['question_id'], ''))}"
        )
    if len(wrong) > MAX_EXAMPLES:
        lines.append(f"(and {len(wrong) - MAX_EXAMPLES} more wrong answers)")
    lines.append(
        "Labels: write_miss = the fact never reached memory; retrieval_miss = in memory but not "
        "selected for the reply; answer_miss = selected and still wrong; over_injection = "
        "memory was injected for a question that should be declined; no_memory = nothing injected."
    )
    return accuracy, "\n".join(lines)


def vellum_eval_fn(
    spec: Spec, make_runner: Callable[[Path], VellumEvalRunner], out_root: Path
) -> EvaluateFn:
    """Score a candidate on one task with `vellum_eval`, the same way `rsi eval` does."""
    if spec.split != "dev":
        raise GepaError("GEPA tunes on dev only; the test split is held out")

    def run(folder: Path, task: Task) -> TaskResult:
        runner = make_runner(folder)
        out = out_root / folder.name / paths.safe_name(task.key)
        run_dir = runner.run(spec, task.persona, task.seed, out)
        score, feedback = feedback_from_run(run_dir)
        return TaskResult(score, feedback)

    return run


class EvalCache:
    """`evals.jsonl`: one line per (prompt hash, task); lets a stopped run resume for free."""

    def __init__(self, path: Path):
        self.path = path
        self.rows: dict[tuple[str, str], TaskResult] = {}
        if path.exists():
            for line in path.read_text().splitlines():
                r = json.loads(line)
                self.rows[(r["candidate"], r["task"])] = TaskResult(r["score"], r["feedback"])

    def get(self, cid: str, task: Task) -> TaskResult | None:
        return self.rows.get((cid, task.key))

    def put(self, cid: str, task: Task, result: TaskResult) -> None:
        self.rows[(cid, task.key)] = result
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            row = {"candidate": cid, "task": task.key, **result.__dict__}
            f.write(json.dumps(row) + "\n")


class SurfaceAdapter:
    """GEPA adapter: one component (the prompt text of `surface`), tasks are (persona, seed)."""

    def __init__(
        self, surface: str, evaluate: EvaluateFn, workdir: Path, parent: str, seed_text: str = ""
    ):
        self.surface = surface
        self.seed_text = seed_text
        self.evaluate_task = evaluate
        self.workdir = workdir
        self.parent = parent
        self.cache = EvalCache(workdir / "evals.jsonl")
        self.propose_new_texts = None  # use GEPA's default reflective proposer

    def evaluate(self, batch: list[Task], candidate: dict[str, str], capture_traces: bool = False):
        from gepa.core.adapter import EvaluationBatch

        folder = write_candidate(
            self.workdir / "candidates", self.surface, candidate[self.surface], self.parent
        )
        outputs, scores, trajectories = [], [], []
        dropped = missing_placeholders(self.seed_text, candidate[self.surface])
        if dropped:
            # Vellum fills these at run time (the cutoff, core pages): a prompt without them is not run.
            note = f"Invalid prompt: it must keep the placeholders {', '.join(dropped)} verbatim."
            for task in batch:
                outputs.append({"candidate": folder.name, "task": task.key})
                scores.append(0.0)
                trajectories.append({"task": task.key, "feedback": note})
            return EvaluationBatch(
                outputs=outputs,
                scores=scores,
                trajectories=trajectories if capture_traces else None,
            )
        for task in batch:
            result = self.cache.get(folder.name, task)
            if result is None:
                result = self.evaluate_task(folder, task)
                self.cache.put(folder.name, task, result)
            outputs.append({"candidate": folder.name, "task": task.key})
            scores.append(result.score)
            trajectories.append({"task": task.key, "feedback": result.feedback})
        return EvaluationBatch(
            outputs=outputs, scores=scores, trajectories=trajectories if capture_traces else None
        )

    def make_reflective_dataset(self, candidate, eval_batch, components_to_update):
        records = [
            {
                "Inputs": f"ConvoMem persona and seed {t['task']}",
                "Generated Outputs": f"judged accuracy {s:.2f}",
                "Feedback": t["feedback"],
            }
            for t, s in zip(eval_batch.trajectories or [], eval_batch.scores, strict=False)
        ]
        return {name: records for name in components_to_update}


def run_gepa(
    *,
    surface: str,
    seed_text: str,
    tasks: list[Task],
    evaluate: EvaluateFn,
    reflection_lm: Any,
    workdir: Path,
    max_evals: int,
    max_seconds: float,
    minibatch: int = 2,
    parent: str = "baseline",
    seed: int = 0,
) -> dict:
    """Run (or resume) GEPA; write and return `summary.json` (scores and candidate ids only)."""
    import gepa
    from gepa.utils.stop_condition import TimeoutStopCondition

    if surface not in SURFACES:
        raise GepaError(f"unknown prompt surface {surface!r}")
    if not tasks:
        raise GepaError("no tasks: the spec's dev slice is empty")
    workdir.mkdir(parents=True, exist_ok=True)
    # GEPA's saved state refers to tasks by position, so a resume must see the same task list.
    task_file = workdir / "tasks.json"
    keys = [t.key for t in tasks]
    if task_file.exists() and json.loads(task_file.read_text()) != {
        "surface": surface,
        "tasks": keys,
    }:
        raise GepaError(f"{workdir} was started with other tasks or surface; use a new --run-id")
    task_file.write_text(json.dumps({"surface": surface, "tasks": keys}))
    adapter = SurfaceAdapter(surface, evaluate, workdir, parent, seed_text)
    started = time.time()
    result = gepa.optimize(
        seed_candidate={surface: seed_text},
        trainset=tasks,
        valset=tasks,
        adapter=adapter,
        reflection_lm=reflection_lm,
        reflection_minibatch_size=min(minibatch, len(tasks)),
        max_metric_calls=max_evals,
        stop_callbacks=[TimeoutStopCondition(max_seconds)],
        run_dir=str(workdir / "gepa-state"),
        seed=seed,
        display_progress_bar=False,
        raise_on_exception=True,
    )
    texts = [c[surface] for c in result.candidates]
    ids = [f"gepa-{surface}-{text_hash(t)}" for t in texts]
    for t in texts:
        write_candidate(workdir / "candidates", surface, t, parent)
    summary = {
        "surface": surface,
        "write_path": SURFACES[surface][1],
        "tasks": [t.key for t in tasks],
        "candidates": [
            {"id": i, "dev_score": s} for i, s in zip(ids, result.val_aggregate_scores, strict=True)
        ],
        "seed_candidate": ids[0],
        "seed_score": result.val_aggregate_scores[0],
        "best_candidate": ids[result.best_idx],
        "best_score": result.val_aggregate_scores[result.best_idx],
        "evaluations": len(adapter.cache.rows),
        "wall_seconds": round(time.time() - started),
    }
    (workdir / "summary.json").write_text(json.dumps(summary, indent=1))
    return summary
