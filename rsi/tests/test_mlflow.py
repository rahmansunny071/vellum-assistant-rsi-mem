from rsi.mlflow import is_loopback, log_record


def test_loopback_only():
    assert is_loopback("http://127.0.0.1:5055")
    assert is_loopback("http://localhost:5055")
    assert not is_loopback("https://mlflow.example.com")


def test_logs_metrics_with_fake_post():
    calls = []

    def post(url, body):
        calls.append((url.rsplit("/mlflow/", 1)[1], body))
        if url.endswith("experiments/create"):
            return {"experiment_id": "1"}
        if url.endswith("runs/create"):
            return {"run": {"info": {"run_id": "abc"}}}
        return {}

    record = {
        "run_id": "r",
        "candidate": "baseline",
        "spec_hash": "h",
        "split": "dev",
        "git_sha": "s",
        "overall": {"accuracy": 0.5},
        "categories": {"abstention": {"accuracy": 0.25}, "preferences": {"accuracy": None}},
    }
    assert log_record(record, "http://127.0.0.1:5055", post=post) == "abc"
    batch = dict(calls)["runs/log-batch"]
    keys = {m["key"] for m in batch["metrics"]}
    assert keys == {"overall_accuracy", "abstention_accuracy"}


def test_failure_is_best_effort():
    def post(url, body):
        raise OSError("down")

    rec = {"run_id": "r", "candidate": "c", "spec_hash": "h", "split": "dev", "git_sha": "s"}
    assert log_record(rec, "http://127.0.0.1:1", post=post) is None
