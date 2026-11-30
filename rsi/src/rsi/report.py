"""`rsi report`: the anchor and per-call-site tables (`docs/memory-gameplan.md` phases 1 and 2).

`anchors` puts the small-model anchor next to the Claude anchor: accuracy per category, the gap
(Claude minus small) per target category, the per-seed spread, the probe's capture and write rates
and the failure labels of each run. `callsites` adds the swap runs from `rsi callsites plan`:

- an `s-<group>` run (small everywhere, Claude on that group) reports the share of the anchor gap
  it closes: (acc_s - acc_small) / (acc_claude - acc_small);
- a `c-<group>` run (Claude everywhere, small on that group) reports the share it loses:
  (acc_claude - acc_c) / (acc_claude - acc_small).

A share is left out when the anchor gap is within the noise band, since dividing by noise says
nothing. The noise band of a category is the larger of the two runs' bands from `rsi.gate`.
Reports read records, never questions or answers, so they hold aggregate numbers only.
"""

from __future__ import annotations

import json
from pathlib import Path

from rsi.gate import noise_band
from rsi.record import load_record

REPORT_SCHEMA = 1
TARGETS = ("user_facts", "changing_facts", "preferences")
GUARDRAIL = "abstention"
SWAP_PREFIXES = {"s-": "closed", "c-": "lost"}


class ReportError(ValueError):
    """The runs can't go in one report (different spec, split, personas or seeds)."""


def load_run(run_root: Path) -> dict:
    """A run's record plus its `probe.json` when `rsi probe` wrote one."""
    record = load_record(run_root / "record.json")
    probe_path = run_root / "probe.json"
    probe = json.loads(probe_path.read_text()) if probe_path.exists() else None
    return {"record": record, "probe": probe}


def _check_comparable(runs: dict[str, dict]) -> dict:
    """The shared spec of `runs`; raises when any run used a different slice."""
    names = list(runs)
    first = runs[names[0]]["record"]
    for name in names[1:]:
        rec = runs[name]["record"]
        for key in ("spec_hash", "split", "personas", "seeds"):
            if rec.get(key) != first.get(key):
                raise ReportError(
                    f"{name} ({rec['run_id']}) has a different {key} from {names[0]} "
                    f"({first['run_id']}): {rec.get(key)!r} vs {first.get(key)!r}"
                )
    return first.get("spec", {})


def _acc(record: dict, cat: str) -> float | None:
    row = record["categories"].get(cat)
    return None if row is None else row["accuracy"]


def _sub(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else round(a - b, 4)


def _round(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


def _run_summary(run: dict, categories: list[str]) -> dict:
    record = run["record"]
    probe = run["probe"] or {}
    probe_cats = probe.get("categories", {})
    return {
        "run_id": record["run_id"],
        "candidate": record.get("candidate"),
        "overall": _round(record["overall"]["accuracy"]),
        "accuracy": {c: _round(_acc(record, c)) for c in categories},
        "per_seed": {
            seed: {c: _round(table.get(c)) for c in categories}
            for seed, table in sorted(record.get("per_seed", {}).items())
        },
        "probe": {
            c: {k: probe_cats[c].get(k) for k in ("capture_rate", "write_rate")}
            for c in categories
            if c in probe_cats
        },
        "failures": record.get("failures", {}),
    }


def anchors(small: dict, claude: dict) -> dict:
    """The anchor table: both runs and the per-category gap, with flags."""
    spec = _check_comparable({"small": small, "claude": claude})
    categories = list(spec.get("categories") or sorted(small["record"]["categories"]))
    floor = float(spec.get("gate_noise_floor", 0.02))
    rows = {}
    flags = []
    for cat in categories:
        gap = _sub(_acc(claude["record"], cat), _acc(small["record"], cat))
        band = round(
            max(
                noise_band(small["record"], cat, floor),
                noise_band(claude["record"], cat, floor),
            ),
            4,
        )
        role = "target" if cat in TARGETS else "guardrail" if cat == GUARDRAIL else "other"
        rows[cat] = {"role": role, "gap": gap, "noise_band": band}
        if gap is None:
            flags.append(f"{cat}: no accuracy in one of the anchors")
        elif role == "target" and gap <= band:
            flags.append(f"{cat}: Claude is not above small beyond noise ({gap:+.3f}, band {band})")
        elif role == "guardrail" and gap < -band:
            flags.append(f"{cat}: Claude is below small beyond noise ({gap:+.3f}, band {band})")
    record = small["record"]
    return {
        "schema": REPORT_SCHEMA,
        "kind": "anchors",
        "split": record["split"],
        "spec_hash": record["spec_hash"],
        "personas": len(record["personas"]),
        "seeds": record["seeds"],
        "categories": categories,
        "runs": {
            "small": _run_summary(small, categories),
            "claude": _run_summary(claude, categories),
        },
        "gap": rows,
        "overall_gap": _sub(claude["record"]["overall"]["accuracy"], record["overall"]["accuracy"]),
        "flags": flags,
    }


def _swap_kind(name: str) -> str:
    for prefix, kind in SWAP_PREFIXES.items():
        if name.startswith(prefix) and len(name) > len(prefix):
            return kind
    raise ReportError(f"swap run name {name!r} must start with 's-' or 'c-' (e.g. s-retro)")


def callsites(small: dict, claude: dict, swaps: dict[str, dict]) -> dict:
    """The anchor table plus, per swap run, the share of each target gap it closes or loses."""
    if not swaps:
        raise ReportError("no swap runs given")
    kinds = {name: _swap_kind(name) for name in swaps}
    _check_comparable({"small": small, "claude": claude, **swaps})
    report = anchors(small, claude)
    report["kind"] = "callsites"
    report["swaps"] = {}
    for name, run in sorted(swaps.items()):
        kind = kinds[name]
        record = run["record"]
        anchor = small["record"] if kind == "closed" else claude["record"]
        share = {}
        for cat in report["categories"]:
            acc = _acc(record, cat)
            gap = report["gap"][cat]["gap"]
            band = report["gap"][cat]["noise_band"]
            value = None
            if acc is not None and gap is not None and gap > band:
                moved = (
                    acc - _acc(small["record"], cat)
                    if kind == "closed"
                    else _acc(claude["record"], cat) - acc
                )
                value = round(moved / gap, 4)
            share[cat] = {
                "accuracy": _round(acc),
                "delta_vs_anchor": _sub(acc, _acc(anchor, cat)),
                f"gap_{kind}": value,
            }
        report["swaps"][name] = {
            "run_id": record["run_id"],
            "candidate": record.get("candidate"),
            "measures": f"gap_{kind}",
            "overall": _round(record["overall"]["accuracy"]),
            "categories": share,
        }
    return report


def _fmt(x: float | None, signed: bool = False) -> str:
    if x is None:
        return "-"
    return f"{x:+.3f}" if signed else f"{x:.3f}"


def format_markdown(report: dict) -> str:
    small = report["runs"]["small"]
    claude = report["runs"]["claude"]
    cats = report["categories"]
    lines = [
        f"# rsi report: {report['kind']}",
        "",
        f"Split `{report['split']}`, spec `{report['spec_hash']}`, {report['personas']} personas, "
        f"seeds {report['seeds']}. Small run `{small['run_id']}`, Claude run `{claude['run_id']}`.",
        "",
        "| category | role | small | Claude | gap | noise band |",
        "|---|---|---|---|---|---|",
    ]
    for c in cats:
        g = report["gap"][c]
        lines.append(
            f"| {c} | {g['role']} | {_fmt(small['accuracy'][c])} | {_fmt(claude['accuracy'][c])} "
            f"| {_fmt(g['gap'], True)} | {g['noise_band']:.3f} |"
        )
    lines.append(
        f"| overall | | {_fmt(small['overall'])} | {_fmt(claude['overall'])} "
        f"| {_fmt(report['overall_gap'], True)} | |"
    )
    lines += ["", "## Probe (capture rate / write rate)", "", "| category | small | Claude |"]
    lines.append("|---|---|---|")
    for c in cats:
        cells = []
        for run in (small, claude):
            p = run["probe"].get(c)
            cells.append(
                "-" if not p else f"{_fmt(p.get('capture_rate'))} / {_fmt(p.get('write_rate'))}"
            )
        lines.append(f"| {c} | {cells[0]} | {cells[1]} |")
    labels = sorted({lab for run in (small, claude) for t in run["failures"].values() for lab in t})
    if labels:
        lines += ["", "## Failure labels (small / Claude)", ""]
        lines.append("| category | " + " | ".join(labels) + " |")
        lines.append("|---|" + "---|" * len(labels))
        for c in cats:
            s = small["failures"].get(c, {})
            k = claude["failures"].get(c, {})
            cells = [f"{s.get(lab, 0)} / {k.get(lab, 0)}" for lab in labels]
            lines.append(f"| {c} | " + " | ".join(cells) + " |")
    lines += ["", "## Per-seed accuracy (small / Claude)", ""]
    lines.append("| seed | " + " | ".join(cats) + " |")
    lines.append("|---|" + "---|" * len(cats))
    for seed in small["per_seed"]:
        s = small["per_seed"][seed]
        k = claude["per_seed"].get(seed, {})
        cells = [f"{_fmt(s.get(c))} / {_fmt(k.get(c))}" for c in cats]
        lines.append(f"| {seed} | " + " | ".join(cells) + " |")
    if report.get("swaps"):
        lines += ["", "## Call-site swaps", ""]
        lines.append(
            "`s-` runs: share of the gap closed by moving that group to Claude. "
            "`c-` runs: share lost by moving it to the small model. `-` where the anchor gap is "
            "within noise."
        )
        lines += ["", "| run | measures | " + " | ".join(cats) + " | overall |"]
        lines.append("|---|---|" + "---|" * (len(cats) + 1))
        for name, sw in report["swaps"].items():
            m = sw["measures"]
            cells = [
                f"{_fmt(sw['categories'][c]['accuracy'])} ({_fmt(sw['categories'][c][m])})"
                for c in cats
            ]
            lines.append(f"| {name} | {m} | " + " | ".join(cells) + f" | {_fmt(sw['overall'])} |")
    if report["flags"]:
        lines += ["", "## Flags", ""] + [f"- {f}" for f in report["flags"]]
    return "\n".join(lines) + "\n"


def write_report(report: dict, out: Path) -> tuple[Path, Path]:
    out.mkdir(parents=True, exist_ok=True)
    js = out / "report.json"
    md = out / "report.md"
    js.write_text(json.dumps(report, indent=1))
    md.write_text(format_markdown(report))
    return js, md


def metrics(report: dict) -> dict[str, float]:
    """Ledger metrics: anchor accuracy and gap per category, and each swap's share."""
    out: dict[str, float] = {}
    for c in report["categories"]:
        for side in ("small", "claude"):
            v = report["runs"][side]["accuracy"][c]
            if v is not None:
                out[f"{side}_{c}"] = v
        if report["gap"][c]["gap"] is not None:
            out[f"gap_{c}"] = report["gap"][c]["gap"]
    for name, sw in report.get("swaps", {}).items():
        for c, row in sw["categories"].items():
            v = row[sw["measures"]]
            if v is not None:
                out[f"{name}_{sw['measures']}_{c}"] = v
    return out
