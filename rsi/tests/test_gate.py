import json

import pytest

from rsi import baseline, cli
from rsi.gate import CompareError, compare, noise_band
from rsi.record import build_record, write_record
from rsi.spec import load_spec, with_split

CATS = ["changing_facts", "abstention"]


def make(spec, right, *, seeds=(0, 1, 2), personas=("p0", "p1"), per_cat=10, name="c"):
    """A record where `right(cat, persona, seed, i)` decides each verdict."""
    runs = []
    for persona in personas:
        for seed in seeds:
            items = [
                {
                    "question_id": f"{cat}-{i}",
                    "category": cat,
                    "right": right(cat, persona, seed, i),
                }
                for cat in CATS
                for i in range(per_cat)
            ]
            runs.append({"persona": persona, "seed": seed, "items": items, "summary": {}})
    return build_record(
        spec, runs, candidate=name, parent=None, git_sha="0" * 40, run_id=name, wall_seconds=1
    )


@pytest.fixture
def spec(repo):
    return load_spec(repo / "rsi/eval/spec.toml")


def base_right(cat, persona, seed, i):
    return i < 5  # 50% everywhere, no seed spread


def test_clear_win(spec):
    base = make(spec, base_right, name="base")
    cand = make(spec, lambda c, p, s, i: i < (7 if c == "changing_facts" else 5))
    v = compare(base, cand, "changing_facts")
    assert v.decision == "PROMOTE"
    assert v.needs_test_confirmation
    by = {d.category: d for d in v.categories}
    assert by["changing_facts"].delta == pytest.approx(0.2)
    assert by["abstention"].delta == 0


def test_gain_below_margin_rejected(spec):
    base = make(spec, base_right)
    # +1 of 60 questions is +0.017, under the 0.05 margin.
    cand = make(
        spec, lambda c, p, s, i: i < 5 or (c == "changing_facts" and (p, s, i) == ("p0", 0, 5))
    )
    v = compare(base, cand, "changing_facts")
    assert v.decision == "REJECT"
    assert "needs" in v.reasons[0]


def test_regression_elsewhere_rejected(spec):
    base = make(spec, base_right)
    cand = make(spec, lambda c, p, s, i: i < (8 if c == "changing_facts" else 3))
    v = compare(base, cand, "changing_facts")
    assert v.decision == "REJECT"
    assert any("abstention dropped" in r for r in v.reasons)


def test_drop_within_noise_band_allowed(spec):
    # Baseline abstention varies by seed (0.3 to 0.7), so a 0.1 drop is noise.
    base = make(spec, lambda c, p, s, i: i < (3 + 2 * s if c == "abstention" else 5))
    assert noise_band(base, "abstention", 0.02) == pytest.approx(0.4)
    cand = make(
        spec,
        lambda c, p, s, i: i < (8 if c == "changing_facts" else (3 + 2 * s) - (s == 1)),
    )
    v = compare(base, cand, "changing_facts")
    assert v.decision == "PROMOTE", v.reasons


def test_mismatched_spec_refused(spec):
    base = make(spec, base_right)
    other = make(with_split(spec, "test"), base_right)
    with pytest.raises(CompareError, match="spec hashes differ"):
        compare(base, other, "changing_facts")


def test_too_few_seeds_refused(spec):
    base = make(spec, base_right, seeds=(0,))
    cand = make(spec, lambda *a: True, seeds=(0,))
    with pytest.raises(CompareError, match="paired seed"):
        compare(base, cand, "changing_facts")


def test_only_paired_questions_count(spec):
    base = make(spec, base_right, seeds=(0, 1, 2))
    cand = make(spec, lambda c, p, s, i: i < 8, seeds=(1, 2))
    v = compare(base, cand, "changing_facts")
    assert v.seeds == [1, 2]
    assert v.unpaired == {"baseline_only": 40, "candidate_only": 0}


def test_unknown_target_refused(spec):
    base = make(spec, base_right)
    with pytest.raises(CompareError):
        compare(base, base, "preferences")


def test_errors_count_as_wrong_in_gate(spec):
    base = make(spec, base_right)
    cand = make(spec, lambda c, p, s, i: None if c == "changing_facts" else i < 5)
    assert compare(base, cand, "changing_facts").decision == "REJECT"


def test_baseline_set_and_rollback(spec, tmp_path):
    home = tmp_path / "home"
    a = write_record(make(spec, base_right, name="a"), tmp_path / "a" / "record.json")
    b = write_record(make(spec, base_right, name="b"), tmp_path / "b" / "record.json")
    with pytest.raises(baseline.BaselineError):
        baseline.current(home)
    baseline.set_baseline(a, home)
    baseline.set_baseline(b, home)
    assert baseline.current(home) == b.resolve()
    state = baseline.rollback(home)
    assert baseline.current(home) == a.resolve()
    assert state["history"] == []
    with pytest.raises(baseline.BaselineError):
        baseline.rollback(home)


def test_baseline_refuses_test_split_and_other_spec(spec, tmp_path):
    home = tmp_path / "home"
    t = write_record(make(with_split(spec, "test"), base_right), tmp_path / "t.json")
    with pytest.raises(baseline.BaselineError, match="dev record"):
        baseline.set_baseline(t, home)
    a = write_record(make(spec, base_right), tmp_path / "a.json")
    baseline.set_baseline(a, home)
    other = spec.__class__(**{**spec.to_dict(), "history_size": 99})
    o = write_record(make(other, base_right), tmp_path / "o.json")
    with pytest.raises(baseline.BaselineError, match="different spec"):
        baseline.set_baseline(o, home)


def test_cli_compare_exit_codes(spec, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RSI_HOME", str(tmp_path / "home"))
    a = write_record(make(spec, base_right, name="a"), tmp_path / "a.json")
    win = write_record(make(spec, lambda c, p, s, i: i < 8), tmp_path / "w.json")
    assert cli.main(["compare", "--candidate", str(win), "--target", "abstention"]) == 2
    assert cli.main(["baseline", "set", str(a)]) == 0
    assert cli.main(["compare", "--candidate", str(win), "--target", "abstention"]) == 0
    assert cli.main(["compare", "--candidate", str(a), "--target", "abstention", "--json"]) == 1
    out = capsys.readouterr().out
    assert json.loads(out[out.rindex('{\n "decision"') :])["decision"] == "REJECT"


def test_target_gain_inside_its_noise_band_rejected(spec):
    # Baseline changing_facts spreads 0.3 to 0.7 by seed; a +0.2 gain is noise.
    base = make(spec, lambda c, p, s, i: i < (3 + 2 * s if c == "changing_facts" else 5))
    cand = make(spec, lambda c, p, s, i: i < (5 + 2 * s if c == "changing_facts" else 5))
    v = compare(base, cand, "changing_facts")
    assert v.decision == "REJECT"
    assert "noise band 0.400" in v.reasons[0]


def test_skipped_category_refused(spec):
    base = make(spec, base_right)
    cand = make(spec, lambda *a: True)
    cand["items"] = [it for it in cand["items"] if it["category"] != "abstention"]
    with pytest.raises(CompareError, match="skipped"):
        compare(base, cand, "changing_facts")


def test_edited_spec_refused(spec):
    base = make(spec, base_right)
    cand = make(spec, lambda *a: True)
    cand["spec"]["gate_margin"] = 0.001
    with pytest.raises(CompareError, match="edited"):
        compare(base, cand, "changing_facts")


def test_cli_missing_record_is_refused_not_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_HOME", str(tmp_path))
    args = [
        "compare",
        "--baseline",
        str(tmp_path / "nope.json"),
        "--candidate",
        "x",
        "--target",
        "a",
    ]
    assert cli.main(args) == 2
