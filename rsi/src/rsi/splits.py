"""`rsi splits freeze | check`: keep each eval split's questions and histories for reuse.

A split here is everything one spec asks on one ConvoMem split (`dev` or `test`): per persona and
seed, the questions convomem-arena's `build_plan` picked and the history it laid out. The plan is
deterministic (seeded by persona and seed, dataset pinned by the convomem-arena version), and
freezing it makes that checkable:

- **freeze** reads `plan.json` from every build of one or more finished records of the same spec
  and split, refuses when two records disagree, and writes
  - `rsi/eval/splits/<split>-<spec hash>.json` (committed): ids only. Persona files, per seed the
    question ids, categories and evidence counts, the history's conversation ids in order, and a
    sha256 of the plan with its timestamps left out, so the content is pinned without being
    stored. No question, answer or conversation text.
  - `~/.vellum-rsi/splits/<split>-<spec hash>/` (local, never committed): the same manifest and
    each build's full `plan.json`, for later use outside `rsi eval`.
- **check** compares a record's builds with the committed manifest. `rsi eval` runs the same check
  on each build when a manifest exists for its spec, and stops on the first build whose plan
  differs.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

from rsi import paths
from rsi.diagnose import run_dirs

SPLITS_SCHEMA = 1
SPLITS_DIR = "rsi/eval/splits"


class SplitError(RuntimeError):
    pass


def manifest_name(split: str, spec_hash: str) -> str:
    return f"{split}-{spec_hash}.json"


def manifest_path(repo: Path, split: str, spec_hash: str) -> Path:
    return repo / SPLITS_DIR / manifest_name(split, spec_hash)


def store_dir(split: str, spec_hash: str, home: Path | None = None) -> Path:
    return (home or paths.rsi_home()) / "splits" / f"{split}-{spec_hash}"


def plan_digest(plan: dict) -> str:
    """sha256 of a plan with its build-time timestamps left out (they shift with the clock)."""
    body = {k: v for k, v in plan.items() if k != "history"}
    body["history"] = [
        {k: v for k, v in conv.items() if k != "created_at_ms"} for conv in plan["history"]
    ]
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode("utf-8")).hexdigest()


def plan_entry(plan: dict) -> dict:
    """The ids-only shape of one plan, as the manifest keeps it."""
    return {
        "questions": [
            {"id": q["id"], "category": q["category"], "evidence_count": q["evidence_count"]}
            for q in plan["questions"]
        ],
        "history": [conv["id"] for conv in plan["history"]],
        "plan_sha256": plan_digest(plan),
    }


def _read_plan(run_dir: Path) -> dict:
    path = run_dir / "plan.json"
    if not path.is_file():
        raise SplitError(f"{run_dir} has no plan.json")
    return json.loads(path.read_text())


def _record(run_root: Path) -> dict:
    return json.loads((run_root / "record.json").read_text())


def build_manifest(run_roots: list[Path]) -> tuple[dict, dict[tuple[str, int], Path]]:
    """The manifest of one split from finished records, and each build's plan file."""
    if not run_roots:
        raise SplitError("no records given")
    first = _record(run_roots[0])
    builds: dict[str, dict[str, dict]] = {}
    plans: dict[tuple[str, int], Path] = {}
    for root in run_roots:
        record = _record(root)
        for key in ("spec_hash", "split", "seeds"):
            if record.get(key) != first.get(key):
                raise SplitError(
                    f"{root.name} has a different {key} from {run_roots[0].name}: "
                    f"{record.get(key)!r} vs {first.get(key)!r}"
                )
        for _, seed, run_dir in run_dirs(root):
            plan = _read_plan(run_dir)
            persona = plan["persona_file"]
            entry = plan_entry(plan)
            known = builds.setdefault(persona, {}).get(str(seed))
            if known is not None and known != entry:
                raise SplitError(
                    f"{root.name}: the plan of {persona} seed {seed} differs from another record's"
                )
            builds[persona][str(seed)] = entry
            plans.setdefault((persona, seed), run_dir / "plan.json")
    want = len(first.get("personas", [])) * len(first.get("seeds", []))
    have = sum(len(by_seed) for by_seed in builds.values())
    if have != want:
        raise SplitError(f"found plans for {have} builds, the records ask for {want}")
    spec = first.get("spec", {})
    manifest = {
        "schema": SPLITS_SCHEMA,
        "split": first["split"],
        "spec_hash": first["spec_hash"],
        "convomem_arena_version": spec.get("convomem_arena_version"),
        "judge_card_hash": spec.get("judge_card_hash") or None,
        "slice": {
            k: spec.get(k)
            for k in ("categories", "personas", "per_category", "history_size", "max_evidence")
        },
        "seeds": first["seeds"],
        "records": sorted(_record(r)["run_id"] for r in run_roots),
        "builds": {p: dict(sorted(builds[p].items())) for p in sorted(builds)},
    }
    return manifest, plans


def freeze(
    run_roots: list[Path], repo: Path, *, home: Path | None = None, force: bool = False
) -> tuple[Path, Path]:
    """Write the committed ids-only manifest and the local copy with full plans."""
    manifest, plans = build_manifest(run_roots)
    path = manifest_path(repo, manifest["split"], manifest["spec_hash"])
    if path.exists() and not force:
        old = json.loads(path.read_text())
        if old["builds"] != manifest["builds"]:
            raise SplitError(f"{path} exists with different plans (pass --force to replace it)")
        manifest["records"] = sorted(set(old.get("records", [])) | set(manifest["records"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(manifest, indent=1) + "\n"
    path.write_text(text)
    local = store_dir(manifest["split"], manifest["spec_hash"], home)
    (local / "plans").mkdir(parents=True, exist_ok=True)
    (local / "manifest.json").write_text(text)
    for (persona, seed), plan_file in plans.items():
        shutil.copyfile(plan_file, local / "plans" / f"{paths.safe_name(persona)}-s{seed}.json")
    return path, local


def load_manifest(repo: Path, split: str, spec_hash: str) -> dict | None:
    path = manifest_path(repo, split, spec_hash)
    return json.loads(path.read_text()) if path.is_file() else None


def check_build(manifest: dict, run_dir: Path) -> None:
    """Raise unless the build's plan matches the frozen one for its persona and seed."""
    plan = _read_plan(run_dir)
    persona, seed = plan["persona_file"], str(plan["seed"])
    frozen = manifest["builds"].get(persona, {}).get(seed)
    if frozen is None:
        raise SplitError(f"{persona} seed {seed} is not in the frozen {manifest['split']} split")
    if plan_entry(plan) != frozen:
        raise SplitError(
            f"{run_dir.parent.name}: its plan differs from the frozen {manifest['split']} split "
            f"({manifest_name(manifest['split'], manifest['spec_hash'])})"
        )


def check(run_root: Path, repo: Path) -> int:
    """Check every build of a record; the number checked. Raises when no manifest exists."""
    record = _record(run_root)
    manifest = load_manifest(repo, record["split"], record["spec_hash"])
    if manifest is None:
        raise SplitError(
            f"no frozen split {manifest_name(record['split'], record['spec_hash'])} in "
            f"{SPLITS_DIR}; run `rsi splits freeze` first"
        )
    runs = run_dirs(run_root)
    for _, _, run_dir in runs:
        check_build(manifest, run_dir)
    return len(runs)
