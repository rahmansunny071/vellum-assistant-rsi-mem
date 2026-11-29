"""Git facts a record needs: the commit, and whether the frozen evaluator is untouched."""

from __future__ import annotations

import subprocess
from pathlib import Path


def git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if out.returncode:
        raise RuntimeError(f"git {' '.join(args)} failed: {out.stderr.strip()}")
    return out.stdout.strip()


def head_sha(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


def dirty_paths(repo: Path, path: str) -> list[str]:
    """Uncommitted or untracked files under `path` (relative to the repo root)."""
    out = git(repo, "status", "--porcelain", "--untracked-files=all", "--", path)
    return [line[3:] for line in out.splitlines() if line.strip()]
