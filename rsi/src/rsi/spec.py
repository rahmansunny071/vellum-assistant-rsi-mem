"""The frozen eval spec (`rsi/eval/spec.toml`) and its hash."""

from __future__ import annotations

import hashlib
import json
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path

KNOWN_CATEGORIES = {
    "user_facts",
    "assistant_facts",
    "changing_facts",
    "abstention",
    "preferences",
    "implicit_connections",
}


class SpecError(ValueError):
    """The spec file is missing a field or has a bad value."""


@dataclass(frozen=True)
class Spec:
    split: str
    categories: list[str]
    personas: int
    per_category: int
    history_size: int
    max_evidence: int
    seeds: list[int]
    judge_model: str
    judge_base_url: str
    convomem_arena_version: str
    persona_list: list[str] = field(default_factory=list)
    """Explicit personas; when empty, the first `personas` of the split are used."""

    def hash(self) -> str:
        """Stable over field order and formatting of the TOML file."""
        blob = json.dumps(asdict(self), sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()[:16]

    def to_dict(self) -> dict:
        return asdict(self)


def load_spec(path: str | Path) -> Spec:
    try:
        data = tomllib.loads(Path(path).read_text())
    except FileNotFoundError:
        raise SpecError(f"no spec at {path}") from None
    try:
        s, j, e = data["slice"], data["judge"], data["evaluator"]
        spec = Spec(
            split=s["split"],
            categories=list(s["categories"]),
            personas=int(s["personas"]),
            per_category=int(s["per_category"]),
            history_size=int(s["history_size"]),
            max_evidence=int(s["max_evidence"]),
            seeds=[int(x) for x in s["seeds"]],
            persona_list=list(s.get("persona_list", [])),
            judge_model=j["model"],
            judge_base_url=j["base_url"],
            convomem_arena_version=e["convomem_arena_version"],
        )
    except KeyError as err:
        raise SpecError(f"spec {path} is missing {err}") from None
    if spec.split not in {"dev", "test"}:
        raise SpecError(f"split must be dev or test, got {spec.split!r}")
    unknown = set(spec.categories) - KNOWN_CATEGORIES
    if unknown:
        raise SpecError(f"unknown categories: {sorted(unknown)}")
    if not spec.seeds or spec.personas < 1:
        raise SpecError("spec needs at least one seed and one persona")
    return spec


def with_split(spec: Spec, split: str) -> Spec:
    """The same spec on another split (for the held-out confirmation run)."""
    data = spec.to_dict()
    data["split"] = split
    return Spec(**data)
