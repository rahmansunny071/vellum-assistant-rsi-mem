"""Spec v2's judge card: hashing, the calibration set and check, and re-grading saved answers.

A fake grader stands in for convomem-arena's `vellum_eval.grade`; no judge or network is called.
"""

import dataclasses
import hashlib
import json
from pathlib import Path

import pytest

from rsi import cli, judge, ledger
from rsi.gate import CompareError, compare
from rsi.record import build_record
from rsi.spec import Spec, load_spec

REPO_SPEC = Path(__file__).resolve().parents[1] / "eval" / "spec.toml"
CARD = """
schema = 1
model = "claude-opus-5-5"
route = "rsi judge-serve"
base_url = "http://127.0.0.1:8765/v1"
claude_code_version = ""
effort = "low"
thinking = false
[prompts]
DEFAULT_PROMPT = "abc"
[calibration]
items = 6
agreement_min = 0.95
sha256 = ""
"""


def v2_spec(tmp_path: Path, card: str = CARD, sha: str = "") -> Spec:
    text = REPO_SPEC.read_text()
    (tmp_path / "spec.toml").write_text(text)
    (tmp_path / "judge-card.toml").write_text(card.replace('sha256 = ""', f'sha256 = "{sha}"'))
    return load_spec(tmp_path / "spec.toml")


def test_repo_spec_v2_reads_the_card():
    spec = load_spec(REPO_SPEC)
    assert spec.judge_model == "claude-opus-5-5"
    assert spec.judge_base_url == "http://127.0.0.1:8765/v1"
    assert spec.judge_card["calibration"]["items"] == 40
    assert spec.personas == 6 and spec.per_category == 3 and spec.seeds == [0, 1, 2]
    assert set(spec.categories) == {"user_facts", "changing_facts", "preferences", "abstention"}


def test_any_card_field_changes_the_spec_hash(tmp_path):
    base = v2_spec(tmp_path)
    for old, new in [
        ('effort = "low"', 'effort = "high"'),
        ('DEFAULT_PROMPT = "abc"', 'DEFAULT_PROMPT = "abd"'),
        ("agreement_min = 0.95", "agreement_min = 0.9"),
        ('claude_code_version = ""', 'claude_code_version = "2.1.0"'),
    ]:
        other = tmp_path / old.split()[0]
        other.mkdir()
        assert v2_spec(other, CARD.replace(old, new)).hash() != base.hash()
    # Formatting of the card doesn't matter.
    same = tmp_path / "same"
    same.mkdir()
    assert v2_spec(same, "# note\n" + CARD).hash() == base.hash()


def test_v1_spec_hash_is_unchanged(repo):
    spec = load_spec(repo / "rsi/eval/spec.toml")
    data = dataclasses.asdict(spec)
    del data["judge_card"], data["judge_card_hash"]
    old = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]
    assert spec.hash() == old
    assert judge.check(spec) is None


def test_compare_refuses_records_from_different_cards(tmp_path):
    a = v2_spec(tmp_path)
    (tmp_path / "b").mkdir()
    b = v2_spec(tmp_path / "b", CARD.replace('effort = "low"', 'effort = "max"'))
    items = [{"question_id": "q", "category": "user_facts", "right": True}]
    runs = [{"persona": "p", "seed": 0, "items": items, "summary": {}}]
    kw = {"parent": None, "git_sha": "0", "wall_seconds": 1}
    ra = build_record(a, runs, candidate="a", run_id="a", **kw)
    rb = build_record(b, runs, candidate="b", run_id="b", **kw)
    with pytest.raises(CompareError, match="spec hashes differ"):
        compare(ra, rb, "user_facts")
    assert ra["spec"]["judge_card_hash"] == a.judge_card_hash


# ------------------------------------------------------------------ saved runs


QUESTIONS = [
    (f"{cat}-{i}", cat) for cat in ("user_facts", "abstention", "preferences") for i in range(3)
]


def make_record(home: Path, run_id: str, split: str = "dev") -> Path:
    root = home / "runs" / run_id
    for seed in (0, 1):
        d = root / "vellum-eval" / f"p_0.json-s{seed}" / "20261130-1"
        d.mkdir(parents=True)
        plan = {
            "questions": [
                {
                    "id": q,
                    "category": c,
                    "evidence_count": 1,
                    "question": f"question {q}",
                    "answer": f"answer {q}",
                    "evidence_messages": [f"evidence {q}"],
                }
                for q, c in QUESTIONS
            ]
        }
        (d / "plan.json").write_text(json.dumps(plan))
        answers = [{"question_id": q, "reply": f"reply {q}"} for q, _ in QUESTIONS[:-1]]
        answers.append({"question_id": QUESTIONS[-1][0], "error": "timeout"})
        (d / "answers.jsonl").write_text("".join(json.dumps(a) + "\n" for a in answers))
        scores = [
            {"question_id": q, "category": c, "right": i % 2 == 0, "judge_error": None}
            for i, (q, c) in enumerate(QUESTIONS[:-1])
        ]
        scores.append({"question_id": QUESTIONS[-1][0], "category": "preferences", "error": "t"})
        (d / "scores.jsonl").write_text("".join(json.dumps(s) + "\n" for s in scores))
        (d / "summary.json").write_text("{}")
    (root / "record.json").write_text(
        json.dumps({"run_id": run_id, "split": split, "spec_hash": "v1"})
    )
    return root


class FakeGrade:
    """Grades by a rule on the item id; records the URLs and items it saw."""

    def __init__(self, rule=lambda it: "user_facts" in it["id"]):
        self.rule = rule
        self.calls: list[tuple[str, int]] = []

    def __call__(self, items, model, base_url):
        assert model == "claude-opus-5-5"
        self.calls.append((base_url, len(items)))
        return [{"id": it["id"], "right": self.rule(it)} for it in items]


def test_calibrate_spreads_items_and_freezes_verdicts(tmp_path):
    home = tmp_path / "home"
    spec = v2_spec(tmp_path)
    root = make_record(home, "r1")
    grade = FakeGrade()
    result = judge.calibrate(spec, [root], grade=grade, home=home)
    assert result["items"] == 6
    assert result["categories"] == {"abstention": 2, "preferences": 2, "user_facts": 2}
    path = judge.calibration_path(home)
    assert result["sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    assert all(set(it) >= {"id", "verdict", "question", "response"} for it in lines)
    assert all(it["verdict"] == ("user_facts" in it["id"]) for it in lines)
    with pytest.raises(judge.CalibrationError, match="frozen"):
        judge.calibrate(spec, [root], grade=grade, home=home)
    with pytest.raises(judge.CalibrationError, match="test record"):
        judge.calibrate(
            spec, [make_record(home, "t1", split="test")], grade=grade, home=home, force=True
        )


def calibrated(tmp_path: Path) -> tuple[Spec, Path]:
    home = tmp_path / "home"
    spec = v2_spec(tmp_path)
    result = judge.calibrate(spec, [make_record(home, "r1")], grade=FakeGrade(), home=home)
    (tmp_path / "cal").mkdir()
    return v2_spec(tmp_path / "cal", sha=result["sha256"]), home


def test_check_passes_at_or_above_the_bar_and_uses_the_uncached_route(tmp_path):
    spec, home = calibrated(tmp_path)
    grade = FakeGrade()
    assert judge.check(spec, grade=grade, home=home) == 1.0
    assert grade.calls == [("http://127.0.0.1:8765/nocache/v1", 6)]


def test_check_stops_below_the_bar(tmp_path):
    spec, home = calibrated(tmp_path)
    flipped = {"n": 0}

    def one_flip(it):
        flipped["n"] += 1
        right = "user_facts" in it["id"]
        return (not right) if flipped["n"] == 1 else right

    with pytest.raises(judge.CalibrationError, match="below 0.95"):
        judge.check(spec, grade=FakeGrade(one_flip), home=home)  # 5/6 = 0.83


def test_check_blames_missing_verdicts_not_drift(tmp_path):
    spec, home = calibrated(tmp_path)
    with pytest.raises(judge.CalibrationError, match="judge-serve"):
        judge.check(spec, grade=FakeGrade(lambda it: None), home=home)


def test_optimizers_run_the_calibration_check(repo, monkeypatch, tmp_path):
    seen = []

    def fake_check(spec):
        seen.append(spec.hash())
        raise judge.CalibrationError("not calibrated")

    monkeypatch.setattr(cli.judge_mod, "check_once", fake_check)
    monkeypatch.setattr(cli, "check_frozen", lambda repo: None)
    spec_path = str(repo / "rsi/eval/spec.toml")
    common = ["--spec", spec_path, "--source", str(tmp_path), "--instance", "x"]
    assert cli.main(["optimize", *common, "--budget", "1"]) == 2
    assert len(seen) == 1


def test_check_refuses_an_uncalibrated_card_or_an_edited_set(tmp_path):
    spec = v2_spec(tmp_path)
    with pytest.raises(judge.CalibrationError, match="not calibrated"):
        judge.check(spec, grade=FakeGrade())
    (tmp_path / "x").mkdir()
    spec, home = calibrated(tmp_path / "x")
    path = judge.calibration_path(home)
    path.write_text(path.read_text().replace("true", "false", 1))
    with pytest.raises(judge.CalibrationError, match="doesn't match"):
        judge.check(spec, grade=FakeGrade(), home=home)


def test_evaluate_stops_before_running_when_calibration_fails(repo, fake_runner_cls, tmp_path):
    spec = load_spec(repo / "rsi/eval/spec.toml")
    runner = fake_runner_cls(["p0", "p1"], lambda p, s, q: True)

    def failing(spec):
        raise judge.CalibrationError("drifted")

    with pytest.raises(judge.CalibrationError):
        cli.evaluate(spec, runner, repo=repo, home=tmp_path, calibrate=failing)
    assert runner.calls == []
    path = cli.evaluate(spec, runner, repo=repo, home=tmp_path, calibrate=lambda s: 0.975)
    assert json.loads(path.read_text())["judge_calibration"] == 0.975


def test_regrade_writes_tagged_scores_and_keeps_the_originals(tmp_path):
    home = tmp_path / "home"
    spec = v2_spec(tmp_path)
    root = make_record(home, "m4")
    run = root / "vellum-eval" / "p_0.json-s0" / "20261130-1"
    original = (run / "scores.jsonl").read_text()
    summary = judge.regrade(root, spec, grade=FakeGrade(lambda it: True))
    tag = spec.judge_card_hash
    assert (run / "scores.jsonl").read_text() == original
    new = [json.loads(x) for x in (run / f"scores.{tag}.jsonl").read_text().splitlines()]
    assert all(r["judge_card_hash"] == tag for r in new)
    assert [r["right"] for r in new] == [True] * 8 + [None]  # the errored answer has no verdict
    uf = summary["categories"]["user_facts"]
    assert uf["n"] == 6 and uf["new_accuracy"] == 1.0 and uf["old_accuracy"] == round(4 / 6, 4)
    prefs = summary["categories"]["preferences"]
    assert prefs["ask_errors"] == 2 and prefs["n"] == 4 and prefs["new_errors"] == 0
    assert prefs["both_judged"] == 4 and prefs["agreement"] == 0.5
    text = (root / f"regrade-{tag}.json").read_text()
    assert "reply" not in text and "answer " not in text


def test_cli_regrade_logs_to_the_ledger(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("RSI_HOME", str(home))
    spec_path = tmp_path / "spec.toml"
    v2_spec(tmp_path)
    make_record(home, "m4")
    monkeypatch.setattr(judge, "subprocess_grade", FakeGrade(lambda it: True))
    assert cli.main(["judge", "regrade", "m4", "--spec", str(spec_path)]) == 0
    entries = [e for k, e in ledger.latest(home).items() if k.startswith("m4-regrade-")]
    assert entries and entries[0]["kind"] == "regrade"
    assert "user_facts_agreement" in entries[0]["metrics"]


def _unjudged_build(home: Path) -> Path:
    """A build where two answered questions got a judge error and one was never answered."""
    root = make_record(home, "fill")
    run = root / "vellum-eval" / "p_0.json-s0" / "20261130-1"
    rows = [json.loads(x) for x in (run / "scores.jsonl").read_text().splitlines()]
    for r in rows[:2]:
        r["right"] = None
        r["judge_error"] = "HTTPError: HTTP Error 502: Bad Gateway"
    (run / "scores.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return run


def test_fill_judges_only_the_missing_verdicts_and_keeps_the_original(tmp_path):
    spec = v2_spec(tmp_path)
    run = _unjudged_build(tmp_path / "home")
    original = (run / "scores.jsonl").read_text()
    grade = FakeGrade(lambda it: True)
    result = judge.fill_judge_errors(run, spec, grade=grade)
    assert result == {"missing": 2, "filled": 2, "transient": 0}
    assert grade.calls == [("http://127.0.0.1:8765/v1", 2)]
    rows = [json.loads(x) for x in (run / "scores.jsonl").read_text().splitlines()]
    assert [r.get("right") for r in rows[:2]] == [True, True]
    assert all("judge_error" not in r for r in rows[:2])
    assert rows[-1]["error"] == "t" and "right" not in rows[-1]  # never answered: left alone
    assert (run / "scores.pre-fill.jsonl").read_text() == original
    # Nothing left to fill: no judge call, and the backup still holds the first scores.
    assert judge.fill_judge_errors(run, spec, grade=grade)["missing"] == 0
    assert len(grade.calls) == 1
    assert (run / "scores.pre-fill.jsonl").read_text() == original


def test_fill_counts_only_transient_judge_failures(tmp_path):
    spec = v2_spec(tmp_path)
    run = _unjudged_build(tmp_path / "home")
    # convomem-arena's grader reports the exception class name only.
    errors = iter(["HTTPError", "JSONDecodeError"])

    def grade(items, model, base_url):
        return [{"id": it["id"], "right": None, "error": next(errors)} for it in items]

    assert judge.fill_judge_errors(run, spec, grade=grade) == {
        "missing": 2,
        "filled": 0,
        "transient": 1,
    }


def test_transient_judge_errors_match_both_error_shapes():
    for text in [
        "HTTPError",
        "HTTPError: HTTP Error 502: Bad Gateway",
        "URLError",
        "TimeoutError",
        "RemoteDisconnected",
        "ConnectionRefusedError",
    ]:
        assert judge.TRANSIENT_JUDGE_ERROR.search(text), text
    assert not judge.TRANSIENT_JUDGE_ERROR.search("JSONDecodeError")


def test_fill_leaves_a_v1_spec_alone(repo, tmp_path):
    from rsi.spec import load_spec

    run = _unjudged_build(tmp_path / "home")
    spec = load_spec(repo / "rsi/eval/spec.toml")
    assert judge.fill_judge_errors(run, spec, grade=FakeGrade())["missing"] == 0
