"""The current baseline: `~/.vellum-rsi/baseline.json` points at one record and keeps the history.

`rsi baseline set <record>` moves the pointer and keeps the previous one; `rsi baseline rollback`
moves it back in one command.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from rsi import paths
from rsi.record import load_record


class BaselineError(ValueError):
    pass


def pointer_path(home: Path | None = None) -> Path:
    return (home or paths.rsi_home()) / "baseline.json"


def _read(home: Path | None) -> dict:
    p = pointer_path(home)
    if not p.exists():
        return {"current": None, "history": []}
    return json.loads(p.read_text())


def _write(state: dict, home: Path | None) -> None:
    p = pointer_path(home)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=1))
    tmp.replace(p)


def current(home: Path | None = None) -> Path:
    state = _read(home)
    if not state["current"]:
        raise BaselineError("no baseline yet: run `rsi eval`, then `rsi baseline set <record>`")
    return Path(state["current"]["record"])


def set_baseline(record_path: Path, home: Path | None = None) -> dict:
    record_path = record_path.resolve()
    record = load_record(record_path)
    if record["split"] != "dev":
        raise BaselineError("a baseline is a dev record; test runs only confirm a promotion")
    state = _read(home)
    if state["current"]:
        if state["current"]["spec_hash"] != record["spec_hash"]:
            raise BaselineError(
                "the new baseline uses a different spec than the current one; "
                "a spec change starts a new baseline history (move baseline.json aside first)"
            )
        state["history"].append(state["current"])
    state["current"] = {
        "record": str(record_path),
        "run_id": record["run_id"],
        "candidate": record["candidate"],
        "spec_hash": record["spec_hash"],
        "split": record["split"],
        "set_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _write(state, home)
    return state


def rollback(home: Path | None = None) -> dict:
    state = _read(home)
    if not state["history"]:
        raise BaselineError("no previous baseline to roll back to")
    state["current"] = state["history"].pop()
    _write(state, home)
    return state


def show(home: Path | None = None) -> dict:
    return _read(home)
