from pathlib import Path

import pytest

from rsi.spec import SpecError, load_spec, with_split


def test_repo_spec_loads():
    spec = load_spec(Path(__file__).resolve().parents[1] / "eval" / "spec.toml")
    assert spec.split == "dev"
    assert spec.seeds


def test_hash_changes_with_any_setting(repo):
    spec = load_spec(repo / "rsi/eval/spec.toml")
    assert spec.hash() == load_spec(repo / "rsi/eval/spec.toml").hash()
    assert with_split(spec, "test").hash() != spec.hash()
    text = (repo / "rsi/eval/spec.toml").read_text()
    for old, new in [("history_size = 8", "history_size = 9"), ('"fake-judge"', '"other"')]:
        p = repo / "other.toml"
        p.write_text(text.replace(old, new))
        assert load_spec(p).hash() != spec.hash()


def test_hash_ignores_formatting(repo, tmp_path):
    text = (repo / "rsi/eval/spec.toml").read_text()
    p = tmp_path / "s.toml"
    p.write_text("# comment\n" + text.replace("seeds = [0, 1]", "seeds = [ 0,1 ]"))
    assert load_spec(p).hash() == load_spec(repo / "rsi/eval/spec.toml").hash()


@pytest.mark.parametrize(
    "old,new",
    [
        ('split = "dev"', 'split = "train"'),
        ('"abstention"', '"nonsense"'),
        ("seeds = [0, 1]", "seeds = []"),
        ('model = "fake-judge"\n', ""),
    ],
)
def test_bad_specs_refused(repo, tmp_path, old, new):
    p = tmp_path / "bad.toml"
    p.write_text((repo / "rsi/eval/spec.toml").read_text().replace(old, new))
    with pytest.raises(SpecError):
        load_spec(p)


def test_missing_spec(tmp_path):
    with pytest.raises(SpecError):
        load_spec(tmp_path / "nope.toml")
