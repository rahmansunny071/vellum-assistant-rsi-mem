"""Stage A cache: memory snapshots reused across evals when nothing that shapes memory changed.

Building memory (importing a history, retrospectives, consolidation) is the slow half of an eval.
A read-path candidate (selector prompt, retrieval keys) sees the same memory as the baseline, so
it can start from the snapshot the baseline built. The cache key covers everything that shapes the
built memory:

- the slice (persona, seed, categories, per_category, history_size, max_evidence), so the history
  is the same;
- the candidate's write-path signature (write-path prompt hashes and keys; empty for read-path
  candidates and the baseline);
- the vellum-assistant commit used to run the instance;
- the SHA-256 of the clean bundle the build starts from;
- the convomem-arena version (its build logic) and the dataset (the Hub or a `--local-root` path).

Snapshots live under `~/.vellum-rsi/cache/snapshots/<key>/`. `vellum_eval` writes them to
`<out>/snapshots/`; the runner seeds that folder from the cache before a run and stores new ones
after it. When the vellum-assistant checkout has uncommitted changes there is no trustworthy key,
so the cache is skipped.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path

from rsi import gitstate, paths
from rsi.spec import Spec


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def source_revision(source: Path) -> str | None:
    """The checkout's commit, or None when it can't be keyed (not git, or dirty code)."""
    try:
        sha = gitstate.head_sha(source)
        dirty = [
            p
            for area in ("assistant", "cli", "packages", "gateway")
            for p in gitstate.dirty_paths(source, area)
        ]
    except RuntimeError:
        return None
    return None if dirty else sha


def cache_key(
    spec: Spec,
    persona: str,
    seed: int,
    *,
    write_signature: dict,
    source_rev: str,
    bundle_sha: str,
    dataset: str = "hub",
) -> str:
    blob = {
        "evaluator": spec.convomem_arena_version,
        "dataset": dataset,
        "persona": persona,
        "seed": seed,
        "categories": sorted(spec.categories),
        "per_category": spec.per_category,
        "history_size": spec.history_size,
        "max_evidence": spec.max_evidence,
        "write": write_signature,
        "source": source_rev,
        "bundle": bundle_sha,
    }
    return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()[:20]


@dataclass
class SnapshotCache:
    root: Path

    @classmethod
    def default(cls) -> SnapshotCache:
        return cls(paths.rsi_home() / "cache" / "snapshots")

    def _dir(self, key: str) -> Path:
        return self.root / key

    def has(self, key: str) -> bool:
        return any(self._dir(key).glob("*.vbundle"))

    def seed_into(self, key: str, out: Path) -> bool:
        """Put the cached snapshot where `vellum_eval --reuse-snapshot` looks; True on a hit."""
        cached = sorted(self._dir(key).glob("*.vbundle"))
        if not cached:
            return False
        dest = out / "snapshots"
        dest.mkdir(parents=True, exist_ok=True)
        for f in cached:
            _link_or_copy(f, dest / f.name)
        return True

    def store(self, key: str, out: Path) -> list[Path]:
        """Keep the snapshots a run built; an existing cache entry is never overwritten."""
        if self.has(key):
            return []
        built = sorted((out / "snapshots").glob("*.vbundle"))
        if not built:
            return []
        tmp = self.root / f".{key}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True)
        for f in built:
            _link_or_copy(f, tmp / f.name)
        os.replace(tmp, self._dir(key))
        return [self._dir(key) / f.name for f in built]


def _link_or_copy(src: Path, dest: Path) -> None:
    if dest.exists():
        return
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)
