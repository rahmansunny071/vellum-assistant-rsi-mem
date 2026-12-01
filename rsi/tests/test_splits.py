"""`rsi splits`: freeze a split's plans from finished records and check later builds against it.

Plans are small synthetic stand-ins for convomem-arena's `plan.json`; nothing reaches a model.
"""

import json
import subprocess
from pathlib import Path

import pytest

from rsi import cli, splits
from rsi.cli import evaluate
from rsi.spec import load_spec

PERSONAS = ["aaaa_Alpha_Role.json", "bbbb_Beta_Role.json"]


def plan(persona: str, seed: int, created: int = 1000, question_text: str = "q") -> dict:
    return {
        "persona_file": persona,
        "persona_role": persona,
        "seed": seed,
        "questions": [
            {
                "id": f"user_facts/1/{seed}",
                "category": "user_facts",
                "evidence_count": 1,
                "question": question_text,
                "answer": "a",
                "evidence_messages": ["e"],
                "evidence_conversation_ids": ["c1"],
            }
        ],
        "history": [
            {"id": "c1", "created_at_ms": created, "is_evidence": True, "conversation": {}},
            {"id": f"f{seed}", "created_at_ms": created + 1, "is_evidence": False},
        ],
        "conflicting_ids": [],
    }


def make_record(home: Path, run_id: str, *, split="dev", spec_hash="h1", plans=None) -> Path:
    root = home / "runs" / run_id
    for persona in PERSONAS:
        for seed in (0, 1):
            d = root / "vellum-eval" / f"{persona}-s{seed}" / "20261201-000000"
            d.mkdir(parents=True)
            p = (plans or {}).get((persona, seed)) or plan(persona, seed, created=hash(run_id))
            (d / "plan.json").write_text(json.dumps(p))
            (d / "summary.json").write_text("{}")
    record = {
        "run_id": run_id,
        "split": split,
        "spec_hash": spec_hash,
        "seeds": [0, 1],
        "personas": PERSONAS,
        "spec": {
            "categories": ["user_facts"],
            "personas": 2,
            "per_category": 1,
            "history_size": 2,
            "max_evidence": 1,
            "convomem_arena_version": "0.1.4",
            "judge_card_hash": "card1",
        },
    }
    (root / "record.json").write_text(json.dumps(record))
    return root


def test_freeze_writes_ids_only_to_the_repo_and_full_plans_locally(tmp_path):
    home, repo = tmp_path / "home", tmp_path / "repo"
    a = make_record(home, "small")
    b = make_record(home, "claude")
    path, local = splits.freeze([a, b], repo, home=home)
    assert path == repo / "rsi/eval/splits/dev-h1.json"
    manifest = json.loads(path.read_text())
    assert manifest["records"] == ["claude", "small"]
    assert manifest["convomem_arena_version"] == "0.1.4"
    assert manifest["judge_card_hash"] == "card1"
    entry = manifest["builds"][PERSONAS[0]]["0"]
    assert entry["questions"] == [
        {"id": "user_facts/1/0", "category": "user_facts", "evidence_count": 1}
    ]
    assert entry["history"] == ["c1", "f0"]
    # The timestamps differ between the two records; the digest leaves them out.
    assert len(entry["plan_sha256"]) == 64
    text = path.read_text()
    assert '"question"' not in text and "evidence_messages" not in text
    assert (local / "manifest.json").read_text() == text
    assert len(list((local / "plans").iterdir())) == 4


def test_freeze_refuses_records_that_disagree(tmp_path):
    home, repo = tmp_path / "home", tmp_path / "repo"
    a = make_record(home, "a")
    changed = {(PERSONAS[1], 1): plan(PERSONAS[1], 1, question_text="other")}
    b = make_record(home, "b", plans=changed)
    with pytest.raises(splits.SplitError, match="differs"):
        splits.freeze([a, b], repo, home=home)
    c = make_record(home, "c", split="test")
    with pytest.raises(splits.SplitError, match="different split"):
        splits.freeze([a, c], repo, home=home)


def test_freeze_refuses_an_incomplete_record(tmp_path):
    home, repo = tmp_path / "home", tmp_path / "repo"
    a = make_record(home, "a")
    (a / "vellum-eval" / f"{PERSONAS[0]}-s0" / "20261201-000000" / "plan.json").unlink()
    with pytest.raises(splits.SplitError, match="no plan.json"):
        splits.freeze([a], repo, home=home)


def test_refreeze_keeps_records_and_refuses_other_plans_without_force(tmp_path):
    home, repo = tmp_path / "home", tmp_path / "repo"
    splits.freeze([make_record(home, "a")], repo, home=home)
    path, _ = splits.freeze([make_record(home, "b")], repo, home=home)
    assert json.loads(path.read_text())["records"] == ["a", "b"]
    changed = {(PERSONAS[0], 0): plan(PERSONAS[0], 0, question_text="other")}
    other = make_record(home, "c", plans=changed)
    with pytest.raises(splits.SplitError, match="--force"):
        splits.freeze([other], repo, home=home)
    splits.freeze([other], repo, home=home, force=True)


def test_check_passes_on_the_same_plans_and_fails_on_others(tmp_path):
    home, repo = tmp_path / "home", tmp_path / "repo"
    splits.freeze([make_record(home, "a")], repo, home=home)
    assert splits.check(make_record(home, "b"), repo) == 4
    changed = {(PERSONAS[0], 1): plan(PERSONAS[0], 1, question_text="other")}
    with pytest.raises(splits.SplitError, match="differs from the frozen dev split"):
        splits.check(make_record(home, "c", plans=changed), repo)
    with pytest.raises(splits.SplitError, match="rsi splits freeze"):
        splits.check(make_record(home, "d", spec_hash="h2"), repo)


def test_cli_freeze_and_check(tmp_path, monkeypatch, capsys):
    home, repo = tmp_path / "home", tmp_path / "repo"
    monkeypatch.setenv("RSI_HOME", str(home))
    monkeypatch.setattr(cli.paths, "repo_root", lambda: repo)
    make_record(home, "a")
    make_record(home, "b")
    assert cli.main(["splits", "freeze", "a"]) == 0
    assert cli.main(["splits", "check", "b"]) == 0
    assert "4 builds match" in capsys.readouterr().out
    assert cli.main(["splits", "check", "missing"]) == 2


def test_eval_stops_on_a_build_outside_the_frozen_split(repo, tmp_path, fake_runner_cls):
    spec = load_spec(repo / "rsi/eval/spec.toml")

    class Planned(fake_runner_cls):
        def run(self, spec, persona, seed, out):
            run_dir = super().run(spec, persona, seed, out)
            text = "other" if (persona, seed) == ("p1", 0) else "q"
            (run_dir / "plan.json").write_text(json.dumps(plan(persona, seed, question_text=text)))
            return run_dir

    manifest = {
        "split": "dev",
        "spec_hash": spec.hash(),
        "builds": {
            p: {str(s): splits.plan_entry(plan(p, s)) for s in (0, 1)} for p in ("p0", "p1")
        },
    }
    path = splits.manifest_path(repo, "dev", spec.hash())
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(manifest))
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            "commit",
            "-qm",
            "freeze",
        ],
        check=True,
    )
    runner = Planned(["p0", "p1"], lambda p, s, q: True)
    with pytest.raises(splits.SplitError, match="differs from the frozen dev split"):
        evaluate(spec, runner, repo=repo, run_id="S", home=tmp_path)
    # The mismatch stops the run at that build: nothing after it starts.
    assert runner.calls == [("p0", 0), ("p0", 1), ("p1", 0)]
