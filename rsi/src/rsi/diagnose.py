"""`rsi diagnose`: label each wrong answer with where memory failed (`docs/vellum-rsi-plan.md` 3.1).

Labels come from what `vellum_eval` already measured per question with string matching
(`contains_answer` in convomem-arena), no LLM:

- `write_miss`: the answer is in no concept page after memory was built;
- `retrieval_miss`: it is in a page but not in the injected memory;
- `answer_miss`: it was injected (or the category has no answer string to look for and memory was
  injected) and the reply is still wrong;
- `over_injection`: an abstention question got a wrong (confident) answer while memory was injected;
- `no_memory`: a non-fact question was answered wrong with nothing injected;
- `error`: the question has no verdict (ask or judge error).

`failures.jsonl` (ids and labels only) goes next to `record.json`, and the record gains per-category
label counts under `failures`.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

from rsi.paths import safe_name
from rsi.runner import newest_run_dir

LABELS = (
    "write_miss",
    "retrieval_miss",
    "answer_miss",
    "over_injection",
    "no_memory",
    "error",
)


def label(row: dict) -> str | None:
    """The failure label for one `scores.jsonl` row, or None when the answer was right."""
    if "error" in row or row.get("right") is None:
        return "error"
    if row["right"]:
        return None
    injected = int(row.get("injected_count", 0)) > 0
    if row["category"] == "abstention":
        return "over_injection" if injected else "no_memory"
    if "answer_in_memory" in row:
        if not row["answer_in_memory"]:
            return "write_miss"
        if not row.get("answer_in_injection"):
            return "retrieval_miss"
        return "answer_miss"
    return "answer_miss" if injected else "no_memory"


def run_dirs(run_root: Path) -> list[tuple[str, int, Path]]:
    """(persona dir, seed, vellum_eval run dir) for each (persona, seed) folder under a record's
    folder.

    A folder can hold more than one vellum_eval run; the newest with a `summary.json` is the one
    the record read. Folders that aren't `<persona>-s<seed>` are skipped.
    """
    out = []
    root = run_root / "vellum-eval"
    if not root.is_dir():
        return out
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        persona, _, seed = folder.name.rpartition("-s")
        if not persona or not seed.isdigit():
            continue
        try:
            out.append((persona, int(seed), newest_run_dir(folder)))
        except RuntimeError:
            continue
    return out


def _runs(run_root: Path) -> list[tuple[str, int, Path]]:
    """(persona dir, seed, scores.jsonl) for each run that has scores."""
    return [
        (persona, seed, run_dir / "scores.jsonl")
        for persona, seed, run_dir in run_dirs(run_root)
        if (run_dir / "scores.jsonl").exists()
    ]


def diagnose(run_root: Path) -> dict[str, dict[str, int]]:
    """Write `failures.jsonl` and add `failures` to `record.json`; return the counts."""
    record_path = run_root / "record.json"
    record = json.loads(record_path.read_text())
    by_dir = {safe_name(p): p for p in record["personas"]}
    rows = []
    counts: dict[str, Counter] = defaultdict(Counter)
    for persona_dir, seed, scores in _runs(run_root):
        persona = by_dir.get(persona_dir, persona_dir)
        for line in scores.read_text().splitlines():
            s = json.loads(line)
            lab = label(s)
            if lab is None:
                continue
            counts[s["category"]][lab] += 1
            rows.append(
                {
                    "persona": persona,
                    "seed": seed,
                    "question_id": s["question_id"],
                    "category": s["category"],
                    "label": lab,
                }
            )
    (run_root / "failures.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    table = {cat: dict(sorted(c.items())) for cat, c in sorted(counts.items())}
    record["failures"] = table
    record_path.write_text(json.dumps(record, indent=1))
    return table


def format_failures(table: dict[str, dict[str, int]]) -> str:
    if not table:
        return "no wrong answers"
    lines = [f"{'category':<22} " + " ".join(f"{lab:>14}" for lab in LABELS)]
    for cat, c in table.items():
        lines.append(f"{cat:<22} " + " ".join(f"{c.get(lab, 0):>14}" for lab in LABELS))
    return "\n".join(lines)
