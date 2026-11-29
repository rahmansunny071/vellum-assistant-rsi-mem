"""Where rsi keeps local state: `~/.vellum-rsi/` (override with `RSI_HOME`). Never in the repo."""

from __future__ import annotations

import os
from pathlib import Path


def rsi_home() -> Path:
    return Path(os.environ.get("RSI_HOME", "~/.vellum-rsi")).expanduser()


def runs_dir() -> Path:
    return rsi_home() / "runs"


def repo_root() -> Path:
    """The vellum-assistant-rsi-mem checkout this package lives in."""
    return Path(__file__).resolve().parents[3]


def safe_name(name: str) -> str:
    """A persona file name as a folder name."""
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
