"""Log a score record to a local MLflow server over its REST API (no MLflow dependency).

Off unless a tracking URL is given (`--mlflow-url` or `RSI_MLFLOW_URL`); loopback only, like
Vellum's own tracing. Logging failures never fail an eval: the record on disk is the source.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from collections.abc import Callable

Post = Callable[[str, dict], dict]


def _post(url: str, body: dict) -> dict:
    req = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read() or b"{}")


def is_loopback(url: str) -> bool:
    host = urllib.parse.urlparse(url).hostname or ""
    return host in {"127.0.0.1", "localhost", "::1"}


def log_run(
    base_url: str,
    experiment: str,
    run_name: str,
    params: dict[str, object],
    metrics: dict[str, float | None],
    post: Post = _post,
) -> str | None:
    """Create one finished MLflow run with `params` and `metrics`; its id, or None on failure."""
    if not is_loopback(base_url):
        raise ValueError(f"MLflow URL must be loopback, got {base_url}")
    api = base_url.rstrip("/") + "/api/2.0/mlflow"
    try:
        try:
            exp = post(f"{api}/experiments/create", {"name": experiment})
            exp_id = exp["experiment_id"]
        except Exception:  # noqa: BLE001 - it already exists
            got = post(f"{api}/experiments/get-by-name", {"experiment_name": experiment})
            exp_id = got["experiment"]["experiment_id"]
        now = int(time.time() * 1000)
        run = post(
            f"{api}/runs/create",
            {"experiment_id": exp_id, "start_time": now, "run_name": run_name},
        )
        run_id = run["run"]["info"]["run_id"]
        post(
            f"{api}/runs/log-batch",
            {
                "run_id": run_id,
                "params": [{"key": k, "value": str(v)} for k, v in params.items()],
                "metrics": [
                    {"key": k, "value": float(v), "timestamp": now, "step": 0}
                    for k, v in metrics.items()
                    if v is not None
                ],
            },
        )
        post(f"{api}/runs/update", {"run_id": run_id, "status": "FINISHED", "end_time": now})
        return run_id
    except Exception as err:  # noqa: BLE001 - logging is best effort
        print(f"warning: MLflow logging failed: {err}")
        return None


def log_record(
    record: dict, base_url: str, experiment: str = "vellum-rsi-eval", post: Post = _post
) -> str | None:
    """Create one MLflow run for `record` (params, per-category metrics); return its id."""
    params = {
        "candidate": record["candidate"],
        "parent": record.get("parent") or "",
        "spec_hash": record["spec_hash"],
        "split": record["split"],
        "git_sha": record["git_sha"],
    }
    metrics = {"overall_accuracy": record.get("overall", {}).get("accuracy")}
    for cat, row in record.get("categories", {}).items():
        metrics[f"{cat}_accuracy"] = row["accuracy"]
    return log_run(base_url, experiment, record["run_id"], params, metrics, post)
