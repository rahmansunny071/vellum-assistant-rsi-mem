"""`rsi smoke --profile <p>`: can one model drive Vellum's memory agents? (docs/memory-gameplan.md)

Runs one dev persona at one seed with every memory call site (`CALL_SITES`) and the main agent on
one profile of `eval/profiles.toml`, through the normal `rsi eval` path (Opus-judged), then the
capture/write probe. `smoke.json` next to the record keeps counts, rates and times only:

- `retrospectives_done` / `retrospectives_wanted`, and `buffer_entries` (what the retrospectives
  captured with `remember`, counted before consolidation)
- `concept_pages` after consolidation, and `stalled` (no retrospective ran, or no page written)
- `ask_errors` (questions the main agent didn't answer) and the judged `accuracy`
- `capture_rate` / `write_rate` from the probe
- `build_seconds`, `retrospective_seconds`, `consolidation_seconds`, `ask_seconds`
"""

from __future__ import annotations

import json
from pathlib import Path

from rsi.candidate import CALL_SITES, PROFILES_FILE, Candidate, CandidateError, load_profiles
from rsi.diagnose import run_dirs


def smoke_candidate(profile: str, profiles_file: Path = PROFILES_FILE) -> Candidate:
    """A candidate that routes every call site to `profile`."""
    known = load_profiles(profiles_file)
    if profile not in known:
        raise CandidateError(f"unknown profile {profile!r}, use one of {sorted(known)}")
    return Candidate(
        id=f"smoke-{profile}",
        parent="baseline",
        folder=profiles_file.parent,
        description=f"every call site on {profile}",
        models={site: profile for site in sorted(CALL_SITES)},
        profiles={profile: known[profile]},
    )


def _int(value: object) -> int:
    return value if isinstance(value, int) else 0


def summarize(run_root: Path, profile: str, record: dict, probe: dict | None) -> dict:
    """Counts, rates and times of one smoke run (no questions, answers or memory text)."""
    out: dict = {
        "schema": 1,
        "profile": profile,
        "run_id": record.get("run_id"),
        "retrospectives_done": 0,
        "retrospectives_wanted": 0,
        "buffer_entries": 0,
        "concept_pages": 0,
        "ask_errors": 0,
        "questions": 0,
        "build_seconds": 0,
        "retrospective_seconds": 0,
        "consolidation_seconds": 0,
        "ask_seconds": 0,
    }
    for _, _, run_dir in run_dirs(run_root):
        build_file = run_dir / "build.json"
        build = json.loads(build_file.read_text()) if build_file.is_file() else {}
        retros = build.get("retrospectives") or {}
        cons = build.get("consolidation") or {}
        out["retrospectives_done"] += _int(retros.get("done"))
        out["retrospectives_wanted"] += _int(retros.get("wanted"))
        out["retrospective_seconds"] += _int(retros.get("seconds"))
        out["buffer_entries"] += _int(cons.get("buffer_before"))
        out["consolidation_seconds"] += _int(cons.get("seconds"))
        out["concept_pages"] += _int(build.get("concept_pages"))
        out["build_seconds"] += _int(build.get("seconds"))
        answers = run_dir / "answers.jsonl"
        if answers.is_file():
            for line in answers.read_text().splitlines():
                if not line.strip():
                    continue
                a = json.loads(line)
                out["questions"] += 1
                out["ask_errors"] += "error" in a
                seconds = a.get("seconds")
                out["ask_seconds"] += seconds if isinstance(seconds, (int, float)) else 0
    out["accuracy"] = (record.get("overall") or {}).get("accuracy")
    overall = (probe or {}).get("overall") or {}
    out["capture_rate"] = overall.get("capture_rate")
    out["write_rate"] = overall.get("write_rate")
    out["stalled"] = out["retrospectives_done"] == 0 or out["concept_pages"] == 0
    return out


def stalled_summary(profile: str, error: str) -> dict:
    """The summary of a smoke run whose build stopped before any record was written."""
    return {"schema": 1, "profile": profile, "stalled": True, "error": error[-300:]}


def metrics(summary: dict) -> dict[str, float]:
    return {
        k: float(v)
        for k, v in summary.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool) and k != "schema"
    } | {"stalled": float(bool(summary.get("stalled")))}


def format_smoke(s: dict) -> str:
    if "error" in s:
        return f"smoke {s['profile']}: STALLED ({s['error']})"
    return (
        f"smoke {s['profile']}: retrospectives {s['retrospectives_done']}/"
        f"{s['retrospectives_wanted']}, buffer {s['buffer_entries']}, pages {s['concept_pages']}, "
        f"ask errors {s['ask_errors']}/{s['questions']}, accuracy {s['accuracy']}, "
        f"capture {s['capture_rate']}, write {s['write_rate']}, build {s['build_seconds']}s, "
        f"ask {round(s['ask_seconds'])}s" + ("  STALLED" if s["stalled"] else "")
    )
