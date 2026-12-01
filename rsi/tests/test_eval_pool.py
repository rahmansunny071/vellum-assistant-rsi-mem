"""`rsi eval --pool` and `--run-id` resume: parallel builds and reused finished builds."""

import threading
import time

import pytest

from rsi import cli
from rsi.candidate import CandidateError
from rsi.cli import evaluate
from rsi.record import load_record
from rsi.runner import VellumEvalRunner
from rsi.spec import load_spec


def _spec(repo):
    return load_spec(repo / "rsi/eval/spec.toml")


def test_pool_runs_builds_in_parallel_and_matches_serial(repo, tmp_path, fake_runner_cls):
    def right(p, s, q):
        return q.endswith("-0") or p == "p1"

    serial = evaluate(
        _spec(repo), fake_runner_cls(["p0", "p1"], right), repo=repo, run_id="s", home=tmp_path
    )
    active = {"now": 0, "max": 0}
    lock = threading.Lock()

    class Slow(fake_runner_cls):
        def run(self, spec, persona, seed, out):
            with lock:
                active["now"] += 1
                active["max"] = max(active["max"], active["now"])
            time.sleep(0.05)
            try:
                return super().run(spec, persona, seed, out)
            finally:
                with lock:
                    active["now"] -= 1

    a, b = Slow(["p0", "p1"], right), Slow(["p0", "p1"], right)
    par = evaluate(_spec(repo), a, repo=repo, run_id="p", home=tmp_path, pool=[b])
    assert active["max"] == 2
    # Each persona stays on one instance.
    assert sorted(a.calls) == [("p0", 0), ("p0", 1)] and sorted(b.calls) == [("p1", 0), ("p1", 1)]
    rs, rp = load_record(serial), load_record(par)
    assert rs["categories"] == rp["categories"] and rs["per_seed"] == rp["per_seed"]
    # Items keep the serial (persona, seed) order whatever order the builds finished in.
    assert [(i["persona"], i["seed"]) for i in rs["items"]] == [
        (i["persona"], i["seed"]) for i in rp["items"]
    ]


def test_resume_reuses_finished_builds(repo, tmp_path, fake_runner_cls):
    first = fake_runner_cls(["p0", "p1"], lambda p, s, q: True)
    evaluate(_spec(repo), first, repo=repo, run_id="r", home=tmp_path)
    # Drop one build's scores, as if it was stopped before scoring.
    root = tmp_path / "runs" / "r" / "vellum-eval"
    (next((root / "p1-s1").iterdir()) / "scores.jsonl").unlink()
    second = fake_runner_cls(["p0", "p1"], lambda p, s, q: True)

    def run(spec, persona, seed, out):
        # A fresh vellum_eval run dir next to the unfinished one.
        return fake_runner_cls.run(second, spec, persona, seed, out / "again")

    second.run = run
    path = evaluate(_spec(repo), second, repo=repo, run_id="r", home=tmp_path)
    assert second.calls == [("p1", 1)]
    assert load_record(path)["overall"]["n"] == 16


def test_failure_stops_new_builds(repo, tmp_path, fake_runner_cls):
    class Boom(fake_runner_cls):
        def run(self, spec, persona, seed, out):
            if (persona, seed) == ("p0", 0):
                raise RuntimeError("usage limit")
            time.sleep(0.05)
            return super().run(spec, persona, seed, out)

    a, b = Boom(["p0", "p1"], lambda p, s, q: True), Boom(["p0", "p1"], lambda p, s, q: True)
    with pytest.raises(RuntimeError, match="usage limit"):
        evaluate(_spec(repo), a, repo=repo, run_id="f", home=tmp_path, pool=[b])
    # At most the one build already running on the other instance finished.
    assert len(a.calls) + len(b.calls) <= 2


def test_pool_runners(tmp_path):
    bundle = tmp_path / "b2.vbundle"
    bundle.write_text("x")
    base = VellumEvalRunner(source=tmp_path, instance="i1", clean_bundle=tmp_path / "b1")
    (pool,) = cli.pool_runners(base, [f"i2={bundle}"])
    assert pool.instance == "i2" and pool.clean_bundle == bundle and pool.source == tmp_path
    for bad in ["i2", f"i1={bundle}", f"i3={tmp_path / 'none'}"]:
        with pytest.raises(CandidateError):
            cli.pool_runners(base, [bad])


def test_limit_hit_stops_the_run_and_is_rebuilt_on_resume(repo, tmp_path, fake_runner_cls):
    def verdict(p, s, q):
        return "error" if (p, s) == ("p1", 0) else True

    class Limited(fake_runner_cls):
        def run(self, spec, persona, seed, out):
            run_dir = super().run(spec, persona, seed, out)
            if (persona, seed) == ("p1", 0):
                rows = (
                    (run_dir / "scores.jsonl")
                    .read_text()
                    .replace('"timeout"', '"Claude Code: usage limit reached, resets 4am"')
                )
                (run_dir / "scores.jsonl").write_text(rows)
            return run_dir

    with pytest.raises(cli.UsageLimitError, match="p1-s0"):
        evaluate(_spec(repo), Limited(["p0", "p1"], verdict), repo=repo, run_id="L", home=tmp_path)
    again = fake_runner_cls(["p0", "p1"], lambda p, s, q: True)

    def run(spec, persona, seed, out):
        return fake_runner_cls.run(again, spec, persona, seed, out / "again")

    again.run = run
    path = evaluate(_spec(repo), again, repo=repo, run_id="L", home=tmp_path)
    # p0 s0, p0 s1 were kept; the limited p1 s0 and the never-started p1 s1 were built.
    assert again.calls == [("p1", 0), ("p1", 1)]
    assert load_record(path)["overall"]["accuracy"] == 1.0


def test_ordinary_errors_and_replies_are_not_limits(tmp_path):
    run_dir = tmp_path / "r"
    run_dir.mkdir()
    (run_dir / "scores.jsonl").write_text(
        '{"error": "turn trace timed out after 900 s"}\n'
        '{"reply": "Your plan has a quota of 429 calls and a rate limit."}\n'
    )
    (run_dir / "build.json").write_text('{"seconds": 429.3}')
    assert not cli._limit_hit(run_dir)


def test_reused_builds_are_kept_in_the_cache_by_their_home_instance(
    repo, tmp_path, fake_runner_cls
):
    evaluate(
        _spec(repo),
        fake_runner_cls(["p0", "p1"], lambda p, s, q: True),
        repo=repo,
        run_id="k",
        home=tmp_path,
    )
    kept = []

    class Keeper(fake_runner_cls):
        def keep(self, spec, persona, seed, out):
            kept.append((self.name, persona, seed))

    a, b = Keeper(["p0", "p1"], lambda p, s, q: True), Keeper(["p0", "p1"], lambda p, s, q: True)
    a.name, b.name = "a", "b"
    evaluate(_spec(repo), a, repo=repo, run_id="k", home=tmp_path, pool=[b])
    assert sorted(kept) == [("a", "p0", 0), ("a", "p0", 1), ("b", "p1", 0), ("b", "p1", 1)]
    assert a.calls == [] and b.calls == []


def test_judge_outage_stops_the_run_and_resume_judges_without_rebuilding(
    repo, tmp_path, fake_runner_cls, monkeypatch
):
    from rsi import judge

    judge_up = False
    filled = []

    def fill(run_dir, spec):
        filled.append(run_dir.parent.name)
        return {"missing": 1, "filled": int(judge_up), "transient": int(not judge_up)}

    monkeypatch.setattr(judge, "fill_judge_errors", fill)
    runner = fake_runner_cls(["p0", "p1"], lambda p, s, q: True)
    with pytest.raises(cli.UsageLimitError, match="p0-s0: the judge still fails"):
        evaluate(_spec(repo), runner, repo=repo, run_id="J", home=tmp_path)
    assert runner.calls == [("p0", 0)]
    judge_up = True
    again = fake_runner_cls(["p0", "p1"], lambda p, s, q: True)
    evaluate(_spec(repo), again, repo=repo, run_id="J", home=tmp_path)
    # The judged-out build is kept and only re-judged; the never-started one is built.
    assert again.calls == [("p0", 1), ("p1", 0), ("p1", 1)]
    assert filled.count("p0-s0") == 2
