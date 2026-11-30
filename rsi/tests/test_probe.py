"""`rsi probe`: pooling convomem-arena's per-run probe files. Synthetic fixtures, no network.

The convomem-arena probe is stood in for by a tiny script (`RSI_VELLUM_PROBE`) that copies a
hand-written `fixture-probe.json` to `probe.json` in each run directory it is given.
"""

import json
import sys
from pathlib import Path

from rsi import cli, ledger
from rsi.diagnose import diagnose
from rsi.probe import probe

# (question id, category, in_buffer, in_pages, right)
QUESTIONS = [
    ("q1", "user_facts", True, True, True),
    ("q2", "user_facts", True, False, False),
    ("q3", "user_facts", False, False, False),
    ("q4", "user_facts", False, False, True),
    ("q5", "changing_facts", True, False, False),
]
FAKE_PROBE = """
import shutil, sys
from pathlib import Path
for d in sys.argv[1:]:
    src = Path(d) / "fixture-probe.json"
    if src.exists():
        shutil.copy(src, Path(d) / "probe.json")
"""


def _arena_probe(snapshot: bool) -> dict:
    if not snapshot:
        return {"schema": 1, "snapshot": None, "questions": []}
    return {
        "schema": 1,
        "snapshot": "p-s0-h4.vbundle",
        "counts": {"buffer_entries": 1, "archive_files": 1, "archive_entries": 4, "pages": 2},
        "questions": [
            {"question_id": q, "category": c, "in_buffer": b, "in_pages": p}
            for q, c, b, p, _ in QUESTIONS
        ],
    }


def _run_root(tmp_path: Path, unprobed: bool = True) -> Path:
    root = tmp_path / "runs" / "r1"
    runs = [("p_0.json-s0", True), ("p_0.json-s1", True)]
    for folder, snapshot in runs + ([("p_1.json-s0", False)] if unprobed else []):
        d = root / "vellum-eval" / folder / "20261130-1"
        d.mkdir(parents=True)
        rows = [
            {
                "question_id": q,
                "category": c,
                "right": right,
                "answer_in_memory": p,
                "answer_in_injection": p,
                "injected_count": 1,
                "reply": "SECRET reply",
            }
            for q, c, _, p, right in QUESTIONS
        ]
        (d / "scores.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        (d / "summary.json").write_text("{}")
        (d / "fixture-probe.json").write_text(json.dumps(_arena_probe(snapshot)))
        (d / "probe.json").write_text("stale")
    (root / "record.json").write_text(
        json.dumps(
            {
                "schema": 1,
                "run_id": "r1",
                "candidate": "baseline",
                "spec_hash": "abc",
                "split": "dev",
                "personas": ["p 0.json", "p 1.json"],
            }
        )
    )
    return root


def _command(tmp_path: Path) -> list[str]:
    script = tmp_path / "fake_probe.py"
    script.write_text(FAKE_PROBE)
    return [sys.executable, str(script)]


def test_probe_pools_flags_and_splits_losses(tmp_path):
    root = _run_root(tmp_path)
    summary = probe(root, command=_command(tmp_path))
    assert summary["counts"] == {"runs": 3, "probed": 2, "no_snapshot": 1, "failed": 0}
    uf = summary["categories"]["user_facts"]
    assert (uf["n"], uf["captured"], uf["written"]) == (8, 4, 2)
    assert uf["capture_rate"] == 0.5 and uf["write_rate"] == 0.25
    assert uf["never_captured"] == 4 and uf["lost_in_consolidation"] == 2
    assert uf["wrong_never_captured"] == 2 and uf["wrong_lost_in_consolidation"] == 2
    cf = summary["categories"]["changing_facts"]
    assert cf["lost_in_consolidation"] == 2 and cf["write_rate"] == 0.0
    assert summary["per_seed"]["1"]["user_facts"]["n"] == 4
    assert summary["sizes"] == {"buffer_entries": 2, "archive_entries": 8, "pages": 4}
    assert json.loads((root / "probe.json").read_text()) == summary


def test_wrong_answer_losses_match_diagnose_write_misses(tmp_path):
    root = _run_root(tmp_path, unprobed=False)
    overall = probe(root, command=_command(tmp_path))["overall"]
    write_misses = sum(c.get("write_miss", 0) for c in diagnose(root).values())
    lost = overall["wrong_never_captured"] + overall["wrong_lost_in_consolidation"]
    assert lost == write_misses == 6


def test_probe_json_holds_counts_only(tmp_path):
    root = _run_root(tmp_path)
    probe(root, command=_command(tmp_path))
    text = (root / "probe.json").read_text()
    assert "SECRET" not in text
    for q, *_ in QUESTIONS:
        assert f'"{q}"' not in text


def test_missing_arena_probe_is_a_clear_error(tmp_path):
    root = _run_root(tmp_path)
    try:
        probe(root, command=[sys.executable, "-c", "import sys; sys.exit('no module probe')"])
    except RuntimeError as err:
        assert "wrote nothing" in str(err) and "no module probe" in str(err)
    else:
        raise AssertionError("expected RuntimeError")
    # The stale per-run files were removed, not read.
    assert not list(root.glob("vellum-eval/*/*/probe.json"))


def test_cli_probe_writes_the_ledger(tmp_path, monkeypatch, capsys):
    _run_root(tmp_path)
    monkeypatch.setenv("RSI_HOME", str(tmp_path))
    monkeypatch.setenv("RSI_VELLUM_PROBE", " ".join(_command(tmp_path)))
    assert cli.main(["probe", "r1"]) == 0
    out = capsys.readouterr().out
    assert "capture_rate" in out and "no snapshot 1" in out
    entry = ledger.latest(tmp_path)["r1-probe"]
    assert entry["kind"] == "probe" and entry["mlflow"] == "pending"
    assert entry["params"]["record"] == "r1"
    assert entry["metrics"]["user_facts_capture_rate"] == 0.5
    assert entry["metrics"]["user_facts_write_rate_s0"] == 0.25
    assert cli.main(["probe", "missing"]) == 2
