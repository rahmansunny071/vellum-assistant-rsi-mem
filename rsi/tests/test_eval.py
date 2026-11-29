import json

import pytest

from rsi.cli import FrozenEvaluatorError, evaluate, format_record
from rsi.record import RecordError, accuracy_table, load_record
from rsi.spec import SpecError, load_spec


def _spec(repo):
    return load_spec(repo / "rsi/eval/spec.toml")


def test_eval_writes_record(repo, tmp_path, fake_runner_cls):
    runner = fake_runner_cls(["p2", "p1", "p0"], lambda p, s, q: q.endswith("-0"))
    path = evaluate(_spec(repo), runner, repo=repo, run_id="r1", home=tmp_path / "home")
    assert path == tmp_path / "home" / "runs" / "r1" / "record.json"
    rec = load_record(path)
    # First two personas in sorted order, every seed.
    assert sorted(runner.calls) == [("p0", 0), ("p0", 1), ("p1", 0), ("p1", 1)]
    assert rec["personas"] == ["p0", "p1"]
    assert rec["candidate"] == "baseline"
    assert rec["spec_hash"] == _spec(repo).hash()
    assert len(rec["git_sha"]) == 40
    assert rec["categories"]["changing_facts"] == {
        "n": 8,
        "right": 4,
        "errors": 0,
        "accuracy": 0.5,
    }
    assert rec["overall"]["accuracy"] == 0.5
    assert set(rec["per_seed"]) == {"0", "1"}
    assert "run r1" in format_record(rec)


def test_record_holds_no_text(repo, tmp_path, fake_runner_cls):
    runner = fake_runner_cls(["p0", "p1"], lambda p, s, q: True)
    path = evaluate(_spec(repo), runner, repo=repo, run_id="r", home=tmp_path)
    assert "SECRET" not in path.read_text()
    item = load_record(path)["items"][0]
    assert set(item) <= {
        "persona",
        "seed",
        "question_id",
        "category",
        "right",
        "answer_in_memory",
        "answer_in_injection",
        "error",
    }


def test_errors_count_as_wrong(repo, tmp_path, fake_runner_cls):
    runner = fake_runner_cls(["p0", "p1"], lambda p, s, q: "error" if q.endswith("-0") else True)
    rec = load_record(evaluate(_spec(repo), runner, repo=repo, run_id="r", home=tmp_path))
    row = rec["categories"]["abstention"]
    assert row == {"n": 8, "right": 4, "errors": 4, "accuracy": 0.5}


def test_refuses_dirty_evaluator(repo, tmp_path, fake_runner_cls):
    (repo / "rsi/eval/spec.toml").write_text(
        (repo / "rsi/eval/spec.toml").read_text() + "\n# edit\n"
    )
    runner = fake_runner_cls(["p0", "p1"], lambda p, s, q: True)
    with pytest.raises(FrozenEvaluatorError):
        evaluate(_spec(repo), runner, repo=repo, home=tmp_path)
    assert runner.calls == []


def test_refuses_untracked_file_in_evaluator(repo, tmp_path, fake_runner_cls):
    (repo / "rsi/eval/extra.toml").write_text("x = 1\n")
    with pytest.raises(FrozenEvaluatorError):
        evaluate(_spec(repo), fake_runner_cls(["p0", "p1"], lambda *a: True), repo=repo)


def test_refuses_version_mismatch(repo, tmp_path, fake_runner_cls):
    runner = fake_runner_cls(["p0", "p1"], lambda *a: True, version="9.9.9")
    with pytest.raises(RecordError):
        evaluate(_spec(repo), runner, repo=repo, home=tmp_path)


def test_too_few_personas(repo, tmp_path, fake_runner_cls):
    with pytest.raises(SpecError):
        evaluate(_spec(repo), fake_runner_cls(["p0"], lambda *a: True), repo=repo, home=tmp_path)


def test_seed_subset_and_unknown_seed(repo, tmp_path, fake_runner_cls):
    runner = fake_runner_cls(["p0", "p1"], lambda *a: True)
    rec = load_record(
        evaluate(_spec(repo), runner, repo=repo, seeds=[1], run_id="r", home=tmp_path)
    )
    assert rec["seeds"] == [1]
    with pytest.raises(SpecError):
        evaluate(_spec(repo), runner, repo=repo, seeds=[7], home=tmp_path)


def test_accuracy_table_empty():
    assert accuracy_table([]) == {}


def test_unknown_schema(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"schema": 99}))
    with pytest.raises(RecordError):
        load_record(p)


def test_refuses_dirty_scoring_code(tmp_path, fake_runner_cls):
    import subprocess

    from rsi import cli

    root = tmp_path / "r"
    (root / "rsi/eval").mkdir(parents=True)
    (root / "rsi/src/rsi").mkdir(parents=True)
    (root / "rsi/src/rsi/record.py").write_text("x = 1\n")
    for args in (["init", "-q"], ["add", "."], ["commit", "-qm", "i"]):
        subprocess.run(
            ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            check=True,
        )
    cli.check_frozen(root)
    (root / "rsi/src/rsi/record.py").write_text("x = 2\n")
    with pytest.raises(FrozenEvaluatorError):
        cli.check_frozen(root)
