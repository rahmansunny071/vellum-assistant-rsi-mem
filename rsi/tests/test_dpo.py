"""DPO: judged pairs from sampled replies, the sampling and trainer commands (offline, faked)."""

import json
from pathlib import Path

import pytest
from test_grpo import MLX_LM_LORA_KEYS
from test_train import FakeServer, dev_personas, rows, write_export

from rsi import cli, train
from rsi.train import TrainError

DPO_KEYS = MLX_LM_LORA_KEYS | {"dpo_cpo_loss_type"}


def test_dpo_config():
    cfg = train.load_dpo_config()
    opts = cfg.mlx_options(Path("/d"), Path("/a"))
    assert set(opts) <= DPO_KEYS
    assert opts["train_mode"] == "dpo" and opts["fuse"] is False
    assert cfg.sample["samples"] >= 2


def test_dpo_config_needs_sampling(tmp_path):
    text = train.DPO_CONFIG.read_text().replace("samples = 4", "samples = 1")
    bad = tmp_path / "d.toml"
    bad.write_text(text)
    with pytest.raises(TrainError, match="at least 2"):
        train.load_dpo_config(bad)


def test_judged_pairs():
    data = rows("changing_facts", dev_personas(1), per=3)
    ids = [r["id"] for r in data]
    replies = [
        {"id": ids[0], "sample": 1, "reply": "wrong a", "right": False},
        {"id": ids[0], "sample": 0, "reply": "right a", "right": True},
        {"id": ids[0], "sample": 2, "reply": "wrong b", "right": False},
        {"id": ids[1], "sample": 0, "reply": "right", "right": True},  # no wrong reply
        {"id": ids[2], "sample": 0, "reply": "", "right": None},  # an error is never used
        {"id": ids[2], "sample": 1, "reply": "x", "right": False},
    ]
    pairs = train.judged_pairs(data, replies)
    assert pairs == [
        {"persona": data[0]["persona"], "prompt": data[0]["prompt"], "chosen": "right a",
         "rejected": "wrong a"}
    ]  # fmt: skip


def test_train_dpo_samples_then_trains(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_MLX_PYTHON", "mlxpy")
    monkeypatch.setenv("RSI_ARENA_PYTHON", "arenapy")
    personas = dev_personas(4)
    data = rows("changing_facts", personas)
    export = write_export(tmp_path / "x", "changing_facts", data)
    calls = []

    def run(argv, check):
        calls.append(argv)
        if "convomem_arena.score_export" in argv:
            out = Path(argv[argv.index("--out") + 1])
            out.mkdir(parents=True)
            lines = [
                {"id": r["id"], "sample": k, "reply": f"r{k}", "right": k == 0}
                for r in data
                for k in range(2)
            ]
            (out / "replies.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))
        else:
            (Path(argv[4]).parent / "adapters.safetensors").write_bytes(b"")

    FakeServer.started.clear()
    adapter = train.train_dpo(
        ["changing_facts"],
        export,
        train.load_dpo_config(),
        name="d1",
        run=run,
        server=FakeServer,
        home=tmp_path / "models",
    )
    sample, fit = calls
    assert sample[:3] == ["arenapy", "-m", "convomem_arena.score_export"]
    assert sample[sample.index("--samples") + 1] == "4"
    assert sample[sample.index("--temperature") + 1] == "0.8"
    assert sample[sample.index("--model") + 1] == "default_model"
    assert FakeServer.started == [("mlx-community/Qwen3-1.7B-4bit", None)]  # the base, no adapter
    assert fit[:3] == ["mlxpy", "-m", "mlx_lm_lora.train"]
    assert fit[fit.index("--dpo-cpo-loss-type") + 1] == "sigmoid"
    out = [
        json.loads(x)
        for f in ("train", "valid")
        for x in (tmp_path / f"models/data/d1/{f}.jsonl").open()
    ]  # noqa: E501
    assert len(out) == 12 and set(out[0]) == {"prompt", "chosen", "rejected"}
    assert out[0]["chosen"] == "r0" and out[0]["rejected"] == "r1"
    manifest = json.loads((adapter / "manifest.json").read_text())
    assert manifest["kind"] == "dpo" and manifest["data"]["pairs"] == 12


def test_train_dpo_refuses_test_personas_and_no_pairs(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_ARENA_PYTHON", "arenapy")
    test = write_export(tmp_path / "t", "user_facts", rows("user_facts", ["p0_Tester.json"]))
    with pytest.raises(TrainError, match="test persona"):
        train.train_dpo(["user_facts"], test, train.load_dpo_config(), home=tmp_path / "m")
    data = rows("user_facts", dev_personas(2))
    export = write_export(tmp_path / "x", "user_facts", data)

    def run(argv, check):
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True)
        lines = [{"id": r["id"], "sample": 0, "reply": "a", "right": True} for r in data]
        (out / "replies.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines))

    with pytest.raises(TrainError, match="nothing to train"):
        train.train_dpo(
            ["user_facts"],
            export,
            train.load_dpo_config(),
            run=run,
            server=FakeServer,
            home=tmp_path / "m",
        )


def test_cli_train_dpo(tmp_path, monkeypatch, capsys):
    seen = {}

    def fake(categories, export, cfg, **kw):
        seen.update(categories=categories, limit=kw["limit"])
        return tmp_path / "ad"

    monkeypatch.setattr(train, "train_dpo", fake)
    argv = ["train", "dpo", "--categories", "abstention,preferences", "--export", str(tmp_path)]
    assert cli.main([*argv, "--limit", "5"]) == 0
    assert seen == {"categories": ["abstention", "preferences"], "limit": 5}
    assert "adapter:" in capsys.readouterr().out
