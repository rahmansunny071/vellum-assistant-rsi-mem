"""`rsi` command line: score the assistant on the frozen slice and write a record."""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from rsi import baseline, callsites, gitstate, judge_serve, ledger, mlflow, paths, splits
from rsi import judge as judge_mod
from rsi import probe as probe_mod
from rsi import report as report_mod
from rsi import smoke as smoke_mod
from rsi.candidate import Candidate, CandidateError, load_candidate
from rsi.diagnose import diagnose, format_failures
from rsi.gate import CompareError, compare, format_verdict
from rsi.record import RecordError, build_record, load_record, read_run, write_record
from rsi.runner import Runner, VellumEvalRunner, newest_run_dir
from rsi.snapshots import SnapshotCache
from rsi.spec import Spec, SpecError, load_spec, with_split

FROZEN_DIR = "rsi/eval"
# The evaluator inside this repo: the spec, the code that loads it and scores runs, and the gate.
FROZEN_PATHS = (
    FROZEN_DIR,
    "rsi/src/rsi/spec.py",
    "rsi/src/rsi/record.py",
    "rsi/src/rsi/gate.py",
    "rsi/src/rsi/judge.py",
)


class FrozenEvaluatorError(RuntimeError):
    """`rsi/eval/` has uncommitted changes, so a record could not name the evaluator it used."""


def check_frozen(repo: Path) -> None:
    dirty = [p for path in FROZEN_PATHS for p in gitstate.dirty_paths(repo, path)]
    if dirty:
        raise FrozenEvaluatorError(
            f"the evaluator has uncommitted changes ({', '.join(dirty)}); "
            "commit them in a PR of their own before scoring"
        )


def resolve_personas(spec: Spec, runner: Runner) -> list[str]:
    if spec.persona_list:
        return list(spec.persona_list)
    available = sorted(runner.list_personas(spec.split))
    if len(available) < spec.personas:
        raise SpecError(
            f"spec asks for {spec.personas} personas, the {spec.split} split has {len(available)}"
        )
    return available[: spec.personas]


def _logger(url: str | None) -> ledger.Logger | None:
    """MLflow logger for the ledger, from `--mlflow-url` or `RSI_MLFLOW_URL`; None when unset."""
    url = url or mlflow.default_url()
    return mlflow.entry_logger(url) if url else None


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


def evaluate(
    spec: Spec,
    runner: Runner,
    *,
    repo: Path,
    candidate: str = "baseline",
    parent: str | None = None,
    candidate_meta: dict | None = None,
    seeds: list[int] | None = None,
    run_id: str | None = None,
    home: Path | None = None,
    calibrate: Callable[[Spec], float | None] = judge_mod.check_once,
    pool: list[Runner] | None = None,
) -> Path:
    """Run every (persona, seed) of the spec and write `<home>/runs/<run_id>/record.json`.

    A spec with a judge card re-grades the calibration set first and stops if the judge drifted.
    With `run_id` of an earlier run, (persona, seed) folders that already hold a finished
    `vellum_eval` run are reused, not built again. `pool` adds runners on other test instances:
    the builds then run in parallel, one per instance."""
    check_frozen(repo)
    seeds = seeds if seeds is not None else list(spec.seeds)
    unknown = set(seeds) - set(spec.seeds)
    if unknown:
        raise SpecError(f"seeds {sorted(unknown)} are not in the spec's {spec.seeds}")
    agreement = calibrate(spec)
    run_id = run_id or new_run_id()
    run_root = (home or paths.rsi_home()) / "runs" / run_id
    personas = resolve_personas(spec, runner)
    started = time.time()
    jobs = [
        (persona, seed, run_root / "vellum-eval" / f"{paths.safe_name(persona)}-s{seed}")
        for persona in personas
        for seed in seeds
    ]
    runners = [runner, *(pool or [])]
    # Each persona stays on one instance, so its builds share that instance's snapshot cache keys.
    home_of = {p: runners[i % len(runners)] for i, p in enumerate(personas)}
    done = {}
    for persona, seed, out in jobs:
        finished = _finished_run(out)
        if finished is not None:
            print(f"rsi: reusing the finished build {out.name}", file=sys.stderr)
            done[(persona, seed)] = finished
            keep = getattr(home_of[persona], "keep", None)
            if keep is not None:
                keep(spec, persona, seed, out)
    frozen = splits.load_manifest(repo, spec.split, spec.hash())
    queues = [
        [job for job in jobs if (job[0], job[1]) not in done and home_of[job[0]] is r]
        for r in runners
    ]
    for (persona, seed), run_dir in _run_jobs(spec, runners, queues, frozen):
        done[(persona, seed)] = run_dir
    for persona, seed, out in jobs:
        if frozen is not None:
            splits.check_build(frozen, done[(persona, seed)])
        _fill_verdicts(spec, done[(persona, seed)], out.name)
    runs = [
        {"persona": persona, "seed": seed, **read_run(done[(persona, seed)], spec)}
        for persona, seed, _ in jobs
    ]
    record = build_record(
        spec,
        runs,
        candidate=candidate,
        parent=parent,
        git_sha=gitstate.head_sha(repo),
        run_id=run_id,
        wall_seconds=time.time() - started,
        candidate_meta=candidate_meta,
    )
    if agreement is not None:
        record["judge_calibration"] = round(agreement, 4)
    return write_record(record, run_root / "record.json")


LIMIT_PATTERN = re.compile(
    r"usage limit|rate limit|rate_limit|limit reached|overloaded_error|too many requests",
    re.IGNORECASE,
)
# A reply is the assistant's own text, so only the limit notice itself counts there.
REPLY_LIMIT_PATTERN = re.compile(
    r"usage limit reached|you've hit your (usage )?limit|you've reached your (usage )?limit",
    re.IGNORECASE,
)


class UsageLimitError(RuntimeError):
    """A build ran into a model usage or rate limit; resume with `--run-id` after it resets."""


def _limit_hit(run_dir: Path) -> bool:
    """Whether a finished vellum_eval run shows a usage or rate limit.

    Reads ask errors and the reply text in `scores.jsonl` and the build summary, locally
    and only to match the pattern; nothing is printed or kept.
    """
    scores = run_dir / "scores.jsonl"
    if scores.exists():
        for line in scores.read_text().splitlines():
            row = json.loads(line)
            error, reply = row.get("error"), row.get("reply")
            if isinstance(error, str) and LIMIT_PATTERN.search(error):
                return True
            if isinstance(reply, str) and REPLY_LIMIT_PATTERN.search(reply):
                return True
    build = run_dir / "build.json"
    return build.exists() and bool(LIMIT_PATTERN.search(build.read_text()))


def _finished_run(out: Path) -> Path | None:
    """The newest finished vellum_eval run under `out` that a resume may reuse, or None.

    A run with no scores, or one that shows a usage or rate limit, is built again.
    """
    try:
        run_dir = newest_run_dir(out)
    except RuntimeError:
        return None
    if not (run_dir / "scores.jsonl").exists() or _limit_hit(run_dir):
        return None
    return run_dir


def _fill_verdicts(spec: Spec, run_dir: Path, name: str) -> None:
    """Re-judge a build's answered questions that got no verdict; stop while the judge is down.

    Questions the judge still fails on for a lasting reason stay without a verdict (wrong)."""
    result = judge_mod.fill_judge_errors(run_dir, spec)
    if result["missing"]:
        print(
            f"rsi: {name}: re-judged {result['missing']} questions without a verdict, "
            f"{result['filled']} filled",
            file=sys.stderr,
        )
    if result["transient"]:
        raise UsageLimitError(
            f"{name}: the judge still fails on {result['transient']} questions (server down or "
            "usage limit); resume with --run-id once it is back (the build is kept, only the "
            "missing verdicts are judged again)"
        )


def _checked_run(
    runner: Runner, spec: Spec, persona: str, seed: int, out: Path, frozen: dict | None = None
) -> Path:
    run_dir = runner.run(spec, persona, seed, out)
    if frozen is not None:
        splits.check_build(frozen, run_dir)
    if _limit_hit(run_dir):
        raise UsageLimitError(
            f"{out.name} ran into a usage or rate limit; resume with --run-id after it resets "
            "(this build is built again)"
        )
    _fill_verdicts(spec, run_dir, out.name)
    return run_dir


def _run_jobs(
    spec: Spec,
    runners: list[Runner],
    queues: list[list[tuple[str, int, Path]]],
    frozen: dict | None = None,
) -> list[tuple[tuple[str, int], Path]]:
    """Run `queues[i]` (persona, seed, out jobs) in order on `runners[i]`, the runners in parallel.

    The first failure stops every runner before its next job; jobs already running finish, then
    the failure is raised.
    """
    failed = threading.Event()

    def work(r: Runner, jobs: list[tuple[str, int, Path]]) -> list[tuple[tuple[str, int], Path]]:
        out = []
        for persona, seed, path in jobs:
            if failed.is_set():
                break
            try:
                out.append(((persona, seed), _checked_run(r, spec, persona, seed, path, frozen)))
            except BaseException:
                failed.set()
                raise
        return out

    busy = [(r, q) for r, q in zip(runners, queues, strict=True) if q]
    if len(busy) <= 1:
        return [x for r, q in busy for x in work(r, q)]
    results = []
    errors = []
    with ThreadPoolExecutor(max_workers=len(busy)) as ex:
        for fut in [ex.submit(work, r, q) for r, q in busy]:
            try:
                results += fut.result()
            except Exception as err:  # noqa: BLE001 - re-raised below after every runner settles
                errors.append(err)
    if errors:
        raise errors[0]
    return results


def format_record(record: dict) -> str:
    lines = [
        f"run {record['run_id']}  candidate {record['candidate']}  split {record['split']}",
        f"spec {record['spec_hash']}  personas {len(record['personas'])}  seeds {record['seeds']}",
    ]
    for cat, row in sorted(record["categories"].items()):
        acc = "-" if row["accuracy"] is None else f"{row['accuracy']:.2f}"
        lines.append(f"  {cat:<22} {acc}  ({row['right']}/{row['n']}, {row['errors']} errors)")
    o = record["overall"]
    acc = "-" if o["accuracy"] is None else f"{o['accuracy']:.2f}"
    lines.append(f"  {'overall':<22} {acc}  ({o['right']}/{o['n']})")
    return "\n".join(lines)


def _parse_seeds(text: str | None) -> list[int] | None:
    if not text:
        return None
    return [int(x) for x in text.split(",") if x.strip()]


def _record_root(run: str) -> Path | None:
    """A record's folder from a run id or a path; None (with a message) when it has no record."""
    run_root = Path(run)
    if not (run_root / "record.json").exists():
        run_root = paths.runs_dir() / run
    if not (run_root / "record.json").exists():
        print(f"rsi: no record.json for {run}", file=sys.stderr)
        return None
    return run_root


def _splits(args) -> int:
    names = args.runs if args.splits_cmd == "freeze" else [args.run]
    roots = [_record_root(r) for r in names]
    if any(r is None for r in roots):
        return 2
    try:
        if args.splits_cmd == "freeze":
            path, local = splits.freeze(roots, paths.repo_root(), force=args.force)
            print(
                f"manifest: {path} (commit it in a PR of its own; `rsi eval` refuses to score "
                "while it is uncommitted)"
            )
            print(f"plans: {local}")
        else:
            n = splits.check(roots[0], paths.repo_root())
            print(f"{n} builds match the frozen split")
    except (splits.SplitError, OSError, KeyError, json.JSONDecodeError) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    return 0


def _judge_serve(args) -> int:
    card, hash_ = judge_serve.default_card()
    if card and card["model"] != judge_serve.JUDGE_MODEL:
        print(
            f"rsi: the judge card names {card['model']}, this server serves only "
            f"{judge_serve.JUDGE_MODEL}",
            file=sys.stderr,
        )
        return 2
    pinned = card.get("claude_code_version")
    if pinned:
        found = judge_serve.claude_version(args.claude)
        if found != pinned:
            print(
                f"rsi: the judge card pins Claude Code {pinned}, `{args.claude} --version` "
                f"says {found or 'nothing'}",
                file=sys.stderr,
            )
            return 2
    judge = judge_serve.Judge(
        runner=judge_serve.claude_runner(
            args.claude, effort=card.get("effort"), thinking=bool(card.get("thinking", True))
        ),
        card_hash=args.card_hash or hash_,
        concurrency=args.concurrency,
    )
    try:
        server = judge_serve.make_server(judge, args.host, args.port)
    except ValueError as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    host = f"[{args.host}]" if ":" in args.host else args.host
    print(
        f"judge: http://{host}:{server.server_port}/v1 ({judge_serve.JUDGE_MODEL}, "
        f"card {judge.card_hash[:12]}, cache {judge.cache_dir})"
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _judge(args) -> int:
    spec = load_spec(args.spec)
    try:
        if args.judge_cmd == "check":
            agreement = judge_mod.check(spec)
            print(f"judge calibration agreement: {agreement}")
            return 0
        if args.judge_cmd == "calibrate":
            roots = [r for r in (_record_root(x) for x in args.runs) if r is not None]
            if len(roots) != len(args.runs):
                return 2
            result = judge_mod.calibrate(spec, roots, seed=args.seed, force=args.force)
            print(json.dumps(result, indent=1))
            version = judge_serve.claude_version(args.claude) or "unknown"
            print(
                "commit in rsi/eval/judge-card.toml (a PR of its own):\n"
                f'  claude_code_version = "{version}"\n'
                f'  [calibration] sha256 = "{result["sha256"]}"'
            )
            return 0
        run_root = _record_root(args.run)
        if run_root is None:
            return 2
        summary = judge_mod.regrade(run_root, spec)
    except (judge_mod.CalibrationError, SpecError, OSError) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as err:
        print(f"rsi: the convomem-arena grader failed (exit {err.returncode})", file=sys.stderr)
        return 2
    for cat, row in summary["categories"].items():
        print(
            f"  {cat:<22} old {row['old_accuracy']}  new {row['new_accuracy']}  "
            f"agreement {row['agreement']}  (n {row['n']}, {row['new_errors']} errors)"
        )
    tag = summary["judge_card_hash"]
    print(f"regrade: {run_root / f'regrade-{tag}.json'}")
    record = json.loads((run_root / "record.json").read_text())
    metrics = {}
    for cat, row in summary["categories"].items():
        for k in ("old_accuracy", "new_accuracy", "agreement"):
            metrics[f"{cat}_{k}"] = row[k]
    for k in ("old_accuracy", "new_accuracy", "agreement"):
        metrics[k] = summary["overall"].get(k)
    line = ledger.entry(
        "regrade",
        f"{record['run_id']}-regrade-{tag}",
        run_root,
        params={
            "record": record["run_id"],
            "judge_card_hash": tag,
            "judge_model": spec.judge_model,
            "old_spec_hash": record.get("spec_hash"),
        },
        metrics=metrics,
    )
    ledger.track(line, _logger(args.mlflow_url))
    return 0


def _probe(args) -> int:
    run_root = _record_root(args.run)
    if run_root is None:
        return 2
    try:
        summary = probe_mod.probe(run_root)
    except (RuntimeError, OSError) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    print(probe_mod.format_probe(summary))
    print(f"probe: {run_root / 'probe.json'}")
    record = json.loads((run_root / "record.json").read_text())
    line = ledger.entry(
        "probe",
        f"{record['run_id']}-probe",
        run_root,
        params={
            "record": record["run_id"],
            "candidate": record.get("candidate"),
            "spec_hash": record.get("spec_hash"),
            "split": record.get("split"),
        },
        metrics=probe_mod.metrics(summary),
    )
    ledger.track(line, _logger(args.mlflow_url))
    return 0


CLAUDE_TOKEN_CREDENTIAL = "acp:claude_oauth_token"


def _add_credential(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--credential",
        action="append",
        default=[],
        metavar="SERVICE:FIELD=FILE",
        help=(
            "vault value stored again after every restore (repeatable, file chmod 600). "
            "~/.vellum-rsi/claude-token, when it exists, is passed as acp:claude_oauth_token"
        ),
    )


def credential_args(args: argparse.Namespace) -> list[str]:
    """`--credential` values, plus the Claude Code token file under the rsi home when it exists."""
    creds = list(getattr(args, "credential", None) or [])
    token = paths.rsi_home() / "claude-token"
    named = any(c.split("=", 1)[0] == CLAUDE_TOKEN_CREDENTIAL for c in creds)
    if token.is_file() and not named:
        creds.append(f"{CLAUDE_TOKEN_CREDENTIAL}={token}")
    return creds


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rsi", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    e = sub.add_parser("eval", help="score a test instance on the frozen slice")
    e.add_argument("--spec", default=str(paths.repo_root() / FROZEN_DIR / "spec.toml"))
    e.add_argument("--instance", required=True, help="a dedicated, freshly hatched test instance")
    e.add_argument("--source", required=True, help="vellum-assistant checkout for vellum_eval")
    e.add_argument("--seeds", help="comma list, a subset of the spec's seeds")
    e.add_argument("--split", choices=["dev", "test"], help="override the spec's split")
    e.add_argument("--local-root", help="local ConvoMem-layout dataset folder")
    e.add_argument(
        "--candidate", help="candidate folder with candidate.toml (default: the untuned instance)"
    )
    e.add_argument(
        "--clean-bundle",
        default=str(paths.rsi_home() / "eval" / "baseline.vbundle"),
        help="backup of the freshly hatched instance, restored before every build",
    )
    _add_credential(e)
    e.add_argument("--run-id", help="resume this eval run: finished builds are kept, not rebuilt")
    e.add_argument(
        "--pool",
        action="append",
        default=[],
        metavar="INSTANCE=BUNDLE",
        help=(
            "another dedicated test instance and its own clean bundle; builds run in parallel, "
            "one per instance (repeatable)"
        ),
    )
    e.add_argument(
        "--no-snapshot-cache",
        action="store_true",
        help="build memory on every run (no Stage A cache)",
    )
    e.add_argument("--mlflow-url", help="loopback MLflow server, e.g. http://127.0.0.1:5055")

    c = sub.add_parser("compare", help="PROMOTE or REJECT a candidate record against the baseline")
    c.add_argument("--baseline", help="record.json (default: the current baseline)")
    c.add_argument("--candidate", required=True, help="record.json of the candidate")
    c.add_argument("--target", required=True, help="the category the candidate should improve")
    c.add_argument("--json", action="store_true", help="print the verdict as JSON")

    g = sub.add_parser("gepa", help="evolve a memory prompt with GEPA on the dev slice")
    g.add_argument(
        "--surface",
        default="selector",
        choices=["selector", "router", "consolidation", "retrospective"],
        help="read path: selector, router; write path (Stage A per task): consolidation, "
        "retrospective",
    )
    g.add_argument(
        "--article-shape",
        choices=["v3", "v2"],
        help="consolidation only: v3 when the test instance runs memory.v3.live, else v2",
    )
    g.add_argument("--max-tasks", type=int, help="use only the first N (persona, seed) tasks")
    g.add_argument("--instance", required=True, help="a dedicated, freshly hatched test instance")
    g.add_argument("--source", required=True, help="vellum-assistant checkout for vellum_eval")
    g.add_argument("--spec", default=str(paths.repo_root() / FROZEN_DIR / "spec.toml"))
    g.add_argument("--budget", type=int, required=True, help="max task evaluations")
    g.add_argument("--hours", type=float, default=8.0, help="max wall time")
    g.add_argument("--minibatch", type=int, default=2, help="tasks per reflection step")
    g.add_argument("--seed-prompt", help="start from this file (default: Vellum's bundled prompt)")
    g.add_argument("--run-id", help="resume this GEPA run")
    g.add_argument("--reflection-model", default="qwen3:30b-a3b")
    g.add_argument("--reflection-url", default="http://127.0.0.1:11434/v1")
    g.add_argument("--local-root", help="local ConvoMem-layout dataset folder")
    g.add_argument(
        "--clean-bundle",
        default=str(paths.rsi_home() / "eval" / "baseline.vbundle"),
        help="backup of the freshly hatched instance, restored before every build",
    )
    _add_credential(g)
    g.add_argument("--mlflow-url", help="loopback MLflow server, e.g. http://127.0.0.1:5055")

    o = sub.add_parser("optimize", help="search the memory retrieval config on the dev slice")
    o.add_argument("--surface", default="retrieval-config", choices=["retrieval-config"])
    o.add_argument("--method", default="gepa", choices=["gepa", "random"])
    o.add_argument("--instance", required=True, help="a dedicated, freshly hatched test instance")
    o.add_argument("--source", required=True, help="vellum-assistant checkout for vellum_eval")
    o.add_argument("--spec", default=str(paths.repo_root() / FROZEN_DIR / "spec.toml"))
    o.add_argument("--budget", type=int, required=True, help="max task evaluations")
    o.add_argument("--hours", type=float, default=8.0, help="max wall time")
    o.add_argument("--max-tasks", type=int, help="use only the first N (persona, seed) tasks")
    o.add_argument("--minibatch", type=int, default=2, help="tasks per reflection step (gepa)")
    o.add_argument("--seed", type=int, default=0, help="random seed of the search")
    o.add_argument("--run-id", help="resume this run")
    o.add_argument("--reflection-model", default="qwen3:30b-a3b")
    o.add_argument("--reflection-url", default="http://127.0.0.1:11434/v1")
    o.add_argument("--local-root", help="local ConvoMem-layout dataset folder")
    o.add_argument(
        "--clean-bundle",
        default=str(paths.rsi_home() / "eval" / "baseline.vbundle"),
        help="backup of the freshly hatched instance, restored before every build",
    )
    _add_credential(o)
    o.add_argument("--mlflow-url", help="loopback MLflow server, e.g. http://127.0.0.1:5055")

    t = sub.add_parser("train", help="train a local model (mlx-lm, Apple Silicon)")
    tsub = t.add_subparsers(dest="kind", required=True)
    sft = tsub.add_parser("sft", help="QLoRA adapter for one memory category")
    sft.add_argument("--category", required=True)
    sft.add_argument("--export", required=True, help="train_export --split dev output folder")
    sft.add_argument("--config", default=None, help="training config (default: rsi/train/sft.toml)")
    sft.add_argument("--base", help="override the config's base model")
    sft.add_argument("--name", help="adapter folder name under ~/.vellum-rsi/models/adapters/")

    gr = tsub.add_parser("grpo", help="GRPO adapter on fact categories, exact_match reward")
    gr.add_argument(
        "--categories", default="changing_facts,user_facts", help="comma list of fact categories"
    )
    gr.add_argument("--export", required=True, help="train_export --split dev output folder")
    gr.add_argument("--config", default=None, help="training config (default: rsi/train/grpo.toml)")
    gr.add_argument("--base", help="override the config's base model")
    gr.add_argument("--name", help="adapter folder name under ~/.vellum-rsi/models/adapters/")

    dp = tsub.add_parser("dpo", help="DPO adapter from judged answer pairs on dev rows")
    dp.add_argument("--categories", required=True, help="comma list of categories")
    dp.add_argument("--export", required=True, help="train_export --split dev output folder")
    dp.add_argument("--config", default=None, help="training config (default: rsi/train/dpo.toml)")
    dp.add_argument("--base", help="override the config's base model")
    dp.add_argument("--name", help="adapter folder name under ~/.vellum-rsi/models/adapters/")
    dp.add_argument("--limit", type=int, help="first N rows of each category")

    em = sub.add_parser("eval-model", help="judge base vs base+adapter on test-persona rows")
    em.add_argument("--rows", nargs="+", required=True, help="train_export --split test files")
    em.add_argument("--base", required=True, help="base model (as served by mlx_lm.server)")
    em.add_argument("--adapter", help="adapter folder; omit to score the base model only")
    em.add_argument("--name", help="results folder name under ~/.vellum-rsi/models/evals/")
    em.add_argument("--limit", type=int, help="first N rows of each file")
    em.add_argument("--judge-model", default="qwen3:30b-a3b")

    d = sub.add_parser("diagnose", help="label each wrong answer with where memory failed")
    d.add_argument("run", help="run id under ~/.vellum-rsi/runs/, or a run folder")

    js = sub.add_parser(
        "judge-serve", help="serve the frozen Opus 5.5 judge over Claude Code on loopback"
    )
    js.add_argument("--host", default="127.0.0.1", help="loopback address (default 127.0.0.1)")
    js.add_argument("--port", type=int, default=8765)
    js.add_argument("--claude", default="claude", help="the Claude Code executable")
    js.add_argument("--concurrency", type=int, default=2)
    js.add_argument("--card-hash", help="cache namespace (default: the judge card's hash)")

    jd = sub.add_parser("judge", help="calibrate, check or re-grade with the frozen judge card")
    jsub = jd.add_subparsers(dest="judge_cmd", required=True)
    spec_default = str(paths.repo_root() / FROZEN_DIR / "spec.toml")
    jc = jsub.add_parser("calibrate", help="pick, grade and freeze the calibration set (once)")
    jc.add_argument("runs", nargs="+", help="dev record run ids or folders with saved answers")
    jc.add_argument("--seed", type=int, default=0)
    jc.add_argument("--force", action="store_true", help="replace an existing set")
    jc.add_argument("--claude", default="claude", help="the Claude Code executable (version)")
    jk = jsub.add_parser("check", help="re-grade the calibration set, uncached")
    jr = jsub.add_parser("regrade", help="re-judge a record's saved answers with the card")
    jr.add_argument("run", help="run id under ~/.vellum-rsi/runs/, or a run folder")
    jr.add_argument("--mlflow-url", help="loopback MLflow server, e.g. http://127.0.0.1:5055")
    for sp in (jc, jk, jr):
        sp.add_argument("--spec", default=spec_default)

    pr = sub.add_parser(
        "probe", help="per fact: captured into the buffer, kept in pages (no judge)"
    )
    pr.add_argument("run", help="run id under ~/.vellum-rsi/runs/, or a run folder")
    pr.add_argument("--mlflow-url", help="loopback MLflow server, e.g. http://127.0.0.1:5055")

    cs = sub.add_parser("callsites", help="per-call-site model swap candidates (phase 2c)")
    cssub = cs.add_subparsers(dest="callsites_cmd", required=True)
    csp = cssub.add_parser("plan", help="write the anchor and swap candidate folders")
    csp.add_argument("--out", help="folder (default: ~/.vellum-rsi/candidates/callsites)")
    csp.add_argument("--force", action="store_true", help="replace differing candidate files")

    sp_ = sub.add_parser("splits", help="freeze or check the questions and histories of a split")
    spsub = sp_.add_subparsers(dest="splits_cmd", required=True)
    spf = spsub.add_parser("freeze", help="store the plans of finished records of one split")
    spf.add_argument("runs", nargs="+", help="record run ids or folders (same spec and split)")
    spf.add_argument("--force", action="store_true", help="replace a manifest with other plans")
    spc = spsub.add_parser("check", help="compare a record's plans with its frozen split")
    spc.add_argument("run", help="run id under ~/.vellum-rsi/runs/, or a run folder")

    rp = sub.add_parser("report", help="anchor and per-call-site tables from finished records")
    rpsub = rp.add_subparsers(dest="report_cmd", required=True)
    for name, text in (
        ("anchors", "small anchor next to the Claude anchor, gap per category"),
        ("callsites", "the anchors plus the share of each gap a swap run closes or loses"),
    ):
        r = rpsub.add_parser(name, help=text)
        r.add_argument("--small", required=True, help="anchor-small run id or folder")
        r.add_argument("--claude", required=True, help="anchor-claude run id or folder")
        if name == "callsites":
            r.add_argument(
                "--run",
                action="append",
                default=[],
                metavar="NAME=RUN",
                help="a swap run, e.g. s-retro=<run id> (repeat)",
            )
        r.add_argument("--out", help="folder (default: ~/.vellum-rsi/reports/<kind>-<run id>)")
        r.add_argument("--mlflow-url", help="loopback MLflow server, e.g. http://127.0.0.1:5055")

    sm = sub.add_parser("smoke", help="can one profile drive every memory call site? (1 persona)")
    sm.add_argument("--profile", required=True, help="a profile in eval/profiles.toml")
    sm.add_argument("--instance", required=True, help="a dedicated, freshly hatched test instance")
    sm.add_argument("--source", required=True, help="vellum-assistant checkout for vellum_eval")
    sm.add_argument("--spec", default=str(paths.repo_root() / FROZEN_DIR / "spec.toml"))
    sm.add_argument("--seed", type=int, help="one of the spec's seeds (default: its first)")
    sm.add_argument("--local-root", help="local ConvoMem-layout dataset folder")
    sm.add_argument("--clean-bundle", default=str(paths.rsi_home() / "eval" / "baseline.vbundle"))
    _add_credential(sm)
    sm.add_argument("--mlflow-url", help="loopback MLflow server, e.g. http://127.0.0.1:5055")

    b = sub.add_parser("baseline", help="show, set or roll back the current baseline")
    bsub = b.add_subparsers(dest="action", required=True)
    bsub.add_parser("show")
    bset = bsub.add_parser("set")
    bset.add_argument("record", help="record.json to make the baseline")
    bsub.add_parser("rollback")
    m = sub.add_parser("mlflow", help="MLflow logging from the run ledger")
    msub = m.add_subparsers(dest="action", required=True)
    ms = msub.add_parser("sync", help="log every run still pending in the ledger")
    ms.add_argument("--mlflow-url", help="loopback MLflow server (default: RSI_MLFLOW_URL)")
    ms.add_argument(
        "--backfill", action="store_true", help="first add runs/*/record.json the ledger lacks"
    )
    x = sub.add_parser("export", help="write every ledger run to runs.csv")
    x.add_argument("--out", help="folder (default: ~/.vellum-rsi/exports/<date>)")
    bk = sub.add_parser("backup", help="back up the MLflow database, the ledger and the runs")
    bk.add_argument("--out", help="folder (default: ~/.vellum-rsi/backups/<date>)")
    bk.add_argument(
        "--mlflow-db", help="MLflow SQLite file (default: ~/.vellum-rsi/mlflow/mlflow.db)"
    )
    bk.add_argument(
        "--with-artifacts",
        action="store_true",
        help="also copy ~/.vellum-rsi/mlflow/mlartifacts",
    )
    return p


def _mlflow(args: argparse.Namespace) -> int:
    url = args.mlflow_url or mlflow.default_url()
    if not url:
        print("rsi: no MLflow URL (pass --mlflow-url or set RSI_MLFLOW_URL)", file=sys.stderr)
        return 2
    if not mlflow.is_loopback(url):
        print(f"rsi: MLflow URL must be loopback, got {url}", file=sys.stderr)
        return 2
    added = ledger.backfill() if args.backfill else 0
    counts = ledger.sync(mlflow.entry_logger(url))
    print(json.dumps({"backfilled": added, **counts}))
    return 0 if counts["failed"] == 0 else 1


def _export(args: argparse.Namespace) -> int:
    out = Path(args.out) if args.out else paths.rsi_home() / "exports" / time.strftime("%Y%m%d")
    path = ledger.export_csv(out)
    print(f"export: {path}")
    return 0


def _backup(args: argparse.Namespace) -> int:
    out = Path(args.out) if args.out else paths.rsi_home() / "backups" / time.strftime("%Y%m%d")
    extra = [paths.rsi_home() / "mlflow" / "mlartifacts"] if args.with_artifacts else []
    done = ledger.backup(
        out,
        mlflow_db=Path(args.mlflow_db).expanduser() if args.mlflow_db else None,
        extra_dirs=extra,
    )
    print(json.dumps(done, indent=1))
    return 0


def _compare(args: argparse.Namespace) -> int:
    try:
        base_path = Path(args.baseline) if args.baseline else baseline.current()
        verdict = compare(load_record(base_path), load_record(args.candidate), args.target)
    except (CompareError, baseline.BaselineError, RecordError, OSError, ValueError) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    print(json.dumps(verdict.to_dict(), indent=1) if args.json else format_verdict(verdict))
    detail = verdict.to_dict()
    line = ledger.entry(
        "compare",
        f"compare-{new_run_id()}",
        Path(args.candidate).parent,
        params={
            "decision": verdict.decision,
            "target": args.target,
            "baseline": str(base_path),
            "candidate": str(args.candidate),
        },
        metrics=ledger.flat_metrics({k: v for k, v in detail.items() if k != "decision"}),
    )
    ledger.track(line, _logger(getattr(args, "mlflow_url", None)))
    return 0 if verdict.decision == "PROMOTE" else 1


def _baseline(args: argparse.Namespace) -> int:
    try:
        if args.action == "set":
            state = baseline.set_baseline(Path(args.record))
        elif args.action == "rollback":
            state = baseline.rollback()
        else:
            state = baseline.show()
    except (baseline.BaselineError, RecordError, OSError, ValueError) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    print(json.dumps(state, indent=1))
    return 0


def _train(args: argparse.Namespace) -> int:
    from rsi import train

    export = Path(args.export).expanduser()
    try:
        if args.kind == "dpo":
            dpo = train.load_dpo_config(Path(args.config)) if args.config else None
            adapter = train.train_dpo(
                [c.strip() for c in args.categories.split(",") if c.strip()],
                export,
                dpo or train.load_dpo_config(),
                base=args.base,
                name=args.name,
                limit=args.limit,
            )
        elif args.kind == "grpo":
            cfg = train.load_grpo_config(Path(args.config)) if args.config else None
            categories = [c.strip() for c in args.categories.split(",") if c.strip()]
            adapter = train.train_grpo(
                categories,
                export,
                cfg or train.load_grpo_config(),
                base=args.base,
                name=args.name,
            )
        else:
            sft = train.load_sft_config(Path(args.config)) if args.config else None
            adapter = train.train_sft(
                args.category,
                export,
                sft or train.load_sft_config(),
                base=args.base,
                name=args.name,
            )
    except train.TrainError as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as err:
        print(f"rsi: {args.kind} training failed (exit {err.returncode})", file=sys.stderr)
        return 2
    print(f"adapter: {adapter}")
    params = {"kind": args.kind, "base": args.base, "export": str(export)}
    params["categories"] = getattr(args, "categories", None) or getattr(args, "category", None)
    line = ledger.entry(
        "train", f"train-{Path(adapter).name}-{new_run_id()}", Path(adapter), params=params
    )
    ledger.track(line, _logger(getattr(args, "mlflow_url", None)))
    return 0


def _eval_model(args: argparse.Namespace) -> int:
    from rsi import train

    rows = [Path(r).expanduser() for r in args.rows]
    name = args.name or time.strftime("%Y%m%d-%H%M%S")
    out = train.models_dir() / "evals" / name
    kw = {"limit": args.limit, "judge_model": args.judge_model}
    try:
        missing = [str(r) for r in rows if not r.is_file()]
        if missing:
            raise train.TrainError(f"no such rows file: {', '.join(missing)}")
        base = train.score_model(rows, args.base, None, out / "base", **kw)
        result: dict = {"base": base["categories"]}
        if args.adapter:
            adapted = train.score_model(rows, args.base, Path(args.adapter), out / "adapter", **kw)
            result = {"adapter": str(args.adapter), "table": train.compare_table(base, adapted)}
    except train.TrainError as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as err:
        print(f"rsi: {err.cmd[0]} failed (exit {err.returncode})", file=sys.stderr)
        return 2
    out.mkdir(parents=True, exist_ok=True)
    (out / "comparison.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))
    params = {"base": args.base, "adapter": args.adapter, "judge_model": args.judge_model}
    line = ledger.entry(
        "eval-model",
        f"eval-model-{name}-{new_run_id()}",
        out,
        params=params,
        metrics=ledger.flat_metrics(result),
    )
    ledger.track(line, _logger(getattr(args, "mlflow_url", None)))
    return 0


def _dev_tasks(args: argparse.Namespace) -> tuple[Spec, list]:
    """The spec (dev only) and its (persona, seed) tasks, for an optimizer."""
    from rsi import gepa_opt

    check_frozen(paths.repo_root())
    spec = load_spec(args.spec)
    if spec.split != "dev":
        raise SpecError("optimizers tune on the dev split only")
    judge_mod.check_once(spec)  # every candidate is graded by a judge that passed calibration
    args.no_snapshot_cache = False
    base = make_runner(args, None)
    tasks = [gepa_opt.Task(p, s) for p in resolve_personas(spec, base) for s in spec.seeds]
    if args.max_tasks:
        tasks = tasks[: args.max_tasks]
    return spec, tasks


def _dev_evaluate(args: argparse.Namespace, spec: Spec, workdir: Path):
    from rsi import gepa_opt

    return gepa_opt.vellum_eval_fn(
        spec, lambda folder: make_runner(args, load_candidate(folder)), workdir / "vellum-eval"
    )


def _optimize(args: argparse.Namespace) -> int:
    from rsi import gepa_opt, retrieval_opt
    from rsi.lm import LocalLM

    try:
        spec, tasks = _dev_tasks(args)
        run_id = args.run_id or new_run_id()
        workdir = paths.rsi_home() / "optimize" / run_id
        kw = dict(
            tasks=tasks,
            evaluate=_dev_evaluate(args, spec, workdir),
            workdir=workdir,
            max_evals=args.budget,
            max_seconds=args.hours * 3600,
        )
        if args.method == "random":
            summary = retrieval_opt.run_random(**kw, seed=args.seed)
        else:
            summary = retrieval_opt.run_gepa_config(
                **kw,
                reflection_lm=LocalLM(args.reflection_model, args.reflection_url),
                minibatch=args.minibatch,
                seed=args.seed,
            )
    except (
        FrozenEvaluatorError,
        SpecError,
        CandidateError,
        gepa_opt.GepaError,
        ValueError,
        judge_mod.CalibrationError,
    ) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as err:
        print(
            f"rsi: {err.cmd[0]} failed (exit {err.returncode}); fix it and resume with --run-id",
            file=sys.stderr,
        )
        return 2
    print(json.dumps(summary, indent=1))
    print(f"candidates: {workdir / 'candidates'}")
    line = ledger.entry(
        "optimize",
        run_id,
        workdir,
        params={"surface": "retrieval-config", "method": args.method, "spec_hash": spec.hash()},
        metrics={"seed_score": summary["seed_score"], "best_score": summary["best_score"]},
    )
    ledger.track(line, _logger(args.mlflow_url))
    return 0


def _gepa(args: argparse.Namespace) -> int:
    from rsi import gepa_opt
    from rsi.lm import LocalLM

    try:
        spec, tasks = _dev_tasks(args)
        if args.seed_prompt:
            seed_text = Path(args.seed_prompt).read_text()
        else:
            seed_text = gepa_opt.bundled_prompt(Path(args.source), args.surface, args.article_shape)
        run_id = args.run_id or new_run_id()
        workdir = paths.rsi_home() / "gepa" / run_id
        evaluate = _dev_evaluate(args, spec, workdir)
        summary = gepa_opt.run_gepa(
            surface=args.surface,
            seed_text=seed_text,
            tasks=tasks,
            evaluate=evaluate,
            reflection_lm=LocalLM(args.reflection_model, args.reflection_url),
            workdir=workdir,
            max_evals=args.budget,
            max_seconds=args.hours * 3600,
            minibatch=args.minibatch,
        )
    except (
        FrozenEvaluatorError,
        SpecError,
        CandidateError,
        gepa_opt.GepaError,
        ValueError,
        judge_mod.CalibrationError,
    ) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as err:
        print(
            f"rsi: {err.cmd[0]} failed (exit {err.returncode}); fix it and resume with --run-id",
            file=sys.stderr,
        )
        return 2
    print(json.dumps(summary, indent=1))
    print(f"candidates: {workdir / 'candidates'}")
    line = ledger.entry(
        "gepa",
        run_id,
        workdir,
        params={"surface": args.surface, "spec_hash": spec.hash(), "budget": args.budget},
        metrics={"seed_score": summary["seed_score"], "best_score": summary["best_score"]},
    )
    ledger.track(line, _logger(args.mlflow_url))
    return 0


def make_runner(args: argparse.Namespace, cand: Candidate | None) -> VellumEvalRunner:
    """The vellum_eval runner for one `rsi eval`: clean bundle, candidate overlay, snapshots."""
    bundle = Path(args.clean_bundle).expanduser()
    if not bundle.is_file():
        raise CandidateError(
            f"no clean bundle at {bundle}: hatch a fresh test instance, then "
            f"`vellum backup <instance> --output {bundle}` before the first eval"
        )
    return VellumEvalRunner(
        source=Path(args.source),
        instance=args.instance,
        clean_bundle=bundle,
        local_root=Path(args.local_root) if args.local_root else None,
        extra_args=cand.overlay_args() if cand else [],
        credentials=credential_args(args),
        # Snapshots are keyed by the write-path signature, so a write-path candidate builds its own
        # memory and read-path candidates share the baseline's.
        cache=None if args.no_snapshot_cache else SnapshotCache.default(),
        write_signature=cand.write_signature() if cand else {},
        store_snapshots=not cand or cand.snapshot_shareable,
    )


def pool_runners(runner: VellumEvalRunner, specs: list[str]) -> list[VellumEvalRunner]:
    """One runner per `--pool INSTANCE=BUNDLE`, like `runner` but on that instance and bundle."""
    out = []
    seen = {runner.instance}
    for spec in specs:
        name, sep, bundle = spec.partition("=")
        if not sep or not name or not bundle:
            raise CandidateError(f"--pool wants INSTANCE=BUNDLE, got {spec!r}")
        if name in seen:
            raise CandidateError(f"instance {name} is named twice; each build needs its own")
        seen.add(name)
        path = Path(bundle).expanduser()
        if not path.is_file():
            raise CandidateError(
                f"no clean bundle at {path}: hatch {name} fresh, then "
                f"`vellum backup {name} --output {path}`"
            )
        out.append(dataclasses.replace(runner, instance=name, clean_bundle=path))
    return out


def _smoke(args: argparse.Namespace) -> int:
    """One persona, one seed, every call site on one profile: counts, rates and times."""
    try:
        spec = dataclasses.replace(load_spec(args.spec), personas=1, persona_list=[])
        if spec.split != "dev":
            raise SpecError(f"rsi smoke runs on the dev split only, the spec says {spec.split}")
        seed = args.seed if args.seed is not None else spec.seeds[0]
        if seed not in spec.seeds:
            raise SpecError(f"seed {seed} is not in the spec's {spec.seeds}")
        spec = dataclasses.replace(spec, seeds=[seed])
        cand = smoke_mod.smoke_candidate(args.profile)
        args.no_snapshot_cache = True
        runner = make_runner(args, cand)
    except (SpecError, CandidateError) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    run_id = new_run_id()
    run_root = paths.rsi_home() / "runs" / run_id
    try:
        path = evaluate(
            spec,
            runner,
            repo=paths.repo_root(),
            candidate=cand.id,
            parent=cand.parent,
            candidate_meta=cand.meta(),
            run_id=run_id,
        )
    except (FrozenEvaluatorError, RecordError, judge_mod.CalibrationError) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    except subprocess.CalledProcessError as err:
        summary = smoke_mod.stalled_summary(args.profile, f"vellum_eval exit {err.returncode}")
    else:
        record = load_record(path)
        ledger.track(ledger.record_entry(record, run_root), _logger(args.mlflow_url))
        try:
            probe = probe_mod.probe(run_root)
        except (RuntimeError, OSError) as err:
            print(f"rsi: probe failed: {err}", file=sys.stderr)
            probe = None
        summary = smoke_mod.summarize(run_root, args.profile, record, probe)
    run_root.mkdir(parents=True, exist_ok=True)
    (run_root / "smoke.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    params = {"profile": args.profile, "spec_hash": spec.hash(), "seed": seed}
    params |= {k: str(v) for k, v in cand.profiles[args.profile].items()}
    line = ledger.entry(
        "smoke", f"{run_id}-smoke", run_root, params=params, metrics=smoke_mod.metrics(summary)
    )
    ledger.track(line, _logger(args.mlflow_url))
    print(smoke_mod.format_smoke(summary))
    print(f"smoke: {run_root / 'smoke.json'}")
    return 1 if summary.get("stalled") else 0


def _report(args: argparse.Namespace) -> int:
    def load(run: str) -> dict | None:
        root = _record_root(run)
        return None if root is None else report_mod.load_run(root)

    small, claude = load(args.small), load(args.claude)
    if small is None or claude is None:
        return 2
    try:
        if args.report_cmd == "anchors":
            report = report_mod.anchors(small, claude)
        else:
            swaps = {}
            for item in args.run:
                name, sep, run = item.partition("=")
                if not sep or not name or not run:
                    raise report_mod.ReportError(f"--run wants NAME=RUN, got {item!r}")
                loaded = load(run)
                if loaded is None:
                    return 2
                swaps[name] = loaded
            report = report_mod.callsites(small, claude, swaps)
    except (report_mod.ReportError, RecordError, OSError, ValueError) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    run_id = f"report-{report['kind']}-{new_run_id()}"
    out = Path(args.out) if args.out else paths.rsi_home() / "reports" / run_id
    js, md = report_mod.write_report(report, out)
    print(md.read_text(), end="")
    print(f"report: {js}\nreport: {md}")
    line = ledger.entry(
        "report",
        run_id,
        out,
        params={
            "report": report["kind"],
            "split": report["split"],
            "spec_hash": report["spec_hash"],
            "small": report["runs"]["small"]["run_id"],
            "claude": report["runs"]["claude"]["run_id"],
            **{f"swap_{n}": sw["run_id"] for n, sw in report.get("swaps", {}).items()},
        },
        metrics=report_mod.metrics(report),
    )
    ledger.track(line, _logger(args.mlflow_url))
    return 0


def _callsites(args: argparse.Namespace) -> int:
    out = Path(args.out).expanduser() if args.out else paths.rsi_home() / "candidates" / "callsites"
    try:
        folders = callsites.write_plan(out, force=args.force)
    except (FileExistsError, CandidateError) as err:
        print(f"rsi: {err}", file=sys.stderr)
        return 2
    for folder in folders:
        models = load_candidate(folder).models
        on_small = sorted(s for s, p in models.items() if p == callsites.SMALL)
        print(f"{folder.name:14} small: {', '.join(on_small) or '-'}")
    print(f"candidates: {out}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "eval":
        spec = load_spec(args.spec)
        if args.split:
            spec = with_split(spec, args.split)
        try:
            cand = load_candidate(args.candidate) if args.candidate else None
            runner = make_runner(args, cand)
            pool = pool_runners(runner, args.pool)
            path = evaluate(
                spec,
                runner,
                repo=paths.repo_root(),
                candidate=cand.id if cand else "baseline",
                parent=cand.parent if cand else None,
                candidate_meta=cand.meta() if cand else None,
                seeds=_parse_seeds(args.seeds),
                run_id=args.run_id,
                pool=pool,
            )
        except (
            FrozenEvaluatorError,
            SpecError,
            RecordError,
            CandidateError,
            judge_mod.CalibrationError,
            splits.SplitError,
        ) as err:
            print(f"rsi: {err}", file=sys.stderr)
            return 2
        except UsageLimitError as err:
            print(f"rsi: {err}", file=sys.stderr)
            return 3
        except subprocess.CalledProcessError as err:
            print(
                f"rsi: vellum_eval failed (exit {err.returncode}); see its output above",
                file=sys.stderr,
            )
            return 2
        record = load_record(path)
        print(format_record(record))
        print(f"record: {path}")
        ledger.track(ledger.record_entry(record, path.parent), _logger(args.mlflow_url))
        return 0
    if args.cmd == "compare":
        return _compare(args)
    if args.cmd == "train":
        return _train(args)
    if args.cmd == "eval-model":
        return _eval_model(args)
    if args.cmd == "gepa":
        return _gepa(args)
    if args.cmd == "optimize":
        return _optimize(args)
    if args.cmd == "diagnose":
        run_root = _record_root(args.run)
        if run_root is None:
            return 2
        print(format_failures(diagnose(run_root)))
        print(f"labels: {run_root / 'failures.jsonl'}")
        return 0
    if args.cmd == "probe":
        return _probe(args)
    if args.cmd == "judge":
        return _judge(args)
    if args.cmd == "judge-serve":
        return _judge_serve(args)
    if args.cmd == "smoke":
        return _smoke(args)
    if args.cmd == "splits":
        return _splits(args)
    if args.cmd == "report":
        return _report(args)
    if args.cmd == "callsites":
        return _callsites(args)
    if args.cmd == "baseline":
        return _baseline(args)
    if args.cmd == "mlflow":
        return _mlflow(args)
    if args.cmd == "export":
        return _export(args)
    if args.cmd == "backup":
        return _backup(args)
    return 1


if __name__ == "__main__":
    sys.exit(main())
