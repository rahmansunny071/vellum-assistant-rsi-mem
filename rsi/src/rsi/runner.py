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

from rsi.snapshots import SnapshotCache, cache_key, file_sha256, source_revision
from rsi.spec import Spec

BUILT_ON = "built-on-instance"
"""File in a (persona, seed) folder naming the test instance its builds ran on."""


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
    extra_args: list[str] = field(default_factory=list)
    credentials: list[str] = field(default_factory=list)
    """`SERVICE:FIELD=FILE` vault values vellum_eval stores again after every restore. Not part of
    the cache key: they hold where a secret lives, not what memory is built."""
    cache: SnapshotCache | None = None
    """Stage A cache; None builds memory on every run."""
    write_signature: dict = field(default_factory=dict)
    """The candidate's write-path signature, part of the cache key (empty for read-path)."""
    store_snapshots: bool = True
    """False when the overlay has read-path parts: a snapshot keeps the config and files active when
    it was built, so storing it would hand them to the baseline and other candidates."""
    last_cache: str = field(default="", init=False)
    """What the last run did with the cache: "hit", "stored", "miss" or "off"."""

    def _cache_key(self, spec: Spec, persona: str, seed: int) -> str | None:
        if self.cache is None or self.clean_bundle is None:
            return None
        rev = source_revision(self.source)
        if rev is None:
            return None
        return cache_key(
            spec,
            persona,
            seed,
            write_signature=self.write_signature,
            source_rev=rev,
            bundle_sha=file_sha256(self.clean_bundle),
            dataset=str(self.local_root.resolve()) if self.local_root else "hub",
        )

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
        key = self._cache_key(spec, persona, seed)
        hit = bool(key) and self.cache.seed_into(key, out)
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
            *(["--reuse-snapshot"] if hit else []),
            *self.extra_args,
            *(a for cred in self.credentials for a in ("--credential", cred)),
        ]
        (out / BUILT_ON).write_text(self.instance)
        subprocess.run(args, check=True)
        run_dir = newest_run_dir(out)
        if not key:
            self.last_cache = "off"
        elif hit:
            self.last_cache = "hit"
        else:
            stored = self.store_snapshots and self.cache.store(key, out)
            self.last_cache = "stored" if stored else "miss"
        return run_dir

    def keep(self, spec: Spec, persona: str, seed: int, out: Path) -> bool:
        """Cache the snapshots of a finished build that is reused instead of run; True if stored."""
        marker = out / BUILT_ON
        if not marker.exists() or marker.read_text().strip() != self.instance:
            return False  # built elsewhere: its snapshot belongs to another bundle's key
        key = self._cache_key(spec, persona, seed)
        return bool(key and self.store_snapshots and self.cache.store(key, out))


def newest_run_dir(out: Path) -> Path:
    runs = sorted(p.parent for p in out.glob("*/summary.json"))
    if not runs:
        raise RuntimeError(f"vellum_eval wrote no summary.json under {out}")
    return runs[-1]
