"""GEPA over a read-path prompt, with a fake evaluator and a fake reflection model."""

import json
from pathlib import Path

import pytest

from rsi import gepa_opt
from rsi.candidate import load_candidate
from rsi.gepa_opt import EvalCache, GepaError, Task, TaskResult, feedback_from_run, run_gepa

SEED = "Select the pages relevant to the reply."
BETTER = "Select every page that states a fact the question asks about, newest first."
TASKS = [Task("p0.json", 0), Task("p0.json", 1), Task("p1.json", 0)]


def fake_eval(calls):
    """Scores the prompt by whether it mentions facts; records every real evaluation."""

    def run(folder: Path, task: Task) -> TaskResult:
        calls.append((folder.name, task.key))
        text = (folder / "selector.md").read_text()
        score = 0.8 if "fact" in text else 0.4
        return TaskResult(score, f"[changing_facts, retrieval_miss] Q: where? ({task.key})")

    return run


def fake_lm(prompts):
    def lm(prompt):
        prompts.append(prompt if isinstance(prompt, str) else json.dumps(prompt))
        return f"```\n{BETTER}\n```"

    return lm


def test_gepa_finds_and_writes_better_candidate(tmp_path):
    calls, prompts = [], []
    summary = run_gepa(
        surface="selector",
        seed_text=SEED,
        tasks=TASKS,
        evaluate=fake_eval(calls),
        reflection_lm=fake_lm(prompts),
        workdir=tmp_path / "run",
        max_evals=20,
        max_seconds=600,
    )
    assert summary["seed_score"] == pytest.approx(0.4)
    assert summary["best_score"] == pytest.approx(0.8)
    best = load_candidate(tmp_path / "run" / "candidates" / summary["best_candidate"])
    assert (best.folder / "selector.md").read_text().strip() == BETTER
    assert best.parent == "baseline" and not best.write_path
    # The reflection model saw the failure feedback.
    assert any("retrieval_miss" in p for p in prompts)
    saved = json.loads((tmp_path / "run" / "summary.json").read_text())
    assert saved["best_candidate"] == summary["best_candidate"]
    assert BETTER not in json.dumps(saved)


def test_resume_reuses_cached_evaluations(tmp_path):
    calls = []
    kw = dict(
        surface="selector",
        seed_text=SEED,
        tasks=TASKS,
        reflection_lm=fake_lm([]),
        workdir=tmp_path / "run",
        max_seconds=600,
    )
    run_gepa(evaluate=fake_eval(calls), max_evals=20, **kw)
    first = len(calls)
    assert first == len(set(calls))  # no (candidate, task) is evaluated twice
    calls2 = []
    run_gepa(evaluate=fake_eval(calls2), max_evals=20, **kw)
    assert calls2 == []


def test_budget_is_respected(tmp_path):
    calls = []
    run_gepa(
        surface="selector",
        seed_text=SEED,
        tasks=TASKS,
        evaluate=fake_eval(calls),
        reflection_lm=fake_lm([]),
        workdir=tmp_path / "run",
        max_evals=7,
        max_seconds=600,
    )
    # The seed's full eval (3), then minibatch steps (2 + up to 3 for a full eval of a winner);
    # GEPA checks the cap between steps, so one step may run past it.
    assert 3 < len(calls) <= 7 + 3


def test_write_path_surface_runs_and_keeps_placeholders(tmp_path):
    seed = "Consolidate the buffer.\n{{BUFFER_ENTRIES}}\nCutoff: {{CUTOFF}}"
    keeps = "Consolidate every fact, keeping old values.\n{{BUFFER_ENTRIES}}\nCutoff: {{CUTOFF}}"
    drops = "Consolidate every fact, keeping old values."
    calls = []

    def evaluate(folder: Path, task: Task) -> TaskResult:
        calls.append(folder.name)
        text = (folder / "consolidation.md").read_text()
        return TaskResult(0.9 if "fact" in text else 0.3, "[changing_facts, write_miss] Q: ?")

    proposals = iter([drops, keeps])

    def lm(prompt):
        return f"```\n{next(proposals, keeps)}\n```"

    summary = run_gepa(
        surface="consolidation",
        seed_text=seed,
        tasks=TASKS[:2],
        evaluate=evaluate,
        reflection_lm=lm,
        workdir=tmp_path / "run",
        max_evals=20,
        max_seconds=600,
    )
    assert summary["write_path"] is True
    best = load_candidate(tmp_path / "run" / "candidates" / summary["best_candidate"])
    assert best.write_path and (best.folder / "consolidation.md").read_text().strip() == keeps
    # The proposal that dropped {{CUTOFF}} and {{BUFFER_ENTRIES}} never ran.
    dropped_id = f"gepa-consolidation-{gepa_opt.text_hash(drops)}"
    assert dropped_id not in calls
    assert gepa_opt.missing_placeholders(seed, drops) == ["{{BUFFER_ENTRIES}}", "{{CUTOFF}}"]
    assert gepa_opt.missing_placeholders(seed, keeps) == []


def test_bundled_consolidation_prompt_needs_shape(tmp_path, monkeypatch):
    with pytest.raises(GepaError, match="article-shape"):
        gepa_opt.bundled_prompt(tmp_path, "consolidation")
    with pytest.raises(GepaError, match="seed-prompt"):
        gepa_opt.bundled_prompt(tmp_path, "retrospective")
    seen = []

    def fake_run(argv, **kw):
        seen.append(argv[-1])
        return type("R", (), {"stdout": "PROMPT {{CUTOFF}}"})()

    monkeypatch.setattr(gepa_opt.subprocess, "run", fake_run)
    assert gepa_opt.bundled_prompt(tmp_path, "consolidation", "v3") == "PROMPT {{CUTOFF}}"
    assert "CONSOLIDATION_PROMPT_V3" in seen[0]
    gepa_opt.bundled_prompt(tmp_path, "consolidation", "v2")
    assert "CONSOLIDATION_PROMPT)" in seen[1]


def test_test_split_refused():
    from rsi.spec import load_spec, with_split

    spec = load_spec(Path(__file__).resolve().parents[1] / "eval" / "spec.toml")
    with pytest.raises(GepaError, match="dev only"):
        gepa_opt.vellum_eval_fn(with_split(spec, "test"), lambda f: None, Path("."))


def test_feedback_from_run(tmp_path):
    rows = [
        {"question_id": "a", "category": "user_facts", "right": True, "answer_in_memory": True},
        {
            "question_id": "b",
            "category": "user_facts",
            "right": False,
            "answer_in_memory": False,
            "injected_count": 1,
        },
        {"question_id": "c", "category": "abstention", "error": "timeout"},
    ]
    (tmp_path / "scores.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    plan = {
        "questions": [
            {"id": q, "question": f"question {q}", "answer": f"answer {q}"} for q in "abc"
        ]
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    (tmp_path / "answers.jsonl").write_text(
        json.dumps({"question_id": "b", "reply": "x" * 2000}) + "\n"
    )
    acc, text = feedback_from_run(tmp_path)
    assert acc == pytest.approx(1 / 3)
    assert "[user_facts, write_miss] Q: question b | expected: answer b" in text
    assert "[abstention, error]" in text
    assert "x" * 600 not in text  # long replies are clipped


def test_eval_cache_roundtrip(tmp_path):
    c = EvalCache(tmp_path / "e.jsonl")
    c.put("cand", TASKS[0], TaskResult(0.5, "fb"))
    assert EvalCache(tmp_path / "e.jsonl").get("cand", TASKS[0]) == TaskResult(0.5, "fb")


def test_local_lm_refuses_remote_url():
    from rsi.lm import LocalLM

    with pytest.raises(ValueError, match="locally"):
        LocalLM(base_url="https://api.example.com/v1")


def test_cli_gepa_end_to_end_with_fakes(tmp_path, monkeypatch, capsys):
    from rsi import cli

    monkeypatch.setenv("RSI_HOME", str(tmp_path / "home"))
    bundle = tmp_path / "clean.vbundle"
    bundle.write_text("x")
    seed = tmp_path / "seed.md"
    seed.write_text(SEED)
    monkeypatch.setattr(cli, "check_frozen", lambda repo: None)
    monkeypatch.setattr(cli.judge_mod, "check_once", lambda spec: None)  # card calibrated
    monkeypatch.setattr(cli, "resolve_personas", lambda spec, runner: ["p0.json"])
    monkeypatch.setattr(gepa_opt, "vellum_eval_fn", lambda spec, mk, out: fake_eval([]))
    monkeypatch.setattr("rsi.lm.LocalLM.__call__", lambda self, p: f"```\n{BETTER}\n```")
    argv = ["gepa", "--instance", "i", "--source", ".", "--budget", "12", "--run-id", "g1"]
    argv += ["--seed-prompt", str(seed), "--clean-bundle", str(bundle)]
    assert cli.main(argv) == 0
    out = capsys.readouterr().out
    assert '"best_score": 0.8' in out
    assert (tmp_path / "home" / "gepa" / "g1" / "summary.json").exists()
    # Without a clean bundle it stops before running anything.
    argv[-1] = str(tmp_path / "missing.vbundle")
    assert cli.main(argv) == 2


def test_resume_mid_run_and_task_list_guard(tmp_path):
    kw = dict(
        surface="selector",
        seed_text=SEED,
        tasks=TASKS,
        reflection_lm=fake_lm([]),
        workdir=tmp_path / "run",
        max_seconds=600,
    )
    first = []
    run_gepa(evaluate=fake_eval(first), max_evals=4, **kw)
    second = []
    run_gepa(evaluate=fake_eval(second), max_evals=30, **kw)
    # Nothing evaluated in the first run is evaluated again.
    assert not set(first) & set(second)
    with pytest.raises(GepaError, match="other tasks"):
        run_gepa(evaluate=fake_eval([]), max_evals=30, **{**kw, "tasks": TASKS[:2]})
