"""Retrieval-config search: bounds, candidates, random search and GEPA with fakes."""

import json
import random
from pathlib import Path

import pytest

from rsi import retrieval_opt as ro
from rsi.candidate import load_candidate
from rsi.gepa_opt import GepaError, Task, TaskResult

TASKS = [Task("p0.json", 0), Task("p1.json", 0)]


def fake_eval(calls):
    """Scores a config by its needle lane: bigger is better, up to 150."""

    def run(folder: Path, task: Task) -> TaskResult:
        calls.append((folder.name, task.key))
        cand = load_candidate(folder)
        needle = cand.config["memory.v3.needleK"]
        return TaskResult(min(needle, 150) / 150, f"[user_facts, retrieval_miss] ({task.key})")

    return run


def test_parse_config_checks_space():
    cfg = ro.parse_config(ro.canonical(ro.default_config()))
    assert cfg == ro.default_config()
    assert ro.parse_config('```json\n{"memory.v3.needleK": 5}\n```')["memory.v3.needleK"] == 5
    for bad, msg in [
        ('{"memory.v3.needleK": 500}', "within"),
        ('{"memory.v3.needleK": 1.5}', "integer"),
        ('{"memory.v3.needleK": true}', "integer"),
        ('{"memory.v3.selectorEnabled": 1}', "true or false"),
        ('{"memory.substrate.bm25_k1": 1}', "unknown"),
        ("[1]", "JSON object"),
        ("not json", "JSON object"),
    ]:
        with pytest.raises(GepaError, match=msg):
            ro.parse_config(bad)


def test_space_defaults_inside_bounds_and_random_stays_inside():
    rng = random.Random(1)
    for _ in range(50):
        ro.parse_config(json.dumps(ro.random_config(rng)))
    ro.parse_config(json.dumps(ro.default_config()))
    assert all(k.startswith("memory.v3.") for k in ro.SPACE)


def test_config_candidate_is_read_path(tmp_path):
    folder = ro.write_config_candidate(tmp_path, ro.default_config(), "baseline")
    cand = load_candidate(folder)
    assert not cand.write_path and cand.has_read_path
    assert cand.config["memory.v3.needleK"] == 100
    assert ro.write_config_candidate(tmp_path, ro.default_config(), "baseline") == folder


def test_random_search_respects_budget_and_resumes(tmp_path):
    calls = []
    kw = dict(tasks=TASKS, workdir=tmp_path / "run", max_seconds=600)
    summary = ro.run_random(evaluate=fake_eval(calls), max_evals=7, **kw)
    assert len(calls) == 6  # 3 configs x 2 tasks; a fourth would pass the budget
    assert summary["seed_score"] == pytest.approx(100 / 150)
    assert summary["best_score"] >= summary["seed_score"]
    assert len(summary["candidates"]) == 3
    calls2 = []
    again = ro.run_random(evaluate=fake_eval(calls2), max_evals=7, **kw)
    assert calls2 == [] and again["best_candidate"] == summary["best_candidate"]
    with pytest.raises(GepaError, match="other tasks"):
        ro.run_random(evaluate=fake_eval([]), max_evals=7, **{**kw, "tasks": TASKS[:1]})


def test_gepa_search_with_fake_lm(tmp_path):
    calls, prompts = [], []
    better = {**ro.default_config(), "memory.v3.needleK": 150}
    replies = iter(['{"memory.v3.needleK": 999}', ro.canonical(better)])

    def lm(prompt):
        prompts.append(prompt if isinstance(prompt, str) else json.dumps(prompt))
        return f"```json\n{next(replies, ro.canonical(better))}\n```"

    summary = ro.run_gepa_config(
        tasks=TASKS,
        evaluate=fake_eval(calls),
        reflection_lm=lm,
        workdir=tmp_path / "run",
        max_evals=20,
        max_seconds=600,
    )
    assert summary["method"] == "gepa"
    assert summary["seed_score"] == pytest.approx(100 / 150)
    assert summary["best_score"] == pytest.approx(1.0)
    best = load_candidate(tmp_path / "run" / "candidates" / summary["best_candidate"])
    assert best.config["memory.v3.needleK"] == 150
    # the out-of-bounds proposal (the first reply) was made, and never reached the evaluator
    assert len(prompts) >= 2
    assert all(load_candidate(tmp_path / "run" / "candidates" / c).config["memory.v3.needleK"]
               <= 200 for c, _ in calls)  # fmt: skip
    assert any("retrieval_miss" in p for p in prompts)
    saved = json.loads((tmp_path / "run" / "summary.json").read_text())
    assert saved["best_candidate"] == summary["best_candidate"]


def test_cli_optimize_with_fakes(tmp_path, monkeypatch, capsys):
    from rsi import cli, gepa_opt

    monkeypatch.setenv("RSI_HOME", str(tmp_path / "home"))
    bundle = tmp_path / "clean.vbundle"
    bundle.write_text("x")
    monkeypatch.setattr(cli, "check_frozen", lambda repo: None)
    monkeypatch.setattr(cli.judge_mod, "check_once", lambda spec: None)  # card calibrated
    monkeypatch.setattr(cli, "resolve_personas", lambda spec, runner: ["p0.json"])
    monkeypatch.setattr(gepa_opt, "vellum_eval_fn", lambda spec, mk, out: fake_eval([]))
    argv = ["optimize", "--method", "random", "--instance", "i", "--source", ".", "--budget", "6"]
    argv += ["--run-id", "o1", "--clean-bundle", str(bundle), "--max-tasks", "2"]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert '"method": "random"' in out
    assert (tmp_path / "home" / "optimize" / "o1" / "summary.json").exists()
