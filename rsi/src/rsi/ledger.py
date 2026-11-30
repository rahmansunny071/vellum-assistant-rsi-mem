"""The run ledger: one append-only JSONL file indexing every rsi run, readable without MLflow.

Each run first writes its own directory, then one ledger line (`~/.vellum-rsi/runs.jsonl`), then
tries MLflow. The run directory is the source of truth; the ledger is the index; MLflow is a view
over both. A run whose MLflow logging failed stays `mlflow: pending` until `rsi mlflow sync`
logs it.

The file is append-only: a later line for the same `run_id` updates the earlier one field by field
(for example `mlflow: logged`), and `latest()` folds them.
"""

from __future__ import annotations

import csv
import json
import shutil
import sqlite3
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from rsi import paths

LEDGER_SCHEMA = 1
Logger = Callable[[dict], "str | None"]


def ledger_path(home: Path | None = None) -> Path:
    return (home or paths.rsi_home()) / "runs.jsonl"


def append(line: dict, home: Path | None = None) -> None:
    path = ledger_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, sort_keys=True) + "\n")


def lines(home: Path | None = None) -> list[dict]:
    path = ledger_path(home)
    if not path.is_file():
        return []
    out = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            out.append(json.loads(raw))
        except json.JSONDecodeError:
            continue  # a torn last line from a crash; the run directory still holds the run
    return out


def latest(home: Path | None = None) -> dict[str, dict]:
    """run_id -> the run's entry with every later update merged in, in first-seen order."""
    runs: dict[str, dict] = {}
    for line in lines(home):
        run_id = line.get("run_id")
        if not run_id:
            continue
        runs.setdefault(run_id, {}).update(line)
    return runs


def entry(
    kind: str,
    run_id: str,
    run_dir: Path,
    *,
    params: dict | None = None,
    metrics: dict | None = None,
    phase: str | None = None,
) -> dict:
    return {
        "schema": LEDGER_SCHEMA,
        "run_id": run_id,
        "kind": kind,
        "phase": phase,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "run_dir": str(run_dir),
        "params": {k: v for k, v in (params or {}).items() if v is not None},
        "metrics": {k: v for k, v in (metrics or {}).items() if v is not None},
        "mlflow": "pending",
    }


def record_entry(record: dict, run_dir: Path, phase: str | None = None) -> dict:
    """A ledger entry for an `rsi eval` record: params, accuracy per category and per seed."""
    meta = record.get("candidate_meta") or {}
    params = {
        "candidate": record.get("candidate"),
        "parent": record.get("parent"),
        "spec_hash": record.get("spec_hash"),
        "judge_card_hash": (record.get("spec") or {}).get("judge_card_hash"),
        "candidate_hash": meta.get("hash"),
        "split": record.get("split"),
        "git_sha": record.get("git_sha"),
        "personas": len(record.get("personas") or []),
        "seeds": ",".join(str(s) for s in record.get("seeds") or []),
        "models": json.dumps(meta.get("models"), sort_keys=True) if meta.get("models") else None,
    }
    metrics: dict[str, float | None] = {
        "overall_accuracy": (record.get("overall") or {}).get("accuracy"),
        "wall_seconds": record.get("wall_seconds"),
    }
    for cat, row in (record.get("categories") or {}).items():
        metrics[f"{cat}_accuracy"] = row.get("accuracy")
    for seed, cats in (record.get("per_seed") or {}).items():
        for cat, acc in (cats or {}).items():
            value = acc.get("accuracy") if isinstance(acc, dict) else acc
            metrics[f"{cat}_accuracy_s{seed}"] = value
    return entry("eval", record["run_id"], run_dir, params=params, metrics=metrics, phase=phase)


def flat_metrics(obj: object, prefix: str = "") -> dict[str, float]:
    """Numeric leaves of a nested dict as `a.b.c` metric names (booleans and text are skipped)."""
    out: dict[str, float] = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.update(flat_metrics(v, f"{prefix}{k}."))
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        out[prefix.rstrip(".")] = float(obj)
    return out


def track(line: dict, logger: Logger | None, home: Path | None = None) -> dict:
    """Append `line`, then log it with `logger` (MLflow). Logging never fails the run."""
    append(line, home)
    if logger is None:
        return line
    run_id = None
    try:
        run_id = logger(line)
    except Exception as err:  # noqa: BLE001 - logging is best effort
        print(f"warning: MLflow logging failed: {err}", file=sys.stderr)
    if run_id:
        update = {"run_id": line["run_id"], "mlflow": "logged", "mlflow_run_id": run_id}
        append(update, home)
        return {**line, **update}
    return line


def sync(logger: Logger, home: Path | None = None) -> dict[str, int]:
    """Log every pending run. Already-logged runs are skipped, so a second sync logs nothing."""
    counts = {"logged": 0, "failed": 0, "skipped": 0}
    for run_id, line in latest(home).items():
        if line.get("mlflow") == "logged":
            counts["skipped"] += 1
            continue
        try:
            mlflow_id = logger(line)
        except Exception:  # noqa: BLE001 - try the rest
            mlflow_id = None
        if mlflow_id:
            append({"run_id": run_id, "mlflow": "logged", "mlflow_run_id": mlflow_id}, home)
            counts["logged"] += 1
        else:
            counts["failed"] += 1
    return counts


def backfill(home: Path | None = None, phase: str | None = None) -> int:
    """Add a ledger entry for every `runs/<id>/record.json` the ledger doesn't know yet."""
    home = home or paths.rsi_home()
    known = set(latest(home))
    added = 0
    runs_root = home / "runs"
    if not runs_root.is_dir():
        return 0
    for record_path in sorted(runs_root.glob("*/record.json")):
        try:
            record = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if record.get("run_id") in known or "run_id" not in record:
            continue
        append(record_entry(record, record_path.parent, phase=phase), home)
        added += 1
    return added


def export_csv(out_dir: Path, home: Path | None = None) -> Path:
    """Write `runs.csv` (one row per run, params and metrics flattened) and a ledger copy."""
    runs = list(latest(home).values())
    base = ["run_id", "kind", "phase", "created", "mlflow", "mlflow_run_id", "run_dir"]
    param_keys = sorted({k for r in runs for k in (r.get("params") or {})})
    metric_keys = sorted({k for r in runs for k in (r.get("metrics") or {})})
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "runs.csv"
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(base + [f"param.{k}" for k in param_keys] + [f"metric.{k}" for k in metric_keys])
        for r in runs:
            params = r.get("params") or {}
            metrics = r.get("metrics") or {}
            w.writerow(
                [r.get(k, "") for k in base]
                + [params.get(k, "") for k in param_keys]
                + [metrics.get(k, "") for k in metric_keys]
            )
    src = ledger_path(home)
    if src.is_file():
        shutil.copy2(src, out_dir / "runs.jsonl")
    return path


def backup(
    out_dir: Path,
    *,
    home: Path | None = None,
    mlflow_db: Path | None = None,
    extra_dirs: Iterable[Path] = (),
) -> dict[str, str]:
    """Back up the MLflow database (SQLite online backup), the ledger and the run directories."""
    home = home or paths.rsi_home()
    out_dir.mkdir(parents=True, exist_ok=True)
    done: dict[str, str] = {}
    db = mlflow_db or home / "mlflow" / "mlflow.db"
    if db.is_file():
        target = out_dir / "mlflow.db"
        src = sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)
        try:
            dst = sqlite3.connect(target)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        done["mlflow_db"] = str(target)
    if ledger_path(home).is_file():
        shutil.copy2(ledger_path(home), out_dir / "runs.jsonl")
        done["ledger"] = str(out_dir / "runs.jsonl")
    for src_dir in [home / "runs", *extra_dirs]:
        if src_dir.is_dir():
            dest = out_dir / src_dir.name
            shutil.copytree(src_dir, dest, dirs_exist_ok=True)
            done[src_dir.name] = str(dest)
    return done
