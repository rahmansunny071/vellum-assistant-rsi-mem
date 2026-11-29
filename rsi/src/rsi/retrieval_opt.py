"""`rsi optimize --surface retrieval-config`: search the memory-v3 retrieval config on dev.

The artifact is a JSON object of memory-v3 read-path keys (lane sizes, edge caps, the selector
switch). Each candidate becomes a candidate folder with a `[config]` table, scored per
(persona, seed) task by the same `vellum_eval` overlay as `rsi eval --candidate`. Every key is a
`memory.v3.*` read-path key, so a candidate reuses the baseline's memory snapshots (Stage B only).

Two methods share the evaluator, the cache and the bounds:

- `gepa`: GEPA's `optimize_anything` (https://github.com/gepa-ai/gepa) proposes new configs by
  reflecting on the failure feedback, with a local reflection model (`rsi.lm.LocalLM`);
- `random`: the comparison baseline, uniform samples inside the bounds (seeded).

A proposal with an unknown key, a wrong type or a value outside `SPACE` scores 0 and is never run.
Vellum applies the configured v3 values only once a memory holds 10 concept pages
(`MEMORY_V3_FULL_PROFILE_MIN_PAGES`), and only on an instance with `memory.v3.live` on.
"""

from __future__ import annotations

import json
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rsi.candidate import load_candidate
from rsi.gepa_opt import EvalCache, EvaluateFn, GepaError, Task, TaskResult


@dataclass(frozen=True)
class Knob:
    kind: type  # int or bool
    low: int = 0
    high: int = 0
    default: int | bool = 0


# Documented bounds: inside the Zod schema (`assistant/src/config/schemas/memory-v3.ts`) and around
# its defaults, so a search can't wander into values that only slow a turn down.
SPACE: dict[str, Knob] = {
    "memory.v3.hotSet.k": Knob(int, 0, 100, 40),
    "memory.v3.freshSet.k": Knob(int, 0, 200, 100),
    "memory.v3.needleK": Knob(int, 0, 200, 100),
    "memory.v3.denseK": Knob(int, 0, 200, 100),
    "memory.v3.replyQueryK": Knob(int, 0, 48, 12),
    "memory.v3.spanQueryK": Knob(int, 0, 24, 0),
    "memory.v3.selectorEnabled": Knob(bool, default=True),
    "memory.v3.edge.seedCount": Knob(int, 1, 40, 18),
    "memory.v3.edge.perSeed": Knob(int, 1, 12, 6),
    "memory.v3.edge.cap": Knob(int, 1, 90, 45),
    "memory.v3.learnedEdges.cap": Knob(int, 0, 40, 20),
}
COMPONENT = "retrieval_config"
OBJECTIVE = (
    "Find the memory-v3 retrieval config (a JSON object) that maximizes judged accuracy of a "
    "personal assistant's answers about the user's history. Keep exactly the keys of the seed, "
    "integers inside their bounds, and return only the JSON object."
)


def default_config() -> dict[str, int | bool]:
    return {k: knob.default for k, knob in SPACE.items()}


def background() -> str:
    lines = ["Keys and bounds (inclusive):"]
    for key, knob in SPACE.items():
        if knob.kind is bool:
            lines.append(f"- {key}: true or false (default {json.dumps(knob.default)})")
        else:
            lines.append(f"- {key}: integer {knob.low}..{knob.high} (default {knob.default})")
    lines.append(
        "Larger lanes surface more pages (better recall, more noise and cost); 0 disables a lane. "
        "selectorEnabled turns on the LLM selector that filters the candidate pool."
    )
    return "\n".join(lines)


def parse_config(text: str) -> dict[str, int | bool]:
    """The config in `text` (JSON, optionally fenced), checked against `SPACE`."""
    body = text.strip()
    if body.startswith("```"):
        body = body.strip("`").removeprefix("json").strip()
    try:
        data = json.loads(body)
    except json.JSONDecodeError as err:
        raise GepaError(f"not a JSON object: {err}") from None
    if not isinstance(data, dict):
        raise GepaError("not a JSON object")
    unknown = sorted(set(data) - set(SPACE))
    if unknown:
        raise GepaError(f"unknown keys: {', '.join(unknown)}")
    out: dict[str, int | bool] = {}
    for key, knob in SPACE.items():
        value = data.get(key, knob.default)
        if knob.kind is bool:
            if not isinstance(value, bool):
                raise GepaError(f"{key} must be true or false")
        elif isinstance(value, bool) or not isinstance(value, int):
            raise GepaError(f"{key} must be an integer")
        elif not knob.low <= value <= knob.high:
            raise GepaError(f"{key} must be within {knob.low}..{knob.high}, got {value}")
        out[key] = value
    return out


def canonical(config: dict[str, int | bool]) -> str:
    return json.dumps(config, indent=1, sort_keys=True)


def random_config(rng: random.Random) -> dict[str, int | bool]:
    return {
        k: rng.random() < 0.5 if knob.kind is bool else rng.randint(knob.low, knob.high)
        for k, knob in SPACE.items()
    }


def write_config_candidate(root: Path, config: dict[str, int | bool], parent: str) -> Path:
    """The candidate folder for one config (idempotent: same config, same folder)."""
    from rsi.gepa_opt import text_hash

    cid = f"retrieval-{text_hash(canonical(config))}"
    folder = root / cid
    if not (folder / "candidate.toml").exists():
        folder.mkdir(parents=True, exist_ok=True)
        lines = [
            f'id = "{cid}"',
            f'parent = "{parent}"',
            'description = "retrieval-config search proposal"',
            "",
            "[config]",
        ]
        lines += [f'"{k}" = {json.dumps(v)}' for k, v in sorted(config.items())]
        (folder / "candidate.toml").write_text("\n".join(lines) + "\n")
    cand = load_candidate(folder)  # validates
    if cand.write_path:
        raise GepaError(f"{cid} changes write-path keys; the retrieval search is read-path only")
    return folder


class ConfigScorer:
    """Scores a config on one task through the cache; invalid configs score 0 unrun."""

    def __init__(self, evaluate: EvaluateFn, workdir: Path, parent: str):
        self.evaluate_task = evaluate
        self.workdir = workdir
        self.parent = parent
        self.cache = EvalCache(workdir / "evals.jsonl")
        self.seen: dict[str, dict[str, int | bool]] = {}

    def score(self, config: dict[str, int | bool], task: Task) -> TaskResult:
        folder = write_config_candidate(self.workdir / "candidates", config, self.parent)
        self.seen[folder.name] = config
        result = self.cache.get(folder.name, task)
        if result is None:
            result = self.evaluate_task(folder, task)
            self.cache.put(folder.name, task, result)
        return result

    def score_text(self, text: str, task: Task) -> TaskResult:
        try:
            config = parse_config(text)
        except GepaError as err:
            return TaskResult(0.0, f"Invalid config, not run: {err}")
        return self.score(config, task)

    def mean(self, cid: str, tasks: list[Task]) -> float | None:
        got = [self.cache.get(cid, t) for t in tasks]
        if any(r is None for r in got):
            return None
        return sum(r.score for r in got if r) / len(tasks)


def _summary(scorer: ConfigScorer, tasks: list[Task], method: str, started: float) -> dict:
    rows = []
    for cid in sorted(scorer.seen):
        score = scorer.mean(cid, tasks)
        if score is not None:
            rows.append({"id": cid, "dev_score": score})
    seed_id = write_config_candidate(
        scorer.workdir / "candidates", default_config(), scorer.parent
    ).name
    best = max(rows, key=lambda r: r["dev_score"]) if rows else None
    summary = {
        "surface": "retrieval-config",
        "method": method,
        "tasks": [t.key for t in tasks],
        "candidates": rows,
        "seed_candidate": seed_id,
        "seed_score": scorer.mean(seed_id, tasks),
        "best_candidate": best["id"] if best else None,
        "best_score": best["dev_score"] if best else None,
        "evaluations": len(scorer.cache.rows),
        "wall_seconds": round(time.time() - started),
    }
    (scorer.workdir / "summary.json").write_text(json.dumps(summary, indent=1))
    return summary


def _check_run(workdir: Path, method: str, tasks: list[Task]) -> None:
    workdir.mkdir(parents=True, exist_ok=True)
    state = {"surface": "retrieval-config", "method": method, "tasks": [t.key for t in tasks]}
    task_file = workdir / "tasks.json"
    if task_file.exists() and json.loads(task_file.read_text()) != state:
        raise GepaError(f"{workdir} was started with other tasks or method; use a new --run-id")
    task_file.write_text(json.dumps(state))


def run_random(
    *,
    tasks: list[Task],
    evaluate: EvaluateFn,
    workdir: Path,
    max_evals: int,
    max_seconds: float,
    parent: str = "baseline",
    seed: int = 0,
) -> dict:
    """Random search: the default config first, then seeded uniform samples, all tasks each."""
    if not tasks:
        raise GepaError("no tasks: the spec's dev slice is empty")
    _check_run(workdir, "random", tasks)
    scorer = ConfigScorer(evaluate, workdir, parent)
    rng = random.Random(seed)
    started = time.time()
    configs = [default_config()]
    spent = 0
    while spent + len(tasks) <= max_evals and time.time() - started < max_seconds:
        config = configs.pop(0) if configs else random_config(rng)
        for task in tasks:
            scorer.score(config, task)
        spent += len(tasks)
    return _summary(scorer, tasks, "random", started)


def run_gepa_config(
    *,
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
    """GEPA `optimize_anything` over the config JSON, seeded with Vellum's defaults."""
    from gepa.optimize_anything import (
        EngineConfig,
        GEPAConfig,
        ReflectionConfig,
        optimize_anything,
    )
    from gepa.utils.stop_condition import TimeoutStopCondition

    if not tasks:
        raise GepaError("no tasks: the spec's dev slice is empty")
    _check_run(workdir, "gepa", tasks)
    scorer = ConfigScorer(evaluate, workdir, parent)
    started = time.time()

    def evaluator(candidate: dict[str, str], example: Task) -> tuple[float, dict]:
        result = scorer.score_text(candidate[COMPONENT], example)
        return result.score, {"feedback": result.feedback}

    config = GEPAConfig(
        engine=EngineConfig(
            run_dir=str(workdir / "gepa-state"),
            seed=seed,
            max_metric_calls=max_evals,
            # one test instance: evaluations must run one at a time
            parallel=False,
            max_workers=1,
            raise_on_exception=True,
            capture_stdio=False,
            use_cloudpickle=False,
        ),
        reflection=ReflectionConfig(
            reflection_lm=reflection_lm,
            reflection_minibatch_size=min(minibatch, len(tasks)),
        ),
        stop_callbacks=[TimeoutStopCondition(max_seconds)],
    )
    optimize_anything(
        {COMPONENT: canonical(default_config())},
        evaluator=evaluator,
        dataset=tasks,
        valset=tasks,
        objective=OBJECTIVE,
        background=background(),
        config=config,
    )
    return _summary(scorer, tasks, "gepa", started)
