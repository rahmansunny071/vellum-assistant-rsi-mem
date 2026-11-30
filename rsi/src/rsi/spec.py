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
    gate_margin: float = 0.05
    """`rsi compare`: the target category must gain at least this much accuracy."""
    gate_noise_floor: float = 0.02
    """`rsi compare`: the smallest noise band; a category's band is max(floor, seed spread)."""
    gate_min_seeds: int = 2
    """`rsi compare`: fewer paired seeds than this is refused."""
    judge_card: dict = field(default_factory=dict)
    """The judge card (`[judge] card = "judge-card.toml"`), every field; empty for a v1 spec."""
    judge_card_hash: str = ""

    def hash(self) -> str:
        """Stable over field order and formatting of the TOML file. The judge card is part of it,
        so records judged differently never compare; a v1 spec (no card) keeps its old hash."""
        data = asdict(self)
        if not self.judge_card:
            data.pop("judge_card")
            data.pop("judge_card_hash")
        blob = json.dumps(data, sort_keys=True).encode()
        return hashlib.sha256(blob).hexdigest()[:16]

    def to_dict(self) -> dict:
        return asdict(self)


def card_hash(card: dict) -> str:
    """Stable over field order and formatting of the judge card file."""
    return hashlib.sha256(json.dumps(card, sort_keys=True).encode()).hexdigest()[:16]


def load_card(path: str | Path) -> dict:
    try:
        card = tomllib.loads(Path(path).read_text())
    except FileNotFoundError:
        raise SpecError(f"no judge card at {path}") from None
    for key in ("model", "base_url", "calibration"):
        if key not in card:
            raise SpecError(f"judge card {path} is missing {key!r}")
    return card


def load_spec(path: str | Path) -> Spec:
    try:
        data = tomllib.loads(Path(path).read_text())
    except FileNotFoundError:
        raise SpecError(f"no spec at {path}") from None
    try:
        s, j, e = data["slice"], dict(data["judge"]), data["evaluator"]
        g = data.get("gate", {})
        card: dict = {}
        if "card" in j:
            card = load_card(Path(path).parent / j["card"])
            j = {"model": card["model"], "base_url": card["base_url"]}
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
            gate_margin=float(g.get("margin", 0.05)),
            gate_noise_floor=float(g.get("noise_floor", 0.02)),
            gate_min_seeds=int(g.get("min_seeds", 2)),
            judge_card=card,
            judge_card_hash=card_hash(card) if card else "",
        )
    except KeyError as err:
        raise SpecError(f"spec {path} is missing {err}") from None
    if spec.split not in {"dev", "test"}:
        raise SpecError(f"split must be dev or test, got {spec.split!r}")
    unknown = set(spec.categories) - KNOWN_CATEGORIES
    if unknown:
        raise SpecError(f"unknown categories: {sorted(unknown)}")
    if spec.gate_margin <= 0 or spec.gate_noise_floor < 0 or spec.gate_min_seeds < 1:
        raise SpecError("gate needs margin > 0, noise_floor >= 0 and min_seeds >= 1")
    if not spec.seeds or spec.personas < 1:
        raise SpecError("spec needs at least one seed and one persona")
    return spec


def with_split(spec: Spec, split: str) -> Spec:
    """The same spec on another split (for the held-out confirmation run)."""
    data = spec.to_dict()
    data["split"] = split
    return Spec(**data)
