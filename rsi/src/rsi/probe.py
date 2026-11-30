"""`rsi probe`: where each fact was lost, capture or consolidation, without a judge.

convomem-arena's probe (`python -m convomem_arena.vellum_eval.probe`, or `RSI_VELLUM_PROBE`) reads
each (persona, seed) build snapshot of a record and writes `probe.json` in that vellum_eval run
directory: per fact question (`user_facts`, `changing_facts`), whether the gold answer is in the
buffer or archive (captured) and in a concept page (written), with the same `contains_answer`
matcher the run's `answer_in_memory` uses. `rsi` only calls it, so the matcher has one copy.

This module pools those files into `probe.json` next to `record.json`: per category and per seed,
capture and write rates, how many facts were never captured or lost in consolidation, and the same
split for wrong answers only (whose total is `rsi diagnose`'s `write_miss`). It holds counts and
rates only, never question ids, answers or memory text.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from rsi.diagnose import run_dirs

PROBE_SCHEMA = 1
Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


def default_command() -> list[str]:
    env = os.environ.get("RSI_VELLUM_PROBE")
    if env:
        return shlex.split(env)
    return [sys.executable, "-m", "convomem_arena.vellum_eval.probe"]


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True)


def _wrong_ids(run_dir: Path) -> set[str]:
    scores = run_dir / "scores.jsonl"
    if not scores.is_file():
        return set()
    out = set()
    for line in scores.read_text().splitlines():
        if line.strip():
            row = json.loads(line)
            if row.get("right") is False:
                out.add(row["question_id"])
    return out


def _tally() -> dict[str, int]:
    return {
        "n": 0,
        "captured": 0,
        "written": 0,
        "never_captured": 0,
        "lost_in_consolidation": 0,
        "wrong": 0,
        "wrong_never_captured": 0,
        "wrong_lost_in_consolidation": 0,
    }


def _add(t: dict[str, int], q: dict, wrong: bool) -> None:
    captured, written = bool(q["in_buffer"]), bool(q["in_pages"])
    t["n"] += 1
    t["captured"] += captured
    t["written"] += written
    if not written:
        key = "lost_in_consolidation" if captured else "never_captured"
        t[key] += 1
        if wrong:
            t[f"wrong_{key}"] += 1
    t["wrong"] += wrong


def _rates(t: dict[str, int]) -> dict:
    n = t["n"]
    return {
        **t,
        "capture_rate": round(t["captured"] / n, 4) if n else None,
        "write_rate": round(t["written"] / n, 4) if n else None,
    }


def probe(run_root: Path, command: list[str] | None = None, run: Run = _run) -> dict:
    """Probe every (persona, seed) run of a record; write and return the pooled `probe.json`."""
    runs = run_dirs(run_root)
    if not runs:
        raise RuntimeError(f"no vellum_eval runs under {run_root / 'vellum-eval'}")
    for _, _, run_dir in runs:
        (run_dir / "probe.json").unlink(missing_ok=True)
    proc = run([*(command or default_command()), *(str(d) for _, _, d in runs)])
    overall = _tally()
    by_cat: dict[str, dict[str, int]] = defaultdict(_tally)
    by_seed: dict[int, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(_tally))
    counts = {"runs": len(runs), "probed": 0, "no_snapshot": 0, "failed": 0}
    sizes = {"buffer_entries": 0, "archive_entries": 0, "pages": 0}
    for _, seed, run_dir in runs:
        path = run_dir / "probe.json"
        if not path.is_file():
            counts["failed"] += 1
            continue
        result = json.loads(path.read_text())
        if result.get("snapshot") is None:
            counts["no_snapshot"] += 1
            continue
        counts["probed"] += 1
        for k in sizes:
            sizes[k] += int((result.get("counts") or {}).get(k, 0))
        wrong = _wrong_ids(run_dir)
        for q in result.get("questions") or []:
            is_wrong = q["question_id"] in wrong
            for t in (overall, by_cat[q["category"]], by_seed[seed][q["category"]]):
                _add(t, q, is_wrong)
    if counts["probed"] == 0 and counts["failed"]:
        hint = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or [""]
        raise RuntimeError(
            f"the convomem-arena probe wrote nothing (exit {proc.returncode}): {hint[0]}. "
            "It needs a convomem-arena with `vellum_eval.probe` "
            "(set RSI_VELLUM_PROBE to its command)"
        )
    summary = {
        "schema": PROBE_SCHEMA,
        "counts": counts,
        "sizes": sizes,
        "overall": _rates(overall),
        "categories": {c: _rates(t) for c, t in sorted(by_cat.items())},
        "per_seed": {
            str(s): {c: _rates(t) for c, t in sorted(cats.items())}
            for s, cats in sorted(by_seed.items())
        },
    }
    (run_root / "probe.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    return summary


def metrics(summary: dict) -> dict[str, float]:
    """Ledger metrics: rates and loss counts overall, per category and per seed."""
    keep = ("capture_rate", "write_rate", "never_captured", "lost_in_consolidation", "n")
    out: dict[str, float] = {}

    def put(prefix: str, row: dict) -> None:
        for k in keep:
            if isinstance(row.get(k), (int, float)):
                out[f"{prefix}{k}"] = float(row[k])

    put("", summary["overall"])
    for cat, row in summary["categories"].items():
        put(f"{cat}_", row)
    for seed, cats in summary["per_seed"].items():
        for cat, row in cats.items():
            for k in ("capture_rate", "write_rate"):
                if isinstance(row.get(k), (int, float)):
                    out[f"{cat}_{k}_s{seed}"] = float(row[k])
    for k, v in summary["sizes"].items():
        out[k] = float(v)
    return out


def format_probe(summary: dict) -> str:
    cols = ("n", "capture_rate", "write_rate", "never_captured", "lost_in_consolidation")
    lines = [f"{'category':<16} " + " ".join(f"{c:>21}" for c in cols)]
    rows = [*summary["categories"].items(), ("overall", summary["overall"])]
    for cat, row in rows:
        lines.append(f"{cat:<16} " + " ".join(f"{str(row.get(c)):>21}" for c in cols))
    c = summary["counts"]
    lines.append(
        f"runs {c['runs']}: probed {c['probed']}, no snapshot {c['no_snapshot']}, "
        f"failed {c['failed']}"
    )
    return "\n".join(lines)
