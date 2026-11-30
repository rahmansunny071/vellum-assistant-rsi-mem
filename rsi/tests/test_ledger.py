import csv
import json
import sqlite3

from test_mlflow import FakeMlflow

from rsi import ledger
from rsi.mlflow import entry_logger

URL = "http://127.0.0.1:1"


def _record(run_id="r1"):
    return {
        "run_id": run_id,
        "candidate": "baseline",
        "parent": None,
        "spec_hash": "h",
        "spec": {},
        "split": "dev",
        "git_sha": "s",
        "personas": ["a", "b"],
        "seeds": [0, 1],
        "categories": {"user_facts": {"accuracy": 0.5}, "abstention": {"accuracy": None}},
        "overall": {"accuracy": 0.5},
        "per_seed": {"0": {"user_facts": 0.25}, "1": {"user_facts": 0.75}},
        "wall_seconds": 10,
    }


def test_server_down_run_is_pending_then_synced_once(tmp_path):
    down = FakeMlflow(down=True)
    line = ledger.record_entry(_record(), tmp_path / "r1")
    ledger.track(line, entry_logger(URL, post=down.post, get=down.get))
    assert ledger.latest()["r1"]["mlflow"] == "pending"
    assert ledger.latest()["r1"]["metrics"]["user_facts_accuracy_s1"] == 0.75

    up = FakeMlflow()
    logger = entry_logger(URL, post=up.post, get=up.get)
    assert ledger.sync(logger) == {"logged": 1, "failed": 0, "skipped": 0}
    assert ledger.latest()["r1"]["mlflow"] == "logged"
    assert ledger.sync(logger) == {"logged": 0, "failed": 0, "skipped": 1}
    assert sum(p == "runs/create" for _, p, _ in up.calls) == 1


def test_track_without_logger_only_writes_ledger():
    ledger.track(ledger.entry("probe", "p1", ledger.paths.rsi_home()), None)
    assert ledger.latest()["p1"]["mlflow"] == "pending"


def test_torn_last_line_is_ignored():
    ledger.append({"run_id": "a", "kind": "eval"})
    with ledger.ledger_path().open("a") as f:
        f.write('{"run_id": "b", "ki')
    assert list(ledger.latest()) == ["a"]


def test_backfill_adds_unknown_records_only():
    home = ledger.paths.rsi_home()
    for rid in ("old1", "old2"):
        (home / "runs" / rid).mkdir(parents=True)
        (home / "runs" / rid / "record.json").write_text(json.dumps(_record(rid)))
    ledger.append(ledger.record_entry(_record("old1"), home / "runs" / "old1"))
    assert ledger.backfill() == 1
    assert set(ledger.latest()) == {"old1", "old2"}
    assert ledger.backfill() == 0


def test_export_csv_has_one_row_per_run(tmp_path):
    ledger.append(ledger.record_entry(_record("r1"), tmp_path))
    ledger.append(ledger.entry("gepa", "g1", tmp_path, metrics={"best_score": 0.7}))
    ledger.append({"run_id": "r1", "mlflow": "logged", "mlflow_run_id": "m1"})
    path = ledger.export_csv(tmp_path / "out")
    rows = list(csv.DictReader(path.open()))
    assert [r["run_id"] for r in rows] == ["r1", "g1"]
    assert rows[0]["mlflow"] == "logged"
    assert rows[1]["metric.best_score"] == "0.7"
    assert (tmp_path / "out" / "runs.jsonl").is_file()


def test_backup_copies_sqlite_ledger_and_runs(tmp_path):
    home = ledger.paths.rsi_home()
    db = home / "mlflow" / "mlflow.db"
    db.parent.mkdir(parents=True)
    con = sqlite3.connect(db)
    con.execute("create table runs (id text)")
    con.execute("insert into runs values ('x')")
    con.commit()
    con.close()
    (home / "runs" / "r1").mkdir(parents=True)
    (home / "runs" / "r1" / "record.json").write_text("{}")
    ledger.append({"run_id": "r1"})
    done = ledger.backup(tmp_path / "bk")
    copy = sqlite3.connect(done["mlflow_db"])
    assert copy.execute("select id from runs").fetchall() == [("x",)]
    assert (tmp_path / "bk" / "runs" / "r1" / "record.json").is_file()
    assert (tmp_path / "bk" / "runs.jsonl").is_file()


def test_flat_metrics_keeps_numbers_only():
    got = ledger.flat_metrics({"a": {"b": 1, "c": "x", "d": True}, "e": 0.5})
    assert got == {"a.b": 1.0, "e": 0.5}


def test_cli_export_and_sync_without_url(tmp_path, capsys):
    from rsi.cli import main

    ledger.append(ledger.record_entry(_record("r1"), tmp_path))
    assert main(["export", "--out", str(tmp_path / "x")]) == 0
    assert (tmp_path / "x" / "runs.csv").is_file()
    assert main(["mlflow", "sync"]) == 2
    assert main(["mlflow", "sync", "--mlflow-url", "https://mlflow.example.com"]) == 2


def test_cli_sync_backfills_and_logs(monkeypatch, capsys):
    from rsi import cli

    home = ledger.paths.rsi_home()
    (home / "runs" / "m4").mkdir(parents=True)
    (home / "runs" / "m4" / "record.json").write_text(json.dumps(_record("m4")))
    fake = FakeMlflow()
    monkeypatch.setattr(
        cli.mlflow, "entry_logger", lambda url: entry_logger(url, post=fake.post, get=fake.get)
    )
    assert cli.main(["mlflow", "sync", "--backfill", "--mlflow-url", URL]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"backfilled": 1, "logged": 1, "failed": 0, "skipped": 0}
