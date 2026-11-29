import subprocess
from pathlib import Path

import pytest

from rsi.runner import VellumEvalRunner
from rsi.snapshots import SnapshotCache, cache_key, source_revision
from rsi.spec import load_spec, with_split

SPEC = Path(__file__).resolve().parents[1] / "eval" / "spec.toml"


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "vellum"
    (root / "assistant").mkdir(parents=True)
    (root / "assistant" / "a.ts").write_text("x\n")
    git(root, "init", "-q")
    git(root, "add", ".")
    git(root, "commit", "-qm", "i")
    return root


def key(**kw):
    spec = load_spec(SPEC)
    base = {"write_signature": {}, "source_rev": "a" * 40, "bundle_sha": "b" * 64}
    return cache_key(
        kw.pop("spec", spec), kw.pop("persona", "p"), kw.pop("seed", 0), **{**base, **kw}
    )


def test_key_changes_with_what_shapes_memory():
    k = key()
    assert key() == k
    assert key(seed=1) != k
    assert key(persona="q") != k
    assert key(write_signature={"config": {"memory.substrate.k": 1}}) != k
    assert key(source_rev="c" * 40) != k
    assert key(bundle_sha="d" * 64) != k
    assert key(dataset="/data/convomem") != k
    spec = load_spec(SPEC)
    other = spec.__class__(**{**spec.to_dict(), "history_size": 99})
    assert key(spec=other) != k
    bumped = spec.__class__(**{**spec.to_dict(), "convomem_arena_version": "0.2.0"})
    assert key(spec=bumped) != k


def test_key_ignores_judge_and_split():
    spec = load_spec(SPEC)
    judged = spec.__class__(**{**spec.to_dict(), "judge_model": "other"})
    assert key(spec=judged) == key()
    assert key(spec=with_split(spec, "test")) == key()


def test_source_revision_skips_dirty_code(source):
    assert source_revision(source) is not None
    (source / "docs.md").write_text("docs only\n")
    assert source_revision(source) is not None
    (source / "assistant" / "a.ts").write_text("changed\n")
    assert source_revision(source) is None
    assert source_revision(source.parent) is None


def test_cache_seed_and_store(tmp_path):
    cache = SnapshotCache(tmp_path / "cache")
    out = tmp_path / "run1"
    (out / "snapshots").mkdir(parents=True)
    (out / "snapshots" / "p-s0-h16.vbundle").write_text("memory")
    assert not cache.seed_into("k", tmp_path / "run0")
    assert cache.store("k", out) == [tmp_path / "cache" / "k" / "p-s0-h16.vbundle"]
    assert cache.store("k", out) == []
    out2 = tmp_path / "run2"
    assert cache.seed_into("k", out2)
    assert (out2 / "snapshots" / "p-s0-h16.vbundle").read_text() == "memory"


def _fake_eval(calls, build=True):
    def run(args, check):
        calls.append(args)
        out = Path(args[args.index("--out") + 1])
        (out / "r1").mkdir(parents=True, exist_ok=True)
        (out / "r1" / "summary.json").write_text("{}")
        if build and "--reuse-snapshot" not in args:
            (out / "snapshots").mkdir(exist_ok=True)
            (out / "snapshots" / "p-s0-h16.vbundle").write_text("built")

    return run


def test_runner_reuses_across_runs_and_keys_write_path(tmp_path, source, monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr("subprocess.run", _fake_eval(calls))
    monkeypatch.setattr("rsi.runner.source_revision", lambda s: "a" * 40)
    bundle = tmp_path / "clean.vbundle"
    bundle.write_text("clean")
    spec = load_spec(SPEC)
    cache = SnapshotCache(tmp_path / "cache")

    def runner(sig=None, store=True):
        return VellumEvalRunner(
            source=source,
            instance="i",
            command=["ve"],
            clean_bundle=bundle,
            cache=cache,
            write_signature=sig or {},
            store_snapshots=store,
        )

    # A read-path candidate that builds first must not leave its overlay in the cache.
    r = runner(store=False)
    r.run(spec, "p.json", 0, tmp_path / "z")
    assert r.last_cache == "miss" and not cache.has(cache_key_for(spec, bundle))
    r = runner()
    r.run(spec, "p.json", 0, tmp_path / "a")
    assert r.last_cache == "stored" and "--reuse-snapshot" not in calls[-1]
    r = runner()
    r.run(spec, "p.json", 0, tmp_path / "b")
    assert r.last_cache == "hit" and "--reuse-snapshot" in calls[-1]
    r = runner({"config": {"memory.substrate.k": 1}})
    r.run(spec, "p.json", 0, tmp_path / "c")
    assert r.last_cache == "stored" and "--reuse-snapshot" not in calls[-1]


def cache_key_for(spec, bundle):
    from rsi.snapshots import file_sha256

    return cache_key(
        spec, "p.json", 0, write_signature={}, source_rev="a" * 40, bundle_sha=file_sha256(bundle)
    )


def test_runner_without_cache_or_with_dirty_source(tmp_path, source, monkeypatch):
    calls: list[list[str]] = []
    monkeypatch.setattr("subprocess.run", _fake_eval(calls))
    bundle = tmp_path / "clean.vbundle"
    bundle.write_text("clean")
    spec = load_spec(SPEC)
    r = VellumEvalRunner(source=source, instance="i", command=["ve"], clean_bundle=bundle)
    r.run(spec, "p.json", 0, tmp_path / "a")
    assert r.last_cache == "off"
    monkeypatch.setattr("rsi.runner.source_revision", lambda s: None)
    r = VellumEvalRunner(
        source=source,
        instance="i",
        command=["ve"],
        clean_bundle=bundle,
        cache=SnapshotCache(tmp_path / "cache"),
    )
    r.run(spec, "p.json", 0, tmp_path / "b")
    assert r.last_cache == "off" and "--reuse-snapshot" not in calls[-1]
