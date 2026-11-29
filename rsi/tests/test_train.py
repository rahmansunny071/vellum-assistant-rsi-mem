"""QLoRA training and model scoring with mlx-lm and score_export mocked."""

import json
from pathlib import Path

import pytest

from rsi import cli, train
from rsi.train import TrainError, persona_split


def test_persona_split_matches_convomem_arena():
    # Names pinned in convomem-arena's own tests for persona_split.
    for name in ("p0_Tester.json",):
        assert persona_split(name) == "test"
    for name in ("me.json", "p1_Tester.json"):
        assert persona_split(name) == "dev"


def dev_personas(n):
    out, i = [], 0
    while len(out) < n:
        name = f"persona{i}.json"
        if persona_split(name) == "dev":
            out.append(name)
        i += 1
    return out


def test_persona_helper_sanity():
    assert all(persona_split(p) == "dev" for p in dev_personas(5))


def rows(category, personas, per=3):
    return [
        {
            "id": f"{category}/{p}/{i}",
            "category": category,
            "persona": p,
            "evidence_count": 1,
            "prompt": f"CONTEXT for {p} {i}",
            "answer": f"answer {i}",
            "question": "q",
            "evidence_messages": [],
        }
        for p in personas
        for i in range(per)
    ]


def write_export(folder: Path, category: str, data: list[dict]) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{category}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in data))
    return folder


def test_config_and_yaml():
    cfg = train.load_sft_config()
    assert cfg.base.startswith("mlx-community/Qwen3-4B-Instruct-2507")
    opts = cfg.mlx_options(Path("/d"), Path("/a"))
    assert opts["mask_prompt"] is True and opts["lora_parameters"]["rank"] == 8
    text = train.to_yaml(opts)
    assert "lora_parameters:\n  rank: 8\n" in text
    assert "train: true" in text and 'data: "/d"' in text
    assert "learning_rate: 0.0001" in text


def test_prepare_data_splits_by_persona_and_refuses_test(tmp_path):
    personas = dev_personas(10)
    counts = train.prepare_sft_data(rows("changing_facts", personas), tmp_path / "d", 0.1)
    assert counts["train"] + counts["valid"] == 30 and counts["valid"] >= 3
    tr = [json.loads(x) for x in (tmp_path / "d/train.jsonl").read_text().splitlines()]
    va = [json.loads(x) for x in (tmp_path / "d/valid.jsonl").read_text().splitlines()]
    assert set(tr[0]) == {"prompt", "completion"}
    train_p = {r["prompt"].split()[2] for r in tr}
    valid_p = {r["prompt"].split()[2] for r in va}
    assert not train_p & valid_p
    with pytest.raises(TrainError, match="test persona"):
        train.prepare_sft_data(rows("changing_facts", ["p0_Tester.json"]), tmp_path / "e", 0.1)
    with pytest.raises(TrainError, match="two personas"):
        train.prepare_sft_data(rows("changing_facts", personas[:1]), tmp_path / "f", 0.1)


def test_train_sft_runs_mlx_with_committed_config(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_MLX_PYTHON", "mlxpy")
    export = write_export(tmp_path / "x", "abstention", rows("abstention", dev_personas(4)))
    calls = []
    adapter = train.train_sft(
        "abstention",
        export,
        train.load_sft_config(),
        name="a1",
        run=lambda argv, check: calls.append(argv),
        home=tmp_path / "models",
    )
    assert calls[0][:4] == ["mlxpy", "-m", "mlx_lm", "lora"]
    cfg_text = Path(calls[0][-1]).read_text()
    assert f'adapter_path: "{adapter}"' in cfg_text
    manifest = json.loads((adapter / "manifest.json").read_text())
    assert manifest["category"] == "abstention" and "train_seconds" in manifest
    assert (tmp_path / "models/data/a1/train.jsonl").exists()
    with pytest.raises(TrainError, match="exists"):
        train.train_sft(
            "abstention", export, train.load_sft_config(), name="a1", home=tmp_path / "models"
        )


def test_train_refuses_wrong_category_rows(tmp_path):
    export = write_export(tmp_path / "x", "abstention", rows("preferences", dev_personas(3)))
    with pytest.raises(TrainError, match="other categories"):
        train.train_sft("abstention", export, train.load_sft_config(), home=tmp_path)
    with pytest.raises(TrainError, match="unknown category"):
        train.train_sft("nope", export, train.load_sft_config(), home=tmp_path)


class FakeServer:
    started: list = []

    def __init__(self, base, adapter):
        self.base, self.adapter = base, adapter

    def __enter__(self):
        FakeServer.started.append((self.base, self.adapter))
        self.url = "http://127.0.0.1:9999/v1"
        return self

    def __exit__(self, *exc):
        pass


def fake_score(acc):
    def run(argv, check):
        out = Path(argv[argv.index("--out") + 1])
        out.mkdir(parents=True)
        cats = {"changing_facts": {"n": 4, "right": int(acc * 4), "errors": 0, "accuracy": acc}}
        (out / "summary.json").write_text(json.dumps({"categories": cats}))

    return run


def test_score_model_refuses_dev_rows_and_compares(tmp_path, monkeypatch):
    monkeypatch.setenv("RSI_ARENA_PYTHON", "arenapy")
    dev = write_export(tmp_path / "dev", "changing_facts", rows("changing_facts", dev_personas(2)))
    with pytest.raises(TrainError, match="dev-persona"):
        train.score_model(
            [dev / "changing_facts.jsonl"], "b", None, tmp_path / "o", server=FakeServer
        )
    test = write_export(
        tmp_path / "t", "changing_facts", rows("changing_facts", ["p0_Tester.json"])
    )
    calls = []

    def run(argv, check):
        calls.append(argv)
        fake_score(0.5 if "--model" in argv and len(calls) == 1 else 0.75)(argv, check)

    f = [test / "changing_facts.jsonl"]
    base = train.score_model(f, "b", None, tmp_path / "base", server=FakeServer, run=run)
    adapted = train.score_model(f, "b", Path("/ad"), tmp_path / "ad", server=FakeServer, run=run)
    assert calls[0][:3] == ["arenapy", "-m", "convomem_arena.score_export"]
    assert "http://127.0.0.1:9999/v1" in calls[0]
    # the adapter is only applied to requests naming mlx_lm.server's default model
    for argv in calls:
        assert argv[argv.index("--model") + 1] == "default_model"
    assert FakeServer.started[-1] == ("b", Path("/ad"))
    table = train.compare_table(base, adapted)
    assert table["changing_facts"] == {"n": 4, "base": 0.5, "adapter": 0.75, "delta": 0.25}


def test_arena_python_required(monkeypatch):
    monkeypatch.delenv("RSI_ARENA_PYTHON", raising=False)
    with pytest.raises(TrainError, match="RSI_ARENA_PYTHON"):
        train.arena_command()


def test_model_server_command(monkeypatch):
    monkeypatch.setenv("RSI_MLX_PYTHON", "mlxpy")
    seen = []

    class P:
        def terminate(self):
            seen.append("term")

        def wait(self, timeout):
            return 0

    srv = train.ModelServer(
        "b",
        Path("/ad"),
        port=8123,
        popen=lambda a: seen.append(a) or P(),
        wait=lambda url: seen.append(url),
    )
    with srv:
        pass
    assert seen[0] == [
        "mlxpy",
        "-m",
        "mlx_lm",
        "server",
        "--model",
        "b",
        "--host",
        "127.0.0.1",
        "--port",
        "8123",
        "--adapter-path",
        "/ad",
    ]
    assert seen[1] == "http://127.0.0.1:8123/v1" and seen[-1] == "term"


def test_cli_eval_model(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("RSI_HOME", str(tmp_path / "home"))
    test = write_export(
        tmp_path / "t", "changing_facts", rows("changing_facts", ["p0_Tester.json"])
    )
    accs = iter([0.5, 0.75])

    def score(rows_, base, adapter, out, **kw):
        a = next(accs)
        return {"categories": {"changing_facts": {"n": 4, "accuracy": a}}}

    monkeypatch.setattr(train, "score_model", score)
    argv = ["eval-model", "--rows", str(test / "changing_facts.jsonl"), "--base", "b"]
    assert cli.main([*argv, "--adapter", "/ad", "--name", "e1"]) == 0
    saved = json.loads((tmp_path / "home/models/evals/e1/comparison.json").read_text())
    assert saved["table"]["changing_facts"]["delta"] == 0.25
    assert cli.main(["eval-model", "--rows", str(tmp_path / "nope"), "--base", "b"]) == 2
