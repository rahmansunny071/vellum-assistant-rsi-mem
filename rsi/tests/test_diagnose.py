import json

import pytest

from rsi import cli
from rsi.diagnose import diagnose, label

ROWS = [
    # (row, expected label)
    ({"category": "user_facts", "right": True, "answer_in_memory": True}, None),
    (
        {"category": "user_facts", "right": False, "answer_in_memory": False, "injected_count": 3},
        "write_miss",
    ),
    (
        {
            "category": "changing_facts",
            "right": False,
            "answer_in_memory": True,
            "answer_in_injection": False,
            "injected_count": 2,
        },
        "retrieval_miss",
    ),
    (
        {
            "category": "changing_facts",
            "right": False,
            "answer_in_memory": True,
            "answer_in_injection": True,
            "injected_count": 2,
        },
        "answer_miss",
    ),
    ({"category": "abstention", "right": False, "injected_count": 4}, "over_injection"),
    ({"category": "abstention", "right": False, "injected_count": 0}, "no_memory"),
    ({"category": "preferences", "right": False, "injected_count": 1}, "answer_miss"),
    ({"category": "preferences", "right": False, "injected_count": 0}, "no_memory"),
    ({"category": "preferences", "error": "timeout"}, "error"),
    ({"category": "user_facts", "right": None, "judge_error": "bad"}, "error"),
]


@pytest.mark.parametrize("row,expected", ROWS)
def test_label(row, expected):
    assert label({"question_id": "q", **row}) == expected


def _run_root(tmp_path):
    root = tmp_path / "runs" / "r1"
    rows = [{"question_id": f"q{i}", "reply": "SECRET", **r} for i, (r, _) in enumerate(ROWS)]
    for folder, stamp in [("p_0.json-s0", "20261129-1"), ("p_0.json-s0", "20261129-0")]:
        d = root / "vellum-eval" / folder / stamp
        d.mkdir(parents=True)
        data = rows if stamp.endswith("1") else rows[:1] * 3  # older run is ignored
        (d / "scores.jsonl").write_text("".join(json.dumps(r) + "\n" for r in data))
        (d / "summary.json").write_text("{}")
    crashed = root / "vellum-eval" / "p_0.json-s0" / "20261129-2"
    crashed.mkdir()
    (crashed / "scores.jsonl").write_text(json.dumps({"question_id": "x", "category": "a"}) + "\n")
    (root / "vellum-eval" / "stray").mkdir()
    (root / "record.json").write_text(json.dumps({"schema": 1, "personas": ["p 0.json"]}))
    return root


def test_diagnose_writes_labels_and_counts(tmp_path):
    root = _run_root(tmp_path)
    table = diagnose(root)
    assert table["changing_facts"] == {"answer_miss": 1, "retrieval_miss": 1}
    assert table["abstention"] == {"no_memory": 1, "over_injection": 1}
    assert table["user_facts"] == {"error": 1, "write_miss": 1}
    lines = (root / "failures.jsonl").read_text().splitlines()
    assert len(lines) == 9
    first = json.loads(lines[0])
    assert first["persona"] == "p 0.json" and first["seed"] == 0
    assert "SECRET" not in (root / "failures.jsonl").read_text()
    assert json.loads((root / "record.json").read_text())["failures"] == table


def test_cli_diagnose_by_run_id(tmp_path, monkeypatch, capsys):
    _run_root(tmp_path)
    monkeypatch.setenv("RSI_HOME", str(tmp_path))
    assert cli.main(["diagnose", "r1"]) == 0
    assert "over_injection" in capsys.readouterr().out
    assert cli.main(["diagnose", "missing"]) == 2
