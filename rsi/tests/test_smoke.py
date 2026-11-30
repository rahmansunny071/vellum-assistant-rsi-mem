"""`rsi smoke` with a faked vellum_eval; no model, instance or network."""

import json
import subprocess
from pathlib import Path

import pytest

from rsi import cli, smoke
from rsi.candidate import CALL_SITES, CandidateError


class SmokeRunner:
    """vellum_eval-shaped outputs plus build.json and answers.jsonl, counts only."""

    def __init__(self, fail: bool = False):
        self.fail = fail
        self.extra_args: list[str] = []

    def list_personas(self, split):
        return ["p_0.json", "p_1.json"]

    def run(self, spec, persona, seed, out):
        if self.fail:
            raise subprocess.CalledProcessError(1, ["vellum_eval"])
        run_dir = out / "20261130-000000-abc"
        run_dir.mkdir(parents=True)
        build = {
            "retrospectives": {"done": 3, "wanted": 4, "missing": ["c"], "seconds": 120},
            "consolidation": {"buffer_before": 17, "seconds": 60},
            "concept_pages": 5,
            "seconds": 200,
        }
        (run_dir / "build.json").write_text(json.dumps(build))
        rows, answers = [], []
        for cat in spec.categories:
            for i in range(spec.per_category):
                qid = f"{cat}-{i}"
                rows.append({"question_id": qid, "category": cat, "right": i == 0})
                answers.append({"question_id": qid, "reply": "SECRET reply", "seconds": 2.5})
        answers[-1] = {"question_id": answers[-1]["question_id"], "error": "timeout"}
        (run_dir / "scores.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        (run_dir / "answers.jsonl").write_text("".join(json.dumps(a) + "\n" for a in answers))
        (run_dir / "summary.json").write_text(
            json.dumps({"schema": 1, "convomem_arena_version": "0.1.4"})
        )
        return run_dir


def test_smoke_candidate_routes_every_site():
    c = smoke.smoke_candidate("small")
    assert set(c.models) == CALL_SITES and set(c.models.values()) == {"small"}
    assert c.write_path and c.has_read_path
    assert 'llm.activeProfile="rsi-small"' in c.overlay_args()
    with pytest.raises(CandidateError, match="unknown profile"):
        smoke.smoke_candidate("gpt-paid")


def run_smoke(repo, monkeypatch, runner):
    monkeypatch.setattr(cli, "make_runner", lambda args, cand: runner)
    monkeypatch.setattr(cli.judge_mod, "check_once", lambda spec: None)
    monkeypatch.setattr(cli.paths, "repo_root", lambda: repo)
    probe = {"overall": {"capture_rate": 0.75, "write_rate": 0.5}}
    monkeypatch.setattr(cli.probe_mod, "probe", lambda root: probe)
    spec = str(repo / "rsi/eval/spec.toml")
    argv = ["smoke", "--profile", "small", "--instance", "x", "--source", "/src", "--spec", spec]
    return cli.main(argv)


def test_smoke_writes_counts_and_logs_to_the_ledger(repo, monkeypatch, capsys):
    from rsi import ledger, paths

    assert run_smoke(repo, monkeypatch, SmokeRunner()) == 0
    latest = ledger.latest(paths.rsi_home())
    smokes = [e for k, e in latest.items() if k.endswith("-smoke")]
    assert len(smokes) == 1 and smokes[0]["kind"] == "smoke"
    assert smokes[0]["params"]["model"] == "qwen3:30b-a3b"
    path = Path(smokes[0]["run_dir"]) / "smoke.json"
    text = path.read_text()
    assert "SECRET" not in text
    s = json.loads(text)
    # One persona, one seed, 2 categories x 2 questions (conftest spec).
    assert s["retrospectives_done"] == 3 and s["retrospectives_wanted"] == 4
    assert s["buffer_entries"] == 17 and s["concept_pages"] == 5
    assert s["questions"] == 4 and s["ask_errors"] == 1 and s["ask_seconds"] == 7.5
    assert s["accuracy"] == 0.5 and s["capture_rate"] == 0.75 and not s["stalled"]
    record = json.loads((path.parent / "record.json").read_text())
    assert len(record["personas"]) == 1 and record["seeds"] == [0]
    assert record["candidate"] == "smoke-small"
    assert any(e["kind"] == "eval" for e in latest.values())
    assert "pages 5" in capsys.readouterr().out


def test_a_stalled_build_is_reported_not_raised(repo, monkeypatch):
    from rsi import ledger, paths

    assert run_smoke(repo, monkeypatch, SmokeRunner(fail=True)) == 1
    (entry,) = [e for k, e in ledger.latest(paths.rsi_home()).items() if k.endswith("-smoke")]
    assert entry["metrics"]["stalled"] == 1.0
    assert json.loads((Path(entry["run_dir"]) / "smoke.json").read_text())["stalled"] is True


def test_summary_flags_no_pages_as_stalled(tmp_path):
    root = tmp_path / "r"
    run = root / "vellum-eval" / "p-s0" / "20261130-1"
    run.mkdir(parents=True)
    (run / "summary.json").write_text("{}")
    (run / "build.json").write_text(json.dumps({"retrospectives": {"done": 2}, "concept_pages": 0}))
    s = smoke.summarize(root, "small", {"run_id": "r"}, None)
    assert s["stalled"] and s["capture_rate"] is None
    assert smoke.metrics(s)["stalled"] == 1.0


def test_smoke_refuses_the_test_split_and_unknown_seeds(repo, monkeypatch):
    spec = repo / "rsi/eval/spec.toml"
    base = ["smoke", "--profile", "small", "--instance", "x", "--source", "/src"]
    assert cli.main([*base, "--spec", str(spec), "--seed", "7"]) == 2
    spec.write_text(spec.read_text().replace('split = "dev"', 'split = "test"'))
    assert cli.main([*base, "--spec", str(spec)]) == 2
