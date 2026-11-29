"""Run convomem-arena's `vellum_eval` for one (persona, seed) and find its outputs.

convomem-arena is the scorer and stays a separate install (it pulls in verifiers); `rsi` only calls
its CLI, so the evaluator can't be changed from this repo. The command prefix comes from
`RSI_VELLUM_EVAL` (a shell-style string) or defaults to `python -m convomem_arena.vellum_eval.run`
in the current interpreter.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from rsi.spec import Spec


class Runner(Protocol):
    def list_personas(self, split: str) -> list[str]: ...

    def run(self, spec: Spec, persona: str, seed: int, out: Path) -> Path:
        """Run one eval; return the run directory that holds `summary.json`."""
        ...


def default_command() -> list[str]:
    env = os.environ.get("RSI_VELLUM_EVAL")
    if env:
        return shlex.split(env)
    return [sys.executable, "-m", "convomem_arena.vellum_eval.run"]


@dataclass
class VellumEvalRunner:
    source: Path
    """vellum-assistant checkout used by vellum_eval (`--source`)."""
    instance: str
    """A dedicated, freshly hatched test instance; never an everyday assistant."""
    clean_bundle: Path | None = None
    """`.vbundle` of the freshly hatched instance, restored before every build (`--baseline`)."""
    command: list[str] = field(default_factory=default_command)
    local_root: Path | None = None
    reuse_snapshot: bool = True
    extra_args: list[str] = field(default_factory=list)

    def _base(self) -> list[str]:
        args = [*self.command, "--source", str(self.source), "--instance", self.instance]
        if self.local_root:
            args += ["--local-root", str(self.local_root)]
        return args

    def list_personas(self, split: str) -> list[str]:
        out = subprocess.run(
            [*self._base(), "--split", split, "--list-personas"],
            capture_output=True,
            text=True,
            check=True,
        )
        return [line.strip() for line in out.stdout.splitlines() if line.strip()]

    def run(self, spec: Spec, persona: str, seed: int, out: Path) -> Path:
        out.mkdir(parents=True, exist_ok=True)
        args = [
            *self._base(),
            "--split",
            spec.split,
            "--persona",
            persona,
            "--categories",
            ",".join(spec.categories),
            "--per-category",
            str(spec.per_category),
            "--history-size",
            str(spec.history_size),
            "--max-evidence",
            str(spec.max_evidence),
            "--seed",
            str(seed),
            "--judge-model",
            spec.judge_model,
            "--judge-base-url",
            spec.judge_base_url,
            "--out",
            str(out),
            *(["--baseline", str(self.clean_bundle)] if self.clean_bundle else []),
            *(["--reuse-snapshot"] if self.reuse_snapshot else []),
            *self.extra_args,
        ]
        subprocess.run(args, check=True)
        return newest_run_dir(out)


def newest_run_dir(out: Path) -> Path:
    runs = sorted(p.parent for p in out.glob("*/summary.json"))
    if not runs:
        raise RuntimeError(f"vellum_eval wrote no summary.json under {out}")
    return runs[-1]
