"""GRPO: config, data rows, the trainer command and the reward module (all offline, faked)."""

import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest
from test_train import dev_personas, rows, write_export

from rsi import cli, train
from rsi.train import TrainError

# Keys mlx-lm-lora 5.10.2 reads from a `-c` config (train.py CONFIG_DEFAULTS) that rsi writes.
MLX_LM_LORA_KEYS = {
    "model", "train", "train_mode", "train_type", "data", "adapter_path", "num_layers",
    "lora_parameters", "reward_functions_file", "reward_functions", "iters", "batch_size",
    "group_size", "max_completion_length", "temperature", "beta", "learning_rate",
    "max_seq_length", "grad_checkpoint", "steps_per_eval", "save_every", "val_batches", "seed",
    "fuse",
}  # fmt: skip


def test_grpo_config_options():
    cfg = train.load_grpo_config()
    assert cfg.base == "mlx-community/Qwen3-1.7B-4bit"
    opts = cfg.mlx_options(Path("/d"), Path("/a"))
    assert set(opts) <= MLX_LM_LORA_KEYS
    assert opts["train_mode"] == "grpo" and opts["reward_functions"] == "convomem_exact"
    assert Path(opts["reward_functions_file"]) == train.GRPO_REWARDS
    assert train.GRPO_REWARDS.exists()
    assert 'train_mode: "grpo"' in train.to_yaml(opts)


def test_grpo_config_missing_key(tmp_path):
    bad = tmp_path / "g.toml"
    bad.write_text('[model]\nbase = "x"\n')
    with pytest.raises(TrainError, match="missing"):
        train.load_grpo_config(bad)


def test_train_grpo_rows_and_command(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_MLX_PYTHON", "mlxpy")
    personas = dev_personas(4)
    export = write_export(tmp_path / "x", "changing_facts", rows("changing_facts", personas))
    write_export(export, "user_facts", rows("user_facts", personas))
    calls = []

    def run(argv, check):
        calls.append(argv)
        (Path(argv[4]).parent / "adapters.safetensors").write_bytes(b"")

    adapter = train.train_grpo(
        ["changing_facts", "user_facts"],
        export,
        train.load_grpo_config(),
        name="g1",
        run=run,
        home=tmp_path / "models",
    )
    assert calls[0][:3] == ["mlxpy", "-m", "mlx_lm_lora.train"]
    assert calls[0][3] == "-c" and Path(calls[0][4]).parent == adapter
    # keys whose mlx-lm-lora parser default is not None only take effect as flags
    flags = calls[0][5:]
    assert flags[flags.index("--group-size") + 1] == "4"
    assert flags[flags.index("--max-completion-length") + 1] == "256"
    assert flags[flags.index("--temperature") + 1] == "0.8"
    data = tmp_path / "models/data/g1"
    out = [json.loads(x) for f in ("train", "valid") for x in (data / f"{f}.jsonl").open()]
    assert len(out) == 24
    assert set(out[0]) == {"prompt", "answer", "system", "type"}
    meta = json.loads(out[0]["type"])
    assert set(meta) == {"category", "question", "evidence_messages"}
    assert {json.loads(r["type"])["category"] for r in out} == {"changing_facts", "user_facts"}
    manifest = json.loads((adapter / "manifest.json").read_text())
    assert manifest["kind"] == "grpo" and manifest["reward"] == "convomem_exact"
    # a run that exits 0 without writing the adapter (e.g. the reward failed to import) fails
    with pytest.raises(TrainError, match="adapters.safetensors"):
        train.train_grpo(
            ["user_facts"],
            export,
            train.load_grpo_config(),
            name="g2",
            run=lambda argv, check: None,
            home=tmp_path / "models",
        )


def test_train_grpo_refuses_non_fact_and_test_personas(tmp_path):
    export = write_export(tmp_path / "x", "abstention", rows("abstention", dev_personas(3)))
    with pytest.raises(TrainError, match="exact_match"):
        train.train_grpo(["abstention"], export, train.load_grpo_config(), home=tmp_path)
    test = write_export(tmp_path / "t", "user_facts", rows("user_facts", ["p0_Tester.json"] * 1))
    with pytest.raises(TrainError, match="test persona"):
        train.train_grpo(["user_facts"], test, train.load_grpo_config(), home=tmp_path)


def test_cli_train_grpo(tmp_path, monkeypatch, capsys):
    seen = {}

    def fake(categories, export, cfg, **kw):
        seen.update(categories=categories, base=cfg.base)
        return tmp_path / "ad"

    monkeypatch.setattr(train, "train_grpo", fake)
    assert cli.main(["train", "grpo", "--export", str(tmp_path)]) == 0
    assert seen["categories"] == ["changing_facts", "user_facts"]
    assert "adapter:" in capsys.readouterr().out


def load_rewards(monkeypatch, calls):
    """Import rsi/train/grpo_rewards.py with fake mlx-lm-lora and convomem-arena modules."""
    registry = {}

    def register(name):
        def deco(fn):
            registry[name] = fn
            return fn

        return deco

    def exact_match(reply, answer, question, category, evidence):
        calls.append((reply, answer, question, category, evidence))
        return 1.0 if answer in reply else 0.0

    fakes = {
        "mlx_lm_lora": types.ModuleType("mlx_lm_lora"),
        "mlx_lm_lora.trainer": types.ModuleType("mlx_lm_lora.trainer"),
        "mlx_lm_lora.trainer.grpo_reward_functions": types.SimpleNamespace(
            register_reward_function=register
        ),
        "convomem_arena": types.ModuleType("convomem_arena"),
        "convomem_arena.exact_match": types.SimpleNamespace(exact_match=exact_match),
    }
    for name, mod in fakes.items():
        monkeypatch.setitem(sys.modules, name, mod)
    spec = importlib.util.spec_from_file_location("grpo_rewards_t", train.GRPO_REWARDS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return registry


def test_reward_scores_answer_without_think(monkeypatch):
    calls = []
    registry = load_rewards(monkeypatch, calls)
    reward = registry["convomem_exact"]
    meta = json.dumps({"category": "changing_facts", "question": "q?", "evidence_messages": ["e"]})
    got = reward(
        prompts=["p", "p", "p"],
        completions=["<think>April 10</think>It is April 10.", "<think>April 10", "Not sure."],
        answer=["April 10", "April 10", "April 10"],
        types=[meta, meta, meta],
    )
    assert got == [1.0, 0.0, 0.0]
    assert calls[0] == ("It is April 10.", "April 10", "q?", "changing_facts", ["e"])
    assert len(calls) == 2  # an empty reply (only thinking) scores 0 without a call
