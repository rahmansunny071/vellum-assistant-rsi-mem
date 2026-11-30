"""`rsi report`: anchor and call-site tables from synthetic records. No network."""

import json

import pytest

from rsi import cli, ledger
from rsi.record import build_record, write_record
from rsi.report import ReportError, anchors, callsites, format_markdown, load_run
from rsi.spec import load_spec, with_split

CATS = ["changing_facts", "abstention"]


@pytest.fixture
def spec(repo):
    return load_spec(repo / "rsi/eval/spec.toml")


def make(spec, rates, *, name, seeds=(0, 1), per_cat=10):
    """A record where category `cat` gets `rates[cat]` of `per_cat` questions right per run."""
    runs = []
    for persona in ("p0", "p1"):
        for seed in seeds:
            items = [
                {"question_id": f"{c}-{i}", "category": c, "right": i < rates[c]}
                for c in CATS
                for i in range(per_cat)
            ]
            runs.append({"persona": persona, "seed": seed, "items": items, "summary": {}})
    return build_record(
        spec, runs, candidate=name, parent=None, git_sha="0" * 40, run_id=name, wall_seconds=1
    )


def save(tmp_path, record, probe=None):
    root = tmp_path / "runs" / record["run_id"]
    write_record(record, root / "record.json")
    if probe is not None:
        (root / "probe.json").write_text(json.dumps(probe))
    return root


def run(record, probe=None):
    return {"record": record, "probe": probe}


def test_anchor_gap_and_flags(spec):
    small = make(spec, {"changing_facts": 3, "abstention": 8}, name="small")
    claude = make(spec, {"changing_facts": 7, "abstention": 5}, name="claude")
    rep = anchors(run(small), run(claude))
    assert rep["gap"]["changing_facts"]["gap"] == pytest.approx(0.4)
    assert rep["gap"]["changing_facts"]["role"] == "target"
    assert rep["gap"]["abstention"]["role"] == "guardrail"
    # Claude above small on the target: no flag; below on the guardrail: flagged.
    assert len(rep["flags"]) == 1 and rep["flags"][0].startswith("abstention")


def test_target_within_noise_is_flagged(spec):
    small = make(spec, {"changing_facts": 5, "abstention": 5}, name="small")
    claude = make(spec, {"changing_facts": 5, "abstention": 5}, name="claude")
    rep = anchors(run(small), run(claude))
    assert any(f.startswith("changing_facts") for f in rep["flags"])


def test_mismatched_slice_refused(spec):
    small = make(spec, {"changing_facts": 3, "abstention": 5}, name="small")
    claude = make(spec, {"changing_facts": 7, "abstention": 5}, name="claude", seeds=(0,))
    with pytest.raises(ReportError, match="seeds"):
        anchors(run(small), run(claude))
    other = make(with_split(spec, "test"), {"changing_facts": 7, "abstention": 5}, name="t")
    with pytest.raises(ReportError, match="spec_hash|split"):
        anchors(run(small), run(other))


def test_callsite_shares(spec):
    small = make(spec, {"changing_facts": 2, "abstention": 5}, name="small")
    claude = make(spec, {"changing_facts": 6, "abstention": 5}, name="claude")
    s_retro = make(spec, {"changing_facts": 5, "abstention": 5}, name="s-retro")
    c_retro = make(spec, {"changing_facts": 4, "abstention": 5}, name="c-retro")
    rep = callsites(run(small), run(claude), {"s-retro": run(s_retro), "c-retro": run(c_retro)})
    s = rep["swaps"]["s-retro"]["categories"]["changing_facts"]
    c = rep["swaps"]["c-retro"]["categories"]["changing_facts"]
    assert s["gap_closed"] == pytest.approx(0.75)
    assert c["gap_lost"] == pytest.approx(0.5)
    # No gap on abstention: no share.
    assert rep["swaps"]["s-retro"]["categories"]["abstention"]["gap_closed"] is None
    md = format_markdown(rep)
    assert "| s-retro | gap_closed |" in md and "0.750" in md


def test_callsite_name_checked(spec):
    small = make(spec, {"changing_facts": 2, "abstention": 5}, name="small")
    with pytest.raises(ReportError, match="s-"):
        callsites(run(small), run(small), {"retro": run(small)})
    with pytest.raises(ReportError, match="no swap"):
        callsites(run(small), run(small), {})


def test_cli_report_writes_files_and_ledger(spec, tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_HOME", str(tmp_path))
    monkeypatch.delenv("RSI_MLFLOW_URL", raising=False)
    probe = {"categories": {"changing_facts": {"capture_rate": 0.5, "write_rate": 0.25}}}
    small = make(spec, {"changing_facts": 2, "abstention": 5}, name="small")
    small["failures"] = {"changing_facts": {"write_miss": 3}}
    save(tmp_path, small, probe)
    save(tmp_path, make(spec, {"changing_facts": 6, "abstention": 5}, name="claude"))
    save(tmp_path, make(spec, {"changing_facts": 5, "abstention": 5}, name="sr"))
    loaded = load_run(tmp_path / "runs" / "small")
    assert loaded["probe"] == probe
    rc = cli.main(
        ["report", "callsites", "--small", "small", "--claude", "claude", "--run", "s-retro=sr"]
    )
    assert rc == 0
    out = sorted((tmp_path / "reports").iterdir())
    assert len(out) == 1
    md = (out[0] / "report.md").read_text()
    assert "0.500 / 0.250" in md and "3 / 0" in md
    lines = [json.loads(x) for x in ledger.ledger_path().read_text().splitlines()]
    assert lines[-1]["kind"] == "report"
    assert lines[-1]["params"]["swap_s-retro"] == "sr"
    assert lines[-1]["metrics"]["s-retro_gap_closed_changing_facts"] == pytest.approx(0.75)
    assert (
        cli.main(["report", "callsites", "--small", "small", "--claude", "claude", "--run", "bad"])
        == 2
    )


def test_cli_report_missing_run(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_HOME", str(tmp_path))
    assert cli.main(["report", "anchors", "--small", "nope", "--claude", "nope"]) == 2
