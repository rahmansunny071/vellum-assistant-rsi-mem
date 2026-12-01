"""Log rsi runs to a local MLflow server over its REST API (no MLflow dependency).

Off unless a tracking URL is given (`--mlflow-url` or `RSI_MLFLOW_URL`); loopback only, like
Vellum's own tracing. Logging failures never fail a run: the run directory and the ledger
(`rsi.ledger`) are the source, and `rsi mlflow sync` logs whatever is still pending.

Every MLflow run carries the tag `rsi.run_id`, so logging the same rsi run twice finds the first
MLflow run instead of making a second one. MLflow refuses to change a logged param, so when a
resumed or re-judged run comes back with a different value (such as `git_sha`), the new value goes
to the tag `rsi.param.<name>` and the first value stays the param.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable

Post = Callable[[str, dict], dict]
Get = Callable[[str, dict], dict]

EXPERIMENTS = {
    "eval": "vellum-rsi-eval",
    "probe": "vellum-rsi-eval",
    "regrade": "vellum-rsi-eval",
    "smoke": "vellum-rsi-eval",
    "report": "vellum-rsi-eval",
    "compare": "vellum-rsi-eval",
    "gepa": "vellum-rsi-gepa",
    "optimize": "vellum-rsi-optimize",
    "train": "vellum-rsi-train",
    "eval-model": "vellum-rsi-train",
}
RUN_ID_TAG = "rsi.run_id"


def _post(url: str, body: dict) -> dict:
    req = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read() or b"{}")


def _get(url: str, query: dict) -> dict:
    with urllib.request.urlopen(f"{url}?{urllib.parse.urlencode(query)}", timeout=10) as resp:
        return json.loads(resp.read() or b"{}")


def default_url() -> str | None:
    return os.environ.get("RSI_MLFLOW_URL") or None


def is_loopback(url: str) -> bool:
    host = urllib.parse.urlparse(url).hostname or ""
    return host in {"127.0.0.1", "localhost", "::1"}


def _api(base_url: str) -> str:
    if not is_loopback(base_url):
        raise ValueError(f"MLflow URL must be loopback, got {base_url}")
    return base_url.rstrip("/") + "/api/2.0/mlflow"


def experiment_id(api: str, name: str, post: Post, get: Get) -> str:
    """The id of experiment `name`, created when missing. `get-by-name` is a GET (MLflow REST)."""
    try:
        return get(f"{api}/experiments/get-by-name", {"experiment_name": name})["experiment"][
            "experiment_id"
        ]
    except Exception:  # noqa: BLE001 - missing: create it
        return post(f"{api}/experiments/create", {"name": name})["experiment_id"]


def find_run(api: str, exp_id: str, rsi_run_id: str, post: Post) -> tuple[str | None, dict]:
    """The MLflow run logged for `rsi_run_id` and its params, or (None, {})."""
    found = post(
        f"{api}/runs/search",
        {
            "experiment_ids": [exp_id],
            "filter": f"tags.`{RUN_ID_TAG}` = '{rsi_run_id}'",
            "max_results": 1,
        },
    )
    runs = found.get("runs") or []
    if not runs:
        return None, {}
    params = {p["key"]: p["value"] for p in (runs[0].get("data") or {}).get("params") or []}
    return runs[0]["info"]["run_id"], params


def log_run(
    base_url: str,
    experiment: str,
    run_name: str,
    params: dict[str, object],
    metrics: dict[str, float | None],
    post: Post = _post,
    get: Get = _get,
    tags: dict[str, str] | None = None,
    strict: bool = False,
) -> str | None:
    """Create one finished MLflow run (or find the one already logged); its id, or None."""
    try:
        api = _api(base_url)
        exp_id = experiment_id(api, experiment, post, get)
        now = int(time.time() * 1000)
        # A run found by its tag may be half-logged (created, then log-batch failed), so the batch
        # and the FINISHED update are always (re)sent; identical params are accepted again.
        run_id, logged = find_run(api, exp_id, run_name, post)
        values = {k: str(v)[:500] for k, v in params.items()}
        changed = {k: v for k, v in values.items() if k in logged and logged[k] != v}
        if not run_id:
            all_tags = {RUN_ID_TAG: run_name, **(tags or {})}
            run = post(
                f"{api}/runs/create",
                {
                    "experiment_id": exp_id,
                    "start_time": now,
                    "run_name": run_name,
                    "tags": [{"key": k, "value": str(v)} for k, v in all_tags.items()],
                },
            )
            run_id = run["run"]["info"]["run_id"]
        post(
            f"{api}/runs/log-batch",
            {
                "run_id": run_id,
                "params": [{"key": k, "value": v} for k, v in values.items() if k not in changed],
                "tags": [{"key": f"rsi.param.{k}", "value": v} for k, v in changed.items()],
                "metrics": [
                    {"key": k, "value": float(v), "timestamp": now, "step": 0}
                    for k, v in metrics.items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                ],
            },
        )
        post(f"{api}/runs/update", {"run_id": run_id, "status": "FINISHED", "end_time": now})
        return run_id
    except Exception as err:  # noqa: BLE001 - logging is best effort
        if strict:
            raise
        print(f"warning: MLflow logging failed: {err}", file=sys.stderr)
        return None


def entry_logger(base_url: str, post: Post = _post, get: Get = _get):
    """A `ledger.Logger`: logs a ledger entry as one MLflow run, tagged with its run directory."""

    def log(line: dict) -> str | None:
        return log_run(
            base_url,
            EXPERIMENTS.get(line.get("kind", ""), "vellum-rsi"),
            line["run_id"],
            line.get("params") or {},
            line.get("metrics") or {},
            post=post,
            get=get,
            tags={
                "rsi.kind": line.get("kind", ""),
                "rsi.phase": line.get("phase") or "",
                "rsi.run_dir": line.get("run_dir", ""),
            },
        )

    return log
