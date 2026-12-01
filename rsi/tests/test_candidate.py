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


def test_credentials_reach_vellum_eval(tmp_path, monkeypatch):
    from rsi.runner import VellumEvalRunner
    from rsi.spec import load_spec

    monkeypatch.setenv("RSI_HOME", str(tmp_path / "home"))
    bundle = tmp_path / "clean.vbundle"
    bundle.write_text("x")
    args = _eval_args(tmp_path, "--clean-bundle", str(bundle), "--credential", "a:b=/f")
    assert cli.make_runner(args, None).credentials == ["a:b=/f"]
    token = tmp_path / "home" / "claude-token"
    token.parent.mkdir()
    token.write_text("t")
    assert cli.make_runner(args, None).credentials == [
        "a:b=/f",
        f"acp:claude_oauth_token={token}",
    ]
    own = _eval_args(tmp_path, "--credential", "acp:claude_oauth_token=/mine")
    assert cli.credential_args(own) == ["acp:claude_oauth_token=/mine"]

    calls = []
    monkeypatch.setattr("subprocess.run", lambda args, check: calls.append(args))
    out = tmp_path / "out"
    (out / "r1").mkdir(parents=True)
    (out / "r1" / "summary.json").write_text("{}")
    r = VellumEvalRunner(source=Path("."), instance="i", command=["ve"], credentials=["a:b=/f"])
    spec = load_spec(Path(__file__).resolve().parents[1] / "eval" / "spec.toml")
    r.run(spec, "p.json", 0, out)
    assert calls[0][-2:] == ["--credential", "a:b=/f"]


PROFILES = """
[claude-sonnet]
provider = "claude-code"
model = "claude-sonnet-5-5"
[small]
provider = "ollama"
model = "qwen3:4b"
"""


def models_candidate(tmp_path: Path, body: str):
    tmp_path.mkdir(parents=True, exist_ok=True)
    profiles = tmp_path / "profiles.toml"
    profiles.write_text(PROFILES)
    folder = write(tmp_path / "m", f'id = "m1"\n[models]\n{body}\n')
    return load_candidate(folder, profiles_file=profiles)


@pytest.mark.parametrize(
    "body, match",
    [
        ('nope = "small"', "unknown call site"),
        ('mainAgent = "claude-opus"', "unknown profile"),
        ("mainAgent = 3", "unknown profile"),
    ],
)
def test_models_table_is_validated(tmp_path, body, match):
    with pytest.raises(CandidateError, match=match):
        models_candidate(tmp_path, body)


def test_write_site_model_changes_the_write_signature_read_site_does_not(tmp_path):
    answer = models_candidate(tmp_path / "a", 'mainAgent = "claude-sonnet"')
    assert not answer.write_path and answer.has_read_path
    assert answer.write_signature() == {}
    retro = models_candidate(tmp_path / "b", 'memoryRetrospective = "claude-sonnet"')
    assert retro.write_path and not retro.has_read_path
    sig = retro.write_signature()["models"]
    assert sig == {
        "memoryRetrospective": {
            "profile": "claude-sonnet",
            "provider": "claude-code",
            "model": "claude-sonnet-5-5",
        }
    }
    assert retro.surfaces == ["models"]


def test_models_overlay_defines_profiles_before_routing(tmp_path):
    c = models_candidate(tmp_path, 'recall = "small"\nmainAgent = "claude-sonnet"')
    args = c.overlay_args()[1::2]
    assert args == [
        'llm.profiles.rsi-claude-sonnet={"provider": "claude-code", "model": "claude-sonnet-5-5"}',
        'llm.profiles.rsi-small={"provider": "ollama", "model": "qwen3:4b"}',
        'llm.callSites.mainAgent={"profile": "rsi-claude-sonnet"}',
        'llm.activeProfile="rsi-claude-sonnet"',
        'llm.callSites.recall={"profile": "rsi-small"}',
    ]
    assert c.meta()["models"]["recall"]["model"] == "qwen3:4b"


def test_repo_profiles_load():
    from rsi.candidate import load_profiles

    assert {"claude-sonnet", "claude-haiku", "small"} <= set(load_profiles())


def test_callsites_plan_writes_anchors_and_swaps(tmp_path, capsys):
    from rsi import callsites

    out = tmp_path / "cs"
    assert cli.main(["callsites", "plan", "--out", str(out)]) == 0
    names = sorted(p.name for p in out.iterdir())
    assert names == sorted(
        ["anchor-small", "anchor-claude"]
        + [f"{k}-{g}" for k in "sc" for g in ("retro", "cons", "answer", "read")]
    )
    s_read = load_candidate(out / "s-read").models
    assert s_read["recall"] == "claude-haiku" and s_read["mainAgent"] == "small"
    c_cons = load_candidate(out / "c-cons").models
    assert c_cons["memoryV2Consolidation"] == "small" and c_cons["mainAgent"] == "claude-sonnet"
    assert load_candidate(out / "anchor-claude").models == callsites.UPPER
    # Re-running is a no-op; a hand edit is not overwritten without --force.
    assert cli.main(["callsites", "plan", "--out", str(out)]) == 0
    (out / "s-read" / "candidate.toml").write_text('id = "x"\n[config]\n"memory.a" = 1\n')
    assert cli.main(["callsites", "plan", "--out", str(out)]) == 2
    assert cli.main(["callsites", "plan", "--out", str(out), "--force"]) == 0


def test_every_site_candidates_share_snapshots(tmp_path):
    from rsi.candidate import CALL_SITES

    def every(name, answer):
        body = "\n".join(
            f'{site} = "{answer if site == "mainAgent" else "claude-sonnet"}"'
            for site in sorted(CALL_SITES)
        )
        return models_candidate(tmp_path / name, body)

    anchor, swap = every("a", "claude-sonnet"), every("c", "small")
    assert anchor.overlays_every_site and anchor.snapshot_shareable
    # Swapping only the main agent keeps the write signature, so the swap reuses the anchor's
    # memory; recall and the selector run during the build, so swapping them does not.
    assert swap.write_signature() == anchor.write_signature()
    assert anchor.write_signature()["every_site"] is True
    assert "recall" in anchor.write_signature()["models"]
    read = models_candidate(
        tmp_path / "r",
        "\n".join(
            f'{site} = "{"small" if site in ("recall", "memoryV3SelectL2") else "claude-sonnet"}"'
            for site in sorted(CALL_SITES)
        ),
    )
    assert read.write_signature() != anchor.write_signature()
    partial = models_candidate(tmp_path / "p", 'mainAgent = "small"\nmemoryRetrospective = "small"')
    assert partial.has_read_path and not partial.snapshot_shareable
    assert "every_site" not in partial.write_signature()


def test_anchor_candidates_store_snapshots_and_keep_checks_the_builder(tmp_path, monkeypatch):
    from rsi.candidate import CALL_SITES
    from rsi.runner import BUILT_ON, VellumEvalRunner

    bundle = tmp_path / "clean.vbundle"
    bundle.write_text("x")
    body = "\n".join(f'{site} = "claude-sonnet"' for site in sorted(CALL_SITES))
    anchor = models_candidate(tmp_path / "a", body)
    assert cli.make_runner(
        _eval_args(tmp_path, "--clean-bundle", str(bundle)), anchor
    ).store_snapshots

    stored = []

    class Cache:
        def store(self, key, out):
            stored.append(key)
            return [out]

    r = VellumEvalRunner(source=tmp_path, instance="i1", clean_bundle=bundle, cache=Cache())
    monkeypatch.setattr(r, "_cache_key", lambda spec, p, s: "k")
    out = tmp_path / "out"
    out.mkdir()
    assert not r.keep(None, "p", 0, out)  # no marker: built who knows where
    (out / BUILT_ON).write_text("i2")
    assert not r.keep(None, "p", 0, out)
    (out / BUILT_ON).write_text("i1")
    assert r.keep(None, "p", 0, out) and stored == ["k"]
