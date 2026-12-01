"""`rsi judge calibrate | check | regrade`: keep the frozen judge card honest.

All grading goes through convomem-arena's `python -m convomem_arena.vellum_eval.grade` (or the
command in `RSI_VELLUM_GRADE`), so the official prompts and the verdict parser stay in one place;
the judge is the card's model at the card's `base_url` (`rsi judge-serve`).

- **calibrate**: picks `items` (40) fixed (question, answer, reply) items from the saved answers of
  dev runs, spread over the spec's categories, grades them once and freezes the verdicts in
  `~/.vellum-rsi/judge/calibration.jsonl` (synthetic ConvoMem text, never committed). It prints the
  file's sha256 and the `claude --version` to commit in the card.
- **check**: re-grades the set with the verdict cache bypassed (`/nocache/v1` on the judge server)
  and stops below the card's `agreement_min`. `rsi eval` runs it first, once per process.
- **regrade**: re-judges a record's saved `answers.jsonl` with the card, without rebuilding memory.
  It writes `scores.<card hash>.jsonl` next to each run's `scores.jsonl` (left untouched) and
  `regrade-<card hash>.json` next to `record.json`: per category the old and new accuracy over the
  answered questions, and how often the two judges agreed where both gave a verdict (counts and
  rates only; unanswered questions are counted as `ask_errors`).
- **fill**: `rsi eval` re-judges, in place, the answered questions of a build that got no verdict
  (`fill_judge_errors`), so a judge outage doesn't count as wrong answers. The first fill keeps
  the original scores as `scores.pre-fill.jsonl`.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import shlex
import subprocess
import sys
import tempfile
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

from rsi import paths
from rsi.diagnose import run_dirs
from rsi.spec import Spec

Grade = Callable[[list[dict], str, str], list[dict]]
"""(items, judge model, judge base URL) -> one `{"id", "right"}` per item, in order."""


class CalibrationError(RuntimeError):
    pass


def calibration_path(home: Path | None = None) -> Path:
    return (home or paths.rsi_home()) / "judge" / "calibration.jsonl"


def grade_command() -> list[str]:
    env = os.environ.get("RSI_VELLUM_GRADE")
    if env:
        return shlex.split(env)
    return [sys.executable, "-m", "convomem_arena.vellum_eval.grade"]


def subprocess_grade(items: list[dict], model: str, base_url: str) -> list[dict]:
    """Grade with convomem-arena in a subprocess; item files stay in a private temp dir."""
    with tempfile.TemporaryDirectory(prefix="rsi-grade-") as tmp:
        src, out = Path(tmp) / "items.jsonl", Path(tmp) / "verdicts.jsonl"
        src.write_text("".join(json.dumps(it) + "\n" for it in items))
        cmd = [*grade_command(), "--items", str(src), "--out", str(out)]
        cmd += ["--judge-model", model, "--judge-base-url", base_url, "--workers", "2"]
        subprocess.run(cmd, check=True)
        rows = [json.loads(line) for line in out.read_text().splitlines() if line.strip()]
    if [r["id"] for r in rows] != [it["id"] for it in items]:
        raise CalibrationError("the grader returned verdicts out of order or incomplete")
    return rows


def nocache_url(base_url: str) -> str:
    """The judge server's cache-bypassing route: `.../v1` -> `.../nocache/v1`."""
    base = base_url.rstrip("/")
    if not base.endswith("/v1"):
        raise CalibrationError(f"judge base_url must end in /v1, got {base_url}")
    return base[: -len("/v1")] + "/nocache/v1"


def run_items(run_dir: Path) -> list[dict]:
    """Gradable items of one vellum_eval run: every answered question with its saved reply."""
    plan = json.loads((run_dir / "plan.json").read_text())
    by_id = {q["id"]: q for q in plan["questions"]}
    items = []
    answers = run_dir / "answers.jsonl"
    if not answers.is_file():
        return items
    for line in answers.read_text().splitlines():
        if not line.strip():
            continue
        a = json.loads(line)
        q = by_id.get(a.get("question_id"))
        if q is None or "error" in a or "reply" not in a:
            continue
        items.append(
            {
                "id": f"{run_dir.parent.name}/{q['id']}",
                "question_id": q["id"],
                "category": q["category"],
                "evidence_count": q["evidence_count"],
                "question": q["question"],
                "answer": q["answer"],
                "response": a["reply"],
                "evidence_messages": q["evidence_messages"],
            }
        )
    return items


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _check_card(spec: Spec) -> dict:
    if not spec.judge_card:
        raise CalibrationError("the spec has no judge card (spec v1)")
    return spec.judge_card


def calibrate(
    spec: Spec,
    run_roots: list[Path],
    *,
    grade: Grade | None = None,
    seed: int = 0,
    home: Path | None = None,
    force: bool = False,
) -> dict:
    """Pick, grade and freeze the calibration set; return its sha256 and counts."""
    grade = grade or subprocess_grade
    card = _check_card(spec)
    want = int(card["calibration"]["items"])
    path = calibration_path(home)
    if path.exists() and not force:
        raise CalibrationError(f"{path} exists; the set is frozen (pass --force to replace it)")
    pool: dict[str, list[dict]] = defaultdict(list)
    for root in run_roots:
        record = json.loads((root / "record.json").read_text())
        if record.get("split") != "dev":
            raise CalibrationError(f"{root.name} is a {record.get('split')} record; use dev runs")
        for _, _, run_dir in run_dirs(root):
            for it in run_items(run_dir):
                if it["category"] in spec.categories:
                    pool[it["category"]].append({**it, "id": f"{root.name}/{it['id']}"})
    rng = random.Random(seed)
    for items in pool.values():
        items.sort(key=lambda it: it["id"])
        rng.shuffle(items)
    # Round-robin over categories, so the set spreads evenly; verdict-less items are replaced.
    chosen: list[dict] = []
    cursor = {c: 0 for c in pool}
    while len(chosen) < want and any(cursor[c] < len(pool[c]) for c in pool):
        batch = []
        for cat in sorted(pool):
            if len(chosen) + len(batch) >= want:
                break
            if cursor[cat] < len(pool[cat]):
                batch.append(pool[cat][cursor[cat]])
                cursor[cat] += 1
        verdicts = grade(batch, spec.judge_model, spec.judge_base_url)
        chosen += [
            {**it, "verdict": v["right"]}
            for it, v in zip(batch, verdicts, strict=True)
            if v["right"] is not None
        ]
    if len(chosen) < want:
        raise CalibrationError(f"only {len(chosen)} gradable items in those runs, need {want}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(it, sort_keys=True) + "\n" for it in chosen))
    by_cat: dict[str, int] = defaultdict(int)
    for it in chosen:
        by_cat[it["category"]] += 1
    return {
        "path": str(path),
        "sha256": _sha256(path),
        "items": len(chosen),
        "right": sum(bool(it["verdict"]) for it in chosen),
        "categories": dict(sorted(by_cat.items())),
    }


def check(spec: Spec, *, grade: Grade | None = None, home: Path | None = None) -> float | None:
    """Re-grade the calibration set uncached; the agreement, or CalibrationError below the bar.

    None for a v1 spec (no card)."""
    grade = grade or subprocess_grade
    if not spec.judge_card:
        return None
    cal = spec.judge_card["calibration"]
    if not cal.get("sha256"):
        raise CalibrationError(
            "the judge card is not calibrated yet: run `rsi judge calibrate` and commit the "
            "printed sha256 and Claude Code version in rsi/eval/judge-card.toml"
        )
    path = calibration_path(home)
    if not path.is_file():
        raise CalibrationError(f"no calibration set at {path}")
    if _sha256(path) != cal["sha256"]:
        raise CalibrationError(f"{path} doesn't match the card's calibration sha256")
    items = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    if not items:
        raise CalibrationError(f"{path} is empty")
    frozen = [it.pop("verdict") for it in items]
    rows = grade(items, spec.judge_model, nocache_url(spec.judge_base_url))
    failed = sum(r["right"] is None for r in rows)
    if failed:
        raise CalibrationError(
            f"the judge returned no verdict for {failed} of {len(rows)} calibration items "
            "(is `rsi judge-serve` running?); not scoring"
        )
    agreement = sum(r["right"] == v for r, v in zip(rows, frozen, strict=True)) / len(items)
    if agreement < float(cal["agreement_min"]):
        raise CalibrationError(
            f"judge calibration agreement {agreement:.3f} is below {cal['agreement_min']}: the "
            "judge drifted from its card; not scoring"
        )
    return agreement


_checked: dict[str, float | None] = {}


def check_once(spec: Spec, **kw) -> float | None:
    """`check`, at most once per card per process: `rsi eval`, and `rsi gepa` and `rsi optimize`
    before their first evaluation."""
    key = spec.judge_card_hash
    if key not in _checked:
        _checked[key] = check(spec, **kw)
    return _checked[key]


def regrade(run_root: Path, spec: Spec, *, grade: Grade | None = None) -> dict:
    """Re-judge a record's saved answers with the card; write tagged scores and a summary."""
    grade = grade or subprocess_grade
    _check_card(spec)
    tag = spec.judge_card_hash
    table: dict[str, dict[str, int]] = defaultdict(
        lambda: {
            "n": 0,
            "ask_errors": 0,
            "old_right": 0,
            "new_right": 0,
            "old_errors": 0,
            "new_errors": 0,
            "both_judged": 0,
            "agree": 0,
        }
    )
    runs = run_dirs(run_root)
    if not runs:
        raise CalibrationError(f"no vellum_eval runs under {run_root / 'vellum-eval'}")
    for _, _, run_dir in runs:
        items = run_items(run_dir)
        verdicts = {
            it["question_id"]: v
            for it, v in zip(
                items, grade(items, spec.judge_model, spec.judge_base_url), strict=True
            )
        }
        rows = []
        for line in (run_dir / "scores.jsonl").read_text().splitlines():
            if not line.strip():
                continue
            old = json.loads(line)
            new = {k: v for k, v in old.items() if k != "judge_error"}
            new["judge_card_hash"] = tag
            v = verdicts.get(old["question_id"])
            new["right"] = v["right"] if v else None
            if v and v.get("error"):
                new["judge_error"] = v["error"]
            rows.append(new)
            t = table[old["category"]]
            if "error" in old:  # never answered: neither judge saw it
                t["ask_errors"] += 1
                continue
            t["n"] += 1
            o, nw = old.get("right"), new["right"]
            t["old_right"] += o is True
            t["new_right"] += nw is True
            t["old_errors"] += o is None
            t["new_errors"] += nw is None
            if o is not None and nw is not None:
                t["both_judged"] += 1
                t["agree"] += o == nw
        (run_dir / f"scores.{tag}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def rates(t: dict[str, int]) -> dict:
        n = t["n"]
        return {
            **t,
            "old_accuracy": round(t["old_right"] / n, 4) if n else None,
            "new_accuracy": round(t["new_right"] / n, 4) if n else None,
            "agreement": round(t["agree"] / t["both_judged"], 4) if t["both_judged"] else None,
        }

    total: dict[str, int] = defaultdict(int)
    for t in table.values():
        for k, v in t.items():
            total[k] += v
    summary = {
        "schema": 1,
        "judge_card_hash": tag,
        "judge_model": spec.judge_model,
        "runs": len(runs),
        "categories": {c: rates(t) for c, t in sorted(table.items())},
        "overall": rates(dict(total)) if total else {},
    }
    (run_root / f"regrade-{tag}.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    return summary


# Judge failures that pass with time: the judge server down or refused, or a model usage limit.
# convomem-arena's grader reports only the exception class name ("HTTPError"); `rsi eval`'s own
# scores keep the message ("HTTPError: HTTP Error 502: Bad Gateway").
TRANSIENT_JUDGE_ERROR = re.compile(
    r"HTTPError|URLError|TimeoutError|timed out|RemoteDisconnected|IncompleteRead|"
    r"Connection\w*Error|usage limit|rate limit",
    re.IGNORECASE,
)


def _unjudged(row: dict) -> bool:
    return "error" not in row and row.get("right") is None


def fill_judge_errors(run_dir: Path, spec: Spec, *, grade: Grade | None = None) -> dict:
    """Re-judge the answered questions of one build that have no verdict; rewrite its scores.

    Returns `{"missing", "filled", "transient"}`: questions without a verdict before, verdicts
    filled, and those still failing with a transient judge error. A v1 spec (no card) is left
    as is."""
    scores = run_dir / "scores.jsonl"
    if not spec.judge_card or not scores.is_file():
        return {"missing": 0, "filled": 0, "transient": 0}
    rows = [json.loads(line) for line in scores.read_text().splitlines() if line.strip()]
    missing = {r["question_id"] for r in rows if _unjudged(r)}
    if not missing:
        return {"missing": 0, "filled": 0, "transient": 0}
    grade = grade or subprocess_grade
    items = [it for it in run_items(run_dir) if it["question_id"] in missing]
    if not items:
        return {"missing": len(missing), "filled": 0, "transient": 0}
    verdicts = {
        it["question_id"]: v
        for it, v in zip(items, grade(items, spec.judge_model, spec.judge_base_url), strict=True)
    }
    filled = transient = 0
    for row in rows:
        v = verdicts.get(row["question_id"])
        if not _unjudged(row) or v is None:
            continue
        if v["right"] is not None:
            row["right"] = v["right"]
            row.pop("judge_error", None)
            filled += 1
        else:
            row["judge_error"] = v.get("error") or row.get("judge_error")
            transient += bool(TRANSIENT_JUDGE_ERROR.search(str(row["judge_error"] or "")))
    backup = run_dir / "scores.pre-fill.jsonl"
    if not backup.exists():
        backup.write_text(scores.read_text())
    tmp = scores.with_name("scores.jsonl.tmp")
    tmp.write_text("".join(json.dumps(r) + "\n" for r in rows))
    os.replace(tmp, scores)
    return {"missing": len(missing), "filled": filled, "transient": transient}
