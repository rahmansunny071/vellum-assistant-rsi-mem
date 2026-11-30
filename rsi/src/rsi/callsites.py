"""`rsi callsites plan`: the per-call-site swap candidates of docs/memory-gameplan.md phase 2c.

Two anchors route every memory call site to one side: `anchor-small` (all on the small model) and
`anchor-claude` (the upper bound: Sonnet 5.5 answers and writes memory, Haiku 5.5 reads it). Each
group of call sites then gets two swaps: `s-<group>` puts only that group on Claude, from the small
anchor, and `c-<group>` puts only that group on the small model, from the Claude anchor. The pair
shows how much of the gap each group closes on its own and how much it costs when it alone is
small. Each candidate is a folder with a `candidate.toml` whose `[models]` table names profiles in
`rsi/eval/profiles.toml`.
"""

from __future__ import annotations

import json
from pathlib import Path

from rsi.candidate import CALL_SITES, CandidateError, load_profiles

UPPER = {
    "mainAgent": "claude-sonnet",
    "memoryRetrospective": "claude-sonnet",
    "memoryV2Consolidation": "claude-sonnet",
    "memoryV2Sweep": "claude-haiku",
    "memoryV3SelectL2": "claude-haiku",
    "recall": "claude-haiku",
}
SMALL = "small"
GROUPS = {
    "retro": ["memoryRetrospective"],
    "cons": ["memoryV2Consolidation"],
    "answer": ["mainAgent"],
    "read": ["memoryV3SelectL2", "recall"],
}
assert set(UPPER) == CALL_SITES


def plan() -> dict[str, tuple[str, dict[str, str]]]:
    """Candidate id -> (description, call site -> profile)."""
    small = {site: SMALL for site in UPPER}
    out = {
        "anchor-small": ("every memory call site on the small model", small),
        "anchor-claude": ("upper bound: Sonnet 5.5 answers and writes, Haiku 5.5 reads", UPPER),
    }
    for group, sites in GROUPS.items():
        out[f"s-{group}"] = (
            f"small model, with {', '.join(sites)} on Claude",
            {**small, **{s: UPPER[s] for s in sites}},
        )
        out[f"c-{group}"] = (
            f"Claude, with {', '.join(sites)} on the small model",
            {**UPPER, **{s: SMALL for s in sites}},
        )
    return out


def _toml(cid: str, description: str, models: dict[str, str]) -> str:
    lines = [f'id = "{cid}"', 'parent = "baseline"', f"description = {json.dumps(description)}"]
    lines += ["", "[models]"] + [f'{site} = "{p}"' for site, p in sorted(models.items())]
    return "\n".join(lines) + "\n"


def write_plan(out: Path, force: bool = False) -> list[Path]:
    """Write one candidate folder per plan entry under `out`; refuse to overwrite unless `force`.

    Every profile is checked and every existing file compared before anything is written."""
    known = load_profiles()
    entries = plan()
    for cid, (_, models) in entries.items():
        missing = sorted(set(models.values()) - set(known))
        if missing:
            raise CandidateError(f"{cid}: profiles {missing} are not in profiles.toml")
    texts = {cid: _toml(cid, d, m) for cid, (d, m) in entries.items()}
    for cid, text in texts.items():
        path = out / cid / "candidate.toml"
        if path.exists() and path.read_text() != text and not force:
            raise FileExistsError(f"{path} exists and differs (pass --force to replace it)")
    written = []
    for cid, text in texts.items():
        folder = out / cid
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "candidate.toml").write_text(text)
        written.append(folder)
    return written
