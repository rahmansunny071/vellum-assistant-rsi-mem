"""Score records: one per `rsi eval`, merged from vellum_eval's per-run outputs.

A record holds aggregates and question ids with right/wrong only, never question text, answers or
memory content. Two records are comparable only when their `spec_hash` matches.
"""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from rsi.spec import Spec

RECORD_SCHEMA = 1


class RecordError(ValueError):
    pass


def read_run(run_dir: Path, spec: Spec) -> dict:
    """One vellum_eval run: its summary, and per-question right/wrong (ids only)."""
    summary = json.loads((run_dir / "summary.json").read_text())
    version = summary.get("convomem_arena_version")
    if version != spec.convomem_arena_version:
        raise RecordError(
            f"{run_dir} was scored by convomem-arena {version}, "
            f"the spec pins {spec.convomem_arena_version}"
        )
    items = []
    scores = run_dir / "scores.jsonl"
    if scores.exists():
        for line in scores.read_text().splitlines():
            s = json.loads(line)
            item = {
                "question_id": s["question_id"],
                "category": s["category"],
                "right": s.get("right"),
            }
            # Booleans only: where the answer was found, for failure labels (#8).
            for key in ("answer_in_memory", "answer_in_injection"):
                if key in s:
                    item[key] = bool(s[key])
            if "error" in s:
                item["error"] = True
            items.append(item)
    return {"summary": summary, "items": items}


def accuracy_table(items: list[dict]) -> dict[str, dict]:
    """Per category: n (all asked), right, errors (no verdict, counted as wrong), accuracy."""
    table: dict[str, dict] = defaultdict(lambda: {"n": 0, "right": 0, "errors": 0})
    for it in items:
        row = table[it["category"]]
        row["n"] += 1
        if it["right"] is None:
            row["errors"] += 1
        elif it["right"]:
            row["right"] += 1
    for row in table.values():
        row["accuracy"] = row["right"] / row["n"] if row["n"] else None
    return dict(table)


def build_record(
    spec: Spec,
    runs: list[dict],
    *,
    candidate: str,
    parent: str | None,
    git_sha: str,
    run_id: str,
    wall_seconds: float,
    candidate_meta: dict | None = None,
) -> dict:
    """Merge runs (each `{"persona", "seed", "items", "summary"}`) into one record.

    Questions with no verdict count as wrong, so a candidate can't gain by timing out.
    """
    items = [{"persona": r["persona"], "seed": r["seed"], **it} for r in runs for it in r["items"]]
    categories = accuracy_table(items)
    n = sum(r["n"] for r in categories.values())
    right = sum(r["right"] for r in categories.values())
    per_seed: dict[str, dict[str, float | None]] = {}
    for seed in sorted({r["seed"] for r in runs}):
        table = accuracy_table([it for it in items if it["seed"] == seed])
        per_seed[str(seed)] = {c: row["accuracy"] for c, row in table.items()}
    return {
        "schema": RECORD_SCHEMA,
        "run_id": run_id,
        "candidate": candidate,
        "parent": parent,
        "candidate_meta": candidate_meta or {},
        "spec_hash": spec.hash(),
        "spec": spec.to_dict(),
        "git_sha": git_sha,
        "split": spec.split,
        "personas": sorted({r["persona"] for r in runs}),
        "seeds": sorted({r["seed"] for r in runs}),
        "categories": categories,
        "overall": {"n": n, "right": right, "accuracy": right / n if n else None},
        "per_seed": per_seed,
        "items": items,
        "wall_seconds": round(wall_seconds),
    }


def write_record(record: dict, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1))
    return path


def load_record(path: str | Path) -> dict:
    record = json.loads(Path(path).read_text())
    if record.get("schema") != RECORD_SCHEMA:
        raise RecordError(f"{path}: unknown record schema {record.get('schema')}")
    return record
