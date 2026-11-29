import json
from pathlib import Path

import pytest

from rsi import cli
from rsi.candidate import CandidateError, load_candidate


def write(folder: Path, toml: str, files: dict[str, str] | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "candidate.toml").write_text(toml)
    for name, text in (files or {}).items():
        (folder / name).write_text(text)
    return folder


SELECTOR = """
id = "selector-v2"
parent = "baseline"
[prompts]
selector = "selector.md"
[config]
"memory.v3.laneSize" = 12
"""


def test_read_path_candidate(tmp_path):
    c = load_candidate(write(tmp_path / "c", SELECTOR, {"selector.md": "Pick sections.\n"}))
    assert c.id == "selector-v2" and c.parent == "baseline"
    assert not c.write_path
    assert c.surfaces == ["selector", "config"]
    args = c.overlay_args()
    src = (tmp_path / "c" / "selector.md").resolve()
    assert args == [
        "--workspace-file",
        f"{src}=rsi-candidate/selector-v2/selector.md",
        "--config",
        'memory.v3.selectorPromptPath="rsi-candidate/selector-v2/selector.md"',
        "--config",
        "memory.v3.laneSize=12",
    ]
    meta = c.meta()
    assert "Pick sections" not in json.dumps(meta)
    assert len(meta["prompts"]["selector"]) == 64


def test_write_path_candidates(tmp_path):
    c = load_candidate(
        write(
            tmp_path / "a",
            'id = "c1"\n[prompts]\nconsolidation = "c.md"\n',
            {"c.md": "Consolidate {{CUTOFF}}\n"},
        )
    )
    assert c.write_path
    c = load_candidate(write(tmp_path / "b", 'id = "c2"\n[config]\n"memory.substrate.k" = 3\n'))
    assert c.write_path


@pytest.mark.parametrize(
    "toml,files,match",
    [
        ('id = "baseline"\n[config]\n"memory.v3.k" = 1\n', {}, "id"),
        ('id = "Bad Id"\n[config]\n"memory.v3.k" = 1\n', {}, "id"),
        ('id = "x"\n', {}, "at least one"),
        ('id = "x"\nfoo = 1\n[config]\n"memory.v3.k" = 1\n', {}, "unknown fields"),
        ('id = "x"\n[prompts]\nsoul = "s.md"\n', {"s.md": "x"}, "surface"),
        ('id = "x"\n[prompts]\nselector = "../s.md"\n', {}, "file name"),
        ('id = "x"\n[prompts]\nselector = "s.md"\n', {}, "missing"),
        ('id = "x"\n[prompts]\nselector = "s.md"\n', {"s.md": ""}, "empty"),
        ('id = "x"\n[config]\n"llm.defaultProvider" = "anthropic"\n', {}, "outside memory"),
        ('id = "x"\n[config]\n"memory.retrospective.enabled" = true\n', {}, "harness"),
        ('id = "x"\n[config]\n"memory.v3.selectorPromptPath" = "a"\n', {}, "prompts"),
        ('id = "x"\n[config]\n"memory.v2.consolidation_prompt_path" = "a"\n', {}, "prompts"),
        ('id = "x"\n[config.memory]\nv3 = 1\n', {}, "outside memory"),
        ("id = ", {}, "candidate.toml"),
    ],
)
def test_bad_candidates(tmp_path, toml, files, match):
    with pytest.raises(CandidateError, match=match):
        load_candidate(write(tmp_path / "c", toml, files))


def test_symlinked_prompt_refused(tmp_path):
    secret = tmp_path / "elsewhere.md"
    secret.write_text("x")
    folder = write(tmp_path / "c", 'id = "x"\n[prompts]\nselector = "s.md"\n')
    (folder / "s.md").symlink_to(secret)
    with pytest.raises(CandidateError, match="symlink"):
        load_candidate(folder)


def test_missing_folder(tmp_path):
    with pytest.raises(CandidateError, match="no candidate.toml"):
        load_candidate(tmp_path / "nope")


def _eval_args(tmp_path, *extra):
    return cli.build_parser().parse_args(["eval", "--instance", "i", "--source", ".", *extra])


def test_runner_needs_clean_bundle(tmp_path):
    args = _eval_args(tmp_path, "--clean-bundle", str(tmp_path / "none.vbundle"))
    with pytest.raises(CandidateError, match="clean bundle"):
        cli.make_runner(args, None)


def test_runner_carries_overlay_and_write_signature(tmp_path):
    bundle = tmp_path / "clean.vbundle"
    bundle.write_text("x")
    args = _eval_args(tmp_path, "--clean-bundle", str(bundle))
    r = cli.make_runner(args, None)
    assert r.clean_bundle == bundle and r.cache is not None and r.extra_args == []
    assert r.write_signature == {}
    read = load_candidate(write(tmp_path / "r", SELECTOR, {"selector.md": "x"}))
    assert cli.make_runner(args, read).write_signature == {}
    assert not cli.make_runner(args, read).store_snapshots
    assert cli.make_runner(args, None).store_snapshots
    write_c = load_candidate(
        write(tmp_path / "w", 'id = "w"\n[config]\n"memory.substrate.k" = 1\n')
    )
    r = cli.make_runner(args, write_c)
    assert r.write_signature == {"prompts": {}, "config": {"memory.substrate.k": 1}}
    assert r.store_snapshots
    assert r.extra_args == ["--config", "memory.substrate.k=1"]
    off = _eval_args(tmp_path, "--clean-bundle", str(bundle), "--no-snapshot-cache")
    assert cli.make_runner(off, None).cache is None


def test_runner_passes_clean_bundle_to_vellum_eval(tmp_path, monkeypatch):
    from rsi.runner import VellumEvalRunner
    from rsi.spec import load_spec

    calls = []
    monkeypatch.setattr("subprocess.run", lambda args, check: calls.append(args))
    out = tmp_path / "out"
    (out / "r1").mkdir(parents=True)
    (out / "r1" / "summary.json").write_text("{}")
    r = VellumEvalRunner(
        source=Path("."),
        instance="i",
        command=["ve"],
        clean_bundle=tmp_path / "b.vbundle",
        extra_args=["--config", "memory.v3.k=1"],
    )
    spec = load_spec(Path(__file__).resolve().parents[1] / "eval" / "spec.toml")
    assert r.run(spec, "p.json", 0, out) == out / "r1"
    argv = calls[0]
    assert argv[argv.index("--baseline") + 1] == str(tmp_path / "b.vbundle")
    assert argv[-2:] == ["--config", "memory.v3.k=1"]
