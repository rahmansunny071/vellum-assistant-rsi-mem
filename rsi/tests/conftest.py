"""Shared fixtures: a fake vellum_eval runner and a throwaway git repo with `rsi/eval/`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from rsi.spec import Spec

SPEC_TOML = """
[slice]
split = "dev"
categories = ["changing_facts", "abstention"]
personas = 2
per_category = 2
history_size = 8
max_evidence = 2
seeds = [0, 1]

[judge]
model = "fake-judge"
base_url = "http://127.0.0.1:1/v1"

[evaluator]
convomem_arena_version = "0.1.4"
"""


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "rsi" / "eval").mkdir(parents=True)
    (root / "rsi" / "eval" / "spec.toml").write_text(SPEC_TOML)
    git(root, "init", "-q")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.com", "add", ".")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    return root


class FakeRunner:
    """Writes vellum_eval-shaped outputs; `right(persona, seed, qid)` decides each verdict."""

    def __init__(self, personas, right, version="0.1.4"):
        self.personas = personas
        self.right = right
        self.version = version
        self.calls: list[tuple[str, int]] = []

    def list_personas(self, split: str) -> list[str]:
        return list(self.personas)

    def run(self, spec: Spec, persona: str, seed: int, out: Path) -> Path:
        self.calls.append((persona, seed))
        run_dir = out / "20261129-000000-abc"
        run_dir.mkdir(parents=True)
        rows = []
        for cat in spec.categories:
            for i in range(spec.per_category):
                qid = f"{cat}-{i}"
                verdict = self.right(persona, seed, qid)
                row = {"question_id": qid, "category": cat, "reply": "SECRET reply text"}
                if verdict == "error":
                    row["error"] = "timeout"
                else:
                    row["right"] = verdict
                    row["answer_in_memory"] = True
                rows.append(row)
        (run_dir / "scores.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        (run_dir / "summary.json").write_text(
            json.dumps({"schema": 1, "convomem_arena_version": self.version})
        )
        return run_dir


@pytest.fixture
def fake_runner_cls():
    return FakeRunner


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path_factory, monkeypatch):
    """Every test gets its own RSI_HOME and no MLflow URL, so nothing reaches ~/.vellum-rsi."""
    monkeypatch.setenv("RSI_HOME", str(tmp_path_factory.mktemp("rsi-home")))
    monkeypatch.delenv("RSI_MLFLOW_URL", raising=False)
