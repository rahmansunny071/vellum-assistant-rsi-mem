"""`rsi train sft` and `rsi eval-model`: QLoRA adapters on a small local model, scored on test.

Training wraps mlx-lm's LoRA trainer (`python -m mlx_lm lora`, MIT, Apple Silicon only, the `train`
extra) with a committed config (`rsi/train/sft.toml`). Data is convomem-arena's `train_export`
rows; every row's persona is checked against the dev/test split here too, so a test persona never
reaches the trainer even if the export was built wrong.

Scoring serves the base model, with or without the adapter, on `mlx_lm.server` (loopback) and runs
convomem-arena's `score_export` on rows of **test** personas: the context-mode prompt, graded by the
official judges on local Ollama. Training loss and exact-match rewards are not results.

Data, adapters and scores live under `~/.vellum-rsi/models/`, never in the repo.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
import tomllib
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from rsi import paths

TRAIN_DIR = Path(__file__).resolve().parents[2] / "train"
SFT_CONFIG = TRAIN_DIR / "sft.toml"
GRPO_CONFIG = TRAIN_DIR / "grpo.toml"
GRPO_REWARDS = TRAIN_DIR / "grpo_rewards.py"
DPO_CONFIG = TRAIN_DIR / "dpo.toml"
# mlx_lm_lora.train copies a `-c` YAML key only onto arguments whose parser default is None; these
# have other defaults (5.10.2), so they are passed as flags, which win.
MLX_LM_LORA_FLAGS = (
    "group_size",
    "max_completion_length",
    "temperature",
    "epsilon",
    "gradient_accumulation_steps",
    "dpo_cpo_loss_type",
    "delta",
)
# exact_match scores these only, so GRPO trains on these only.
FACT_CATEGORIES = ("user_facts", "assistant_facts", "changing_facts")
CATEGORIES = {
    "user_facts",
    "assistant_facts",
    "changing_facts",
    "abstention",
    "preferences",
    "implicit_connections",
}

Run = Callable[..., object]


class TrainError(ValueError):
    pass


def persona_split(persona_file: str, test_fraction: float = 0.3) -> str:
    """The persona's split, the same stable hash as `convomem_arena.data.persona_split`.

    rsi doesn't import convomem-arena (it is the frozen evaluator, installed apart), so the rule is
    repeated here as a guard and pinned against convomem-arena's own test names in the tests.
    """
    digest = hashlib.sha256(persona_file.encode("utf-8")).digest()
    return "test" if int.from_bytes(digest[:8], "big") / 2**64 < test_fraction else "dev"


def models_dir() -> Path:
    return paths.rsi_home() / "models"


def mlx_command() -> list[str]:
    """`RSI_MLX_PYTHON` (a shell-style prefix), else this interpreter, with mlx-lm installed."""
    env = os.environ.get("RSI_MLX_PYTHON")
    return shlex.split(env) if env else [sys.executable]


def arena_command() -> list[str]:
    """`RSI_ARENA_PYTHON`: a Python that has convomem-arena installed (e.g. `uv run --project ...
    python`)."""
    env = os.environ.get("RSI_ARENA_PYTHON")
    if not env:
        raise TrainError(
            "set RSI_ARENA_PYTHON to a Python with convomem-arena, e.g. "
            '"uv run --project ../../convomem-arena python"'
        )
    return shlex.split(env)


@dataclass(frozen=True)
class SftConfig:
    raw: dict

    @property
    def base(self) -> str:
        return self.raw["model"]["base"]

    @property
    def valid_fraction(self) -> float:
        return float(self.raw["data"]["valid_fraction"])

    def mlx_options(self, data: Path, adapter: Path, base: str | None = None) -> dict:
        t, lora = self.raw["train"], self.raw["lora"]
        return {
            "model": base or self.base,
            "train": True,
            "fine_tune_type": "lora",
            "data": str(data),
            "adapter_path": str(adapter),
            "num_layers": int(lora["num_layers"]),
            "lora_parameters": {
                "rank": int(lora["rank"]),
                "scale": float(lora["scale"]),
                "dropout": float(lora["dropout"]),
            },
            **{k: t[k] for k in sorted(t)},
        }


def read_config(path: Path, required: dict[str, list[str]]) -> dict:
    """A training TOML with every `required` section key present and a valid `valid_fraction`."""
    try:
        raw = tomllib.loads(Path(path).read_text())
        for section, keys in required.items():
            for key in keys:
                raw[section][key]
    except FileNotFoundError:
        raise TrainError(f"no training config at {path}") from None
    except KeyError as err:
        raise TrainError(f"{path} is missing {err}") from None
    if not 0 < float(raw["data"]["valid_fraction"]) < 1:
        raise TrainError("data.valid_fraction must be between 0 and 1")
    return raw


def load_sft_config(path: Path = SFT_CONFIG) -> SftConfig:
    required = {
        "model": ["base"],
        "lora": ["rank", "scale", "dropout", "num_layers"],
        "train": ["iters", "batch_size", "learning_rate", "max_seq_length", "seed"],
        "data": ["valid_fraction"],
    }
    return SftConfig(read_config(path, required))


def to_yaml(data: dict, indent: int = 0) -> str:
    """A YAML mapping of scalars and nested mappings (all mlx-lm's config needs; no PyYAML)."""
    lines = []
    for key, value in data.items():
        pad = " " * indent
        if isinstance(value, dict):
            lines.append(f"{pad}{key}:")
            lines.append(to_yaml(value, indent + 2))
        elif isinstance(value, bool):
            lines.append(f"{pad}{key}: {'true' if value else 'false'}")
        elif isinstance(value, int | float):
            lines.append(f"{pad}{key}: {value!r}")
        else:
            lines.append(f"{pad}{key}: {json.dumps(str(value))}")
    return "\n".join(lines)


def read_export(path: Path, category: str) -> list[dict]:
    if not path.is_file():
        raise TrainError(f"no export at {path}: run convomem_arena.train_export --split dev first")
    rows = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
    if not rows:
        raise TrainError(f"{path} has no rows")
    wrong = {r.get("category") for r in rows} - {category}
    if wrong:
        raise TrainError(f"{path} has rows of other categories: {sorted(map(str, wrong))}")
    return rows


def prepare_data(
    rows: list[dict], out: Path, valid_fraction: float, to_row: Callable[[dict], dict]
) -> dict[str, int]:
    """Write `train.jsonl` / `valid.jsonl` (`to_row` of each row), split by persona.

    Refuses any row of a test persona: trainers read dev only.
    """
    held_out = sorted({r["persona"] for r in rows if persona_split(r["persona"]) == "test"})
    if held_out:
        raise TrainError(f"export has {len(held_out)} test persona(s); trainers read dev only")
    personas = sorted({r["persona"] for r in rows})
    if len(personas) < 2:
        raise TrainError("need rows from at least two personas to hold one out for validation")

    def bucket(p: str) -> float:
        return int.from_bytes(hashlib.sha256(f"valid:{p}".encode()).digest()[:8], "big") / 2**64

    valid = {p for p in personas if bucket(p) < valid_fraction} or {personas[-1]}
    if valid == set(personas):
        valid = {personas[-1]}
    out.mkdir(parents=True, exist_ok=True)
    counts = {"train": 0, "valid": 0}
    files = {name: (out / f"{name}.jsonl").open("w", encoding="utf-8") for name in counts}
    try:
        for r in rows:
            name = "valid" if r["persona"] in valid else "train"
            files[name].write(json.dumps(to_row(r), ensure_ascii=False) + "\n")
            counts[name] += 1
    finally:
        for f in files.values():
            f.close()
    counts["personas_train"] = len(personas) - len(valid)
    counts["personas_valid"] = len(valid)
    return counts


def prepare_sft_data(rows: list[dict], out: Path, valid_fraction: float) -> dict[str, int]:
    """mlx-lm (prompt, completion) rows, split by persona; test personas are refused."""
    return prepare_data(
        rows, out, valid_fraction, lambda r: {"prompt": r["prompt"], "completion": r["answer"]}
    )


def train_sft(
    category: str,
    export_dir: Path,
    cfg: SftConfig,
    *,
    base: str | None = None,
    name: str | None = None,
    run: Run = subprocess.run,
    home: Path | None = None,
) -> Path:
    """Train one adapter; return its folder (with `manifest.json`)."""
    if category not in CATEGORIES:
        raise TrainError(f"unknown category {category!r}")
    root = home or models_dir()
    name = name or f"sft-{category}-{time.strftime('%Y%m%d-%H%M%S')}"
    adapter = root / "adapters" / name
    if adapter.exists():
        raise TrainError(f"{adapter} exists; pick another --name")
    rows = read_export(export_dir / f"{category}.jsonl", category)
    data = root / "data" / name
    counts = prepare_sft_data(rows, data, cfg.valid_fraction)
    adapter.mkdir(parents=True)
    options = cfg.mlx_options(data, adapter, base)
    config_file = adapter / "rsi_lora_config.yaml"
    config_file.write_text(to_yaml(options) + "\n")
    manifest = {
        "kind": "sft",
        "category": category,
        "base": options["model"],
        "config": cfg.raw,
        "data": counts,
        "export": str(export_dir),
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (adapter / "manifest.json").write_text(json.dumps(manifest, indent=1))
    started = time.time()
    run([*mlx_command(), "-m", "mlx_lm", "lora", "-c", str(config_file)], check=True)
    manifest["train_seconds"] = round(time.time() - started)
    (adapter / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return adapter


# --------------------------------------------------------------------------- GRPO


@dataclass(frozen=True)
class GrpoConfig:
    raw: dict

    @property
    def base(self) -> str:
        return self.raw["model"]["base"]

    @property
    def valid_fraction(self) -> float:
        return float(self.raw["data"]["valid_fraction"])

    @property
    def system(self) -> str:
        return str(self.raw["data"]["system"])

    def mlx_options(self, data: Path, adapter: Path, base: str | None = None) -> dict:
        """The `mlx_lm_lora.train -c` config: GRPO with the `convomem_exact` reward."""
        t, lora = self.raw["train"], self.raw["lora"]
        return {
            "model": base or self.base,
            "train": True,
            "train_mode": "grpo",
            "train_type": "lora",
            "data": str(data),
            "adapter_path": str(adapter),
            "num_layers": int(lora["num_layers"]),
            "lora_parameters": {
                "rank": int(lora["rank"]),
                "scale": float(lora["scale"]),
                "dropout": float(lora["dropout"]),
            },
            "fuse": False,
            "reward_functions_file": str(GRPO_REWARDS),
            "reward_functions": "convomem_exact",
            **{k: t[k] for k in sorted(t)},
        }


def load_grpo_config(path: Path = GRPO_CONFIG) -> GrpoConfig:
    required = {
        "model": ["base"],
        "lora": ["rank", "scale", "dropout", "num_layers"],
        "train": ["iters", "group_size", "max_completion_length", "learning_rate", "seed"],
        "data": ["valid_fraction", "system"],
    }
    return GrpoConfig(read_config(path, required))


def mlx_lm_lora_command(config_file: Path, options: dict) -> list[str]:
    """`mlx_lm_lora.train -c <yaml>`, plus flags for the keys a `-c` config can't set."""
    argv = [*mlx_command(), "-m", "mlx_lm_lora.train", "-c", str(config_file)]
    for key in MLX_LM_LORA_FLAGS:
        if key in options:
            argv += ["--" + key.replace("_", "-"), str(options[key])]
    return argv


def grpo_row(row: dict, system: str) -> dict:
    """mlx-lm-lora GRPODataset row; `type` carries what the reward needs, as JSON."""
    meta = {
        "category": row["category"],
        "question": row["question"],
        "evidence_messages": row.get("evidence_messages", []),
    }
    return {
        "prompt": row["prompt"],
        "answer": row["answer"],
        "system": system,
        "type": json.dumps(meta, ensure_ascii=False),
    }


def train_grpo(
    categories: list[str],
    export_dir: Path,
    cfg: GrpoConfig,
    *,
    base: str | None = None,
    name: str | None = None,
    run: Run = subprocess.run,
    home: Path | None = None,
) -> Path:
    """Train one GRPO adapter on fact categories (exact_match reward); return its folder."""
    if not categories:
        raise TrainError("pass at least one category")
    other = [c for c in categories if c not in FACT_CATEGORIES]
    if other:
        raise TrainError(
            f"GRPO's exact_match reward scores {', '.join(FACT_CATEGORIES)} only, not "
            f"{', '.join(other)}"
        )
    root = home or models_dir()
    name = name or f"grpo-{'-'.join(categories)}-{time.strftime('%Y%m%d-%H%M%S')}"
    adapter = root / "adapters" / name
    if adapter.exists():
        raise TrainError(f"{adapter} exists; pick another --name")
    rows = [r for c in categories for r in read_export(export_dir / f"{c}.jsonl", c)]
    data = root / "data" / name
    counts = prepare_data(rows, data, cfg.valid_fraction, lambda r: grpo_row(r, cfg.system))
    adapter.mkdir(parents=True)
    options = cfg.mlx_options(data, adapter, base)
    config_file = adapter / "rsi_grpo_config.yaml"
    config_file.write_text(to_yaml(options) + "\n")
    manifest = {
        "kind": "grpo",
        "categories": categories,
        "reward": "convomem_exact",
        "base": options["model"],
        "config": cfg.raw,
        "data": counts,
        "export": str(export_dir),
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (adapter / "manifest.json").write_text(json.dumps(manifest, indent=1))
    started = time.time()
    run(mlx_lm_lora_command(config_file, options), check=True)
    if not (adapter / "adapters.safetensors").exists():
        raise TrainError(f"mlx-lm-lora wrote no adapters.safetensors in {adapter}; see its output")
    manifest["train_seconds"] = round(time.time() - started)
    (adapter / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return adapter


# --------------------------------------------------------------------------- scoring


def wait_for_server(url: str, timeout_s: float = 600, opener=urllib.request.urlopen) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with opener(url.rstrip("/") + "/models", timeout=10):
                return
        except OSError:
            time.sleep(3)
    raise TrainError(f"model server at {url} did not come up in {timeout_s:.0f}s")


def check_test_rows(paths_: list[Path]) -> None:
    """Scoring is on held-out personas: refuse rows of dev personas (they may be training data)."""
    for path in paths_:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip() and persona_split(json.loads(line)["persona"]) != "test":
                raise TrainError(
                    f"{path} has dev-persona rows; score on an export built with --split test"
                )


@dataclass
class ModelServer:
    """`mlx_lm.server` for one model (and adapter), on a loopback port."""

    base: str
    adapter: Path | None = None
    port: int = 8091
    popen: Callable[..., subprocess.Popen] = subprocess.Popen
    wait: Callable[[str], None] = wait_for_server

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def __enter__(self) -> ModelServer:
        argv = [*mlx_command(), "-m", "mlx_lm", "server", "--model", self.base]
        argv += ["--host", "127.0.0.1", "--port", str(self.port)]
        if self.adapter:
            argv += ["--adapter-path", str(self.adapter)]
        self.proc = self.popen(argv)
        try:
            self.wait(self.url)
        except Exception:
            self.proc.terminate()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.proc.terminate()
        try:
            self.proc.wait(timeout=60)
        except subprocess.TimeoutExpired:
            self.proc.kill()


# mlx_lm.server attaches --adapter-path only to requests naming this model, so every scoring
# request names it (a request naming the base repo id reloads the base without the adapter).
SERVED_MODEL = "default_model"


def score_model(
    rows: list[Path],
    base: str,
    adapter: Path | None,
    out: Path,
    *,
    limit: int | None = None,
    judge_model: str = "qwen3:30b-a3b",
    server: Callable[..., ModelServer] = ModelServer,
    run: Run = subprocess.run,
) -> dict:
    """Serve the model, run convomem-arena's score_export on `rows`; return its summary."""
    check_test_rows(rows)
    extra = ["--limit", str(limit)] if limit else []
    run_score_export(rows, base, adapter, out, extra, judge_model, server, run)
    return json.loads((out / "summary.json").read_text())


def run_score_export(
    rows: list[Path],
    base: str,
    adapter: Path | None,
    out: Path,
    extra: list[str],
    judge_model: str,
    server: Callable[..., ModelServer],
    run: Run,
) -> None:
    """convomem-arena's score_export against a served model (`extra`: more score_export flags)."""
    with server(base=base, adapter=adapter) as srv:
        argv = [*arena_command(), "-m", "convomem_arena.score_export", "--rows"]
        argv += [str(r) for r in rows]
        argv += ["--model-url", srv.url, "--model", SERVED_MODEL, "--judge-model", judge_model]
        argv += ["--out", str(out), *extra]
        run(argv, check=True)


def compare_table(base: dict, adapted: dict) -> dict[str, dict]:
    """Per category: base and adapter accuracy, delta and n (aggregates only)."""
    table = {}
    for cat in sorted(set(base["categories"]) | set(adapted["categories"])):
        b = base["categories"].get(cat, {}).get("accuracy")
        a = adapted["categories"].get(cat, {}).get("accuracy")
        table[cat] = {
            "n": base["categories"].get(cat, {}).get("n", 0),
            "base": b,
            "adapter": a,
            "delta": None if a is None or b is None else round(a - b, 4),
        }
    return table


# --------------------------------------------------------------------------- DPO


@dataclass(frozen=True)
class DpoConfig:
    raw: dict

    @property
    def base(self) -> str:
        return self.raw["model"]["base"]

    @property
    def valid_fraction(self) -> float:
        return float(self.raw["data"]["valid_fraction"])

    @property
    def sample(self) -> dict:
        return self.raw["sample"]

    def mlx_options(self, data: Path, adapter: Path, base: str | None = None) -> dict:
        """The `mlx_lm_lora.train -c` config for DPO on judged (chosen, rejected) pairs."""
        t, lora = self.raw["train"], self.raw["lora"]
        return {
            "model": base or self.base,
            "train": True,
            "train_mode": "dpo",
            "train_type": "lora",
            "fuse": False,
            "data": str(data),
            "adapter_path": str(adapter),
            "num_layers": int(lora["num_layers"]),
            "lora_parameters": {
                "rank": int(lora["rank"]),
                "scale": float(lora["scale"]),
                "dropout": float(lora["dropout"]),
            },
            **{k: t[k] for k in sorted(t)},
        }


def load_dpo_config(path: Path = DPO_CONFIG) -> DpoConfig:
    required = {
        "model": ["base"],
        "lora": ["rank", "scale", "dropout", "num_layers"],
        "train": ["iters", "beta", "learning_rate", "max_seq_length", "seed"],
        "sample": ["samples", "temperature", "judge_model"],
        "data": ["valid_fraction"],
    }
    raw = read_config(path, required)
    if int(raw["sample"]["samples"]) < 2 or float(raw["sample"]["temperature"]) <= 0:
        raise TrainError("sample.samples must be at least 2 and sample.temperature above 0")
    return DpoConfig(raw)


def judged_pairs(rows: list[dict], replies: list[dict]) -> list[dict]:
    """One (chosen, rejected) pair per row that has a judged-right and a judged-wrong reply.

    Replies without a verdict (errors) are never used.
    """
    by_id: dict[str, dict[bool, str]] = {}
    for r in sorted(replies, key=lambda x: (x["id"], x.get("sample", 0))):
        if r.get("right") is None or not r.get("reply"):
            continue
        by_id.setdefault(r["id"], {}).setdefault(bool(r["right"]), r["reply"])
    pairs = []
    for row in rows:
        got = by_id.get(row["id"], {})
        if True in got and False in got:
            pairs.append(
                {
                    "persona": row["persona"],
                    "prompt": row["prompt"],
                    "chosen": got[True],
                    "rejected": got[False],
                }
            )
    return pairs


def train_dpo(
    categories: list[str],
    export_dir: Path,
    cfg: DpoConfig,
    *,
    base: str | None = None,
    name: str | None = None,
    limit: int | None = None,
    run: Run = subprocess.run,
    server: Callable[..., ModelServer] = ModelServer,
    home: Path | None = None,
) -> Path:
    """Sample and judge replies of the base model on dev rows, then DPO on the judged pairs."""
    if not categories:
        raise TrainError("pass at least one category")
    unknown = [c for c in categories if c not in CATEGORIES]
    if unknown:
        raise TrainError(f"unknown category {', '.join(unknown)}")
    root = home or models_dir()
    name = name or f"dpo-{'-'.join(categories)}-{time.strftime('%Y%m%d-%H%M%S')}"
    adapter = root / "adapters" / name
    if adapter.exists():
        raise TrainError(f"{adapter} exists; pick another --name")
    files = [export_dir / f"{c}.jsonl" for c in categories]
    rows = [r for c, f in zip(categories, files, strict=True) for r in read_export(f, c)]
    held_out = sorted({r["persona"] for r in rows if persona_split(r["persona"]) == "test"})
    if held_out:
        raise TrainError(f"export has {len(held_out)} test persona(s); trainers read dev only")
    model = base or cfg.base
    data = root / "data" / name
    samples = data / "samples"
    s = cfg.sample
    extra = ["--samples", str(int(s["samples"])), "--temperature", str(float(s["temperature"]))]
    if limit:
        extra += ["--limit", str(limit)]  # score_export takes the first `limit` rows of each file
        rows = [r for c in categories for r in [x for x in rows if x["category"] == c][:limit]]
    started = time.time()
    run_score_export(files, model, None, samples, extra, str(s["judge_model"]), server, run)
    sample_seconds = round(time.time() - started)
    replies = [
        json.loads(x)
        for x in (samples / "replies.jsonl").read_text(encoding="utf-8").splitlines()
        if x.strip()
    ]
    pairs = judged_pairs(rows, replies)
    if not pairs:
        raise TrainError("no row got both a right and a wrong reply; nothing to train on")
    counts = prepare_data(
        pairs,
        data,
        cfg.valid_fraction,
        lambda p: {"prompt": p["prompt"], "chosen": p["chosen"], "rejected": p["rejected"]},
    )
    adapter.mkdir(parents=True)
    options = cfg.mlx_options(data, adapter, model)
    config_file = adapter / "rsi_dpo_config.yaml"
    config_file.write_text(to_yaml(options) + "\n")
    manifest = {
        "kind": "dpo",
        "categories": categories,
        "base": model,
        "config": cfg.raw,
        "data": {"rows": len(rows), "pairs": len(pairs), **counts},
        "sample_seconds": sample_seconds,
        "export": str(export_dir),
        "started": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    (adapter / "manifest.json").write_text(json.dumps(manifest, indent=1))
    started = time.time()
    run(mlx_lm_lora_command(config_file, options), check=True)
    if not (adapter / "adapters.safetensors").exists():
        raise TrainError(f"mlx-lm-lora wrote no adapters.safetensors in {adapter}; see its output")
    manifest["train_seconds"] = round(time.time() - started)
    (adapter / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return adapter
