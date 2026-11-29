"""`rsi compare`: does a candidate record beat the baseline record?

Rules (`docs/vellum-rsi-plan.md` 3.3):

- Both records come from the same spec (same `spec_hash`), or the comparison is refused.
- Questions are paired by (persona, seed, question id); only pairs present in both records count.
- Fewer paired seeds than the spec's `gate_min_seeds` is refused: one seed can't separate signal
  from noise.
- Each category's noise band is max(`gate_noise_floor`, the spread of the baseline's per-seed
  accuracy). PROMOTE when the target category gains at least max(`gate_margin`, its own noise band)
  and no other category drops by more than its noise band.
- Every category the baseline scored must still have paired questions in the candidate.
- A PROMOTE on `dev` still needs one `--split test` run before the change is kept.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from rsi.record import accuracy_table
from rsi.spec import Spec


class CompareError(ValueError):
    """The two records can't be compared."""


@dataclass
class CategoryDelta:
    category: str
    n: int
    baseline: float
    candidate: float
    delta: float
    noise_band: float


@dataclass
class Verdict:
    decision: str
    """PROMOTE or REJECT."""
    target: str
    reasons: list[str]
    categories: list[CategoryDelta]
    paired: int
    seeds: list[int]
    split: str
    needs_test_confirmation: bool
    unpaired: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _key(item: dict) -> tuple:
    return (item["persona"], item["seed"], item["question_id"])


def noise_band(baseline: dict, category: str, floor: float) -> float:
    """Max minus min of the baseline's per-seed accuracy for `category`, at least `floor`."""
    accs = [
        seed_table[category]
        for seed_table in baseline.get("per_seed", {}).values()
        if seed_table.get(category) is not None
    ]
    spread = max(accs) - min(accs) if len(accs) > 1 else 0.0
    return max(floor, spread)


def compare(baseline: dict, candidate: dict, target: str) -> Verdict:
    if baseline["spec_hash"] != candidate["spec_hash"]:
        raise CompareError(
            f"spec hashes differ (baseline {baseline['spec_hash']}, "
            f"candidate {candidate['spec_hash']}): the records used different evaluators"
        )
    spec = baseline["spec"]
    for name, rec in (("baseline", baseline), ("candidate", candidate)):
        if Spec(**rec["spec"]).hash() != rec["spec_hash"]:
            raise CompareError(f"the {name} record's spec doesn't match its spec_hash (edited?)")
    if target not in spec["categories"]:
        raise CompareError(f"target {target!r} is not one of the spec's {spec['categories']}")
    base_items = {_key(it): it for it in baseline["items"]}
    cand_items = {_key(it): it for it in candidate["items"]}
    paired_keys = sorted(base_items.keys() & cand_items.keys())
    seeds = sorted({k[1] for k in paired_keys})
    min_seeds = int(spec.get("gate_min_seeds", 2))
    if len(seeds) < min_seeds:
        raise CompareError(f"only {len(seeds)} paired seed(s); the gate needs {min_seeds}")
    base_table = accuracy_table([base_items[k] for k in paired_keys])
    cand_table = accuracy_table([cand_items[k] for k in paired_keys])
    if target not in base_table:
        raise CompareError(f"no paired questions in the target category {target!r}")
    missing = {it["category"] for it in baseline["items"]} - set(base_table)
    if missing:
        raise CompareError(f"no paired questions in {sorted(missing)}: the candidate skipped them")

    margin = float(spec.get("gate_margin", 0.05))
    floor = float(spec.get("gate_noise_floor", 0.02))
    deltas = []
    reasons = []
    promote = True
    for cat in sorted(base_table):
        b, c = base_table[cat]["accuracy"], cand_table[cat]["accuracy"]
        band = noise_band(baseline, cat, floor)
        d = CategoryDelta(cat, base_table[cat]["n"], b, c, round(c - b, 6), band)
        deltas.append(d)
        if cat == target:
            need = max(margin, band)
            if d.delta < need:
                promote = False
                reasons.append(
                    f"{cat} gained {d.delta:+.3f}, it needs {need:+.3f} "
                    f"(margin {margin:.3f}, noise band {band:.3f})"
                )
            else:
                reasons.append(f"{cat} gained {d.delta:+.3f} (needed {need:+.3f})")
        elif d.delta < -band:
            promote = False
            reasons.append(f"{cat} dropped {d.delta:+.3f}, beyond its noise band {band:.3f}")
    unpaired = {
        "baseline_only": len(base_items.keys() - cand_items.keys()),
        "candidate_only": len(cand_items.keys() - base_items.keys()),
    }
    return Verdict(
        decision="PROMOTE" if promote else "REJECT",
        target=target,
        reasons=reasons,
        categories=deltas,
        paired=len(paired_keys),
        seeds=seeds,
        split=baseline["split"],
        needs_test_confirmation=promote and baseline["split"] == "dev",
        unpaired=unpaired,
    )


def format_verdict(v: Verdict) -> str:
    lines = [
        f"{v.decision}  target {v.target}  split {v.split}  paired {v.paired}  seeds {v.seeds}"
    ]
    for d in v.categories:
        mark = "*" if d.category == v.target else " "
        lines.append(
            f" {mark}{d.category:<22} {d.baseline:.3f} -> {d.candidate:.3f}  "
            f"{d.delta:+.3f}  (n {d.n}, noise {d.noise_band:.3f})"
        )
    lines += [f"  - {r}" for r in v.reasons]
    if any(v.unpaired.values()):
        lines.append(f"  unpaired questions ignored: {v.unpaired}")
    if v.needs_test_confirmation:
        lines.append("  next: confirm with one `rsi eval --split test` run before keeping it")
    return "\n".join(lines)
