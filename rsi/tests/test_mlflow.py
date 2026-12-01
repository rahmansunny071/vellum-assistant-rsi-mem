from rsi.mlflow import entry_logger, is_loopback, log_run


class FakeMlflow:
    """Records REST calls; `get-by-name` is a GET, as in MLflow 3 (POST to it is the 405 in #42)."""

    def __init__(self, experiments=None, existing_runs=None, down=False, params=None):
        self.experiments = dict(experiments or {})
        self.params = dict(params or {})  # mlflow run id -> logged params
        self.runs = dict(existing_runs or {})  # rsi run id -> mlflow run id
        self.down = down
        self.calls: list[tuple[str, str, dict]] = []

    def get(self, url, query):
        self._check()
        path = url.rsplit("/mlflow/", 1)[1]
        self.calls.append(("GET", path, query))
        assert path == "experiments/get-by-name"
        name = query["experiment_name"]
        if name not in self.experiments:
            raise OSError("404 RESOURCE_DOES_NOT_EXIST")
        return {"experiment": {"experiment_id": self.experiments[name]}}

    def post(self, url, body):
        self._check()
        path = url.rsplit("/mlflow/", 1)[1]
        self.calls.append(("POST", path, body))
        assert path != "experiments/get-by-name", "get-by-name must be a GET"
        if path == "experiments/create":
            self.experiments[body["name"]] = str(len(self.experiments) + 1)
            return {"experiment_id": self.experiments[body["name"]]}
        if path == "runs/search":
            rsi_id = body["filter"].split("'")[1]
            hit = self.runs.get(rsi_id)
            if not hit:
                return {}
            logged = [{"key": k, "value": v} for k, v in self.params.get(hit, {}).items()]
            return {"runs": [{"info": {"run_id": hit}, "data": {"params": logged}}]}
        if path == "runs/create":
            rsi_id = next(t["value"] for t in body["tags"] if t["key"] == "rsi.run_id")
            self.runs[rsi_id] = f"m-{rsi_id}"
            return {"run": {"info": {"run_id": self.runs[rsi_id]}}}
        return {}

    def _check(self):
        if self.down:
            raise OSError("connection refused")


def test_loopback_only():
    assert is_loopback("http://127.0.0.1:5055")
    assert is_loopback("http://localhost:5055")
    assert not is_loopback("https://mlflow.example.com")


def test_existing_experiment_is_read_with_get():
    fake = FakeMlflow(experiments={"vellum-rsi-eval": "7"})
    run_id = log_run(
        "http://127.0.0.1:5055",
        "vellum-rsi-eval",
        "r1",
        {"candidate": "baseline"},
        {"overall_accuracy": 0.5, "missing": None, "flag": True},
        post=fake.post,
        get=fake.get,
    )
    assert run_id == "m-r1"
    assert ("GET", "experiments/get-by-name", {"experiment_name": "vellum-rsi-eval"}) in fake.calls
    assert not any(p == "experiments/create" for _, p, _ in fake.calls)
    batch = next(b for m, p, b in fake.calls if p == "runs/log-batch")
    assert {m["key"] for m in batch["metrics"]} == {"overall_accuracy"}
    create = next(b for m, p, b in fake.calls if p == "runs/create")
    assert create["experiment_id"] == "7"


def test_missing_experiment_is_created():
    fake = FakeMlflow()
    assert log_run("http://127.0.0.1:1", "e", "r", {}, {}, post=fake.post, get=fake.get) == "m-r"
    assert fake.experiments == {"e": "1"}


def test_same_rsi_run_is_not_created_twice():
    fake = FakeMlflow(experiments={"e": "1"}, existing_runs={"r": "m-old"})
    assert log_run("http://127.0.0.1:1", "e", "r", {}, {}, post=fake.post, get=fake.get) == "m-old"
    assert not any(p == "runs/create" for _, p, _ in fake.calls)
    assert any(p == "runs/log-batch" for _, p, _ in fake.calls)


def test_failure_is_best_effort():
    fake = FakeMlflow(down=True)
    assert log_run("http://127.0.0.1:1", "e", "r", {}, {}, post=fake.post, get=fake.get) is None


def test_entry_logger_routes_by_kind_and_tags_run_dir():
    fake = FakeMlflow()
    log = entry_logger("http://127.0.0.1:1", post=fake.post, get=fake.get)
    log({"run_id": "g1", "kind": "gepa", "run_dir": "/x/g1", "params": {}, "metrics": {}})
    assert "vellum-rsi-gepa" in fake.experiments
    create = next(b for m, p, b in fake.calls if p == "runs/create")
    assert {"key": "rsi.run_dir", "value": "/x/g1"} in create["tags"]


def test_half_logged_run_is_completed_on_retry():
    fake = FakeMlflow(experiments={"e": "1"})
    real_post = fake.post
    failed = []

    def flaky(url, body):
        if url.endswith("runs/log-batch") and not failed:
            failed.append(1)
            raise OSError("server restarted")
        return real_post(url, body)

    args = ("http://127.0.0.1:1", "e", "r", {"a": 1}, {"m": 0.5})
    assert log_run(*args, post=flaky, get=fake.get) is None
    assert log_run(*args, post=flaky, get=fake.get) == "m-r"
    assert sum(p == "runs/create" for _, p, _ in fake.calls) == 1
    assert sum(p == "runs/log-batch" for _, p, _ in fake.calls) == 1
    assert any(p == "runs/update" for _, p, _ in fake.calls)


def test_a_changed_param_on_a_logged_run_goes_to_a_tag():
    fake = FakeMlflow(
        experiments={"e": "1"},
        existing_runs={"r": "m-old"},
        params={"m-old": {"git_sha": "aaa", "split": "dev"}},
    )
    params = {"git_sha": "bbb", "split": "dev", "seeds": "[0, 1]"}
    assert log_run("http://127.0.0.1:1", "e", "r", params, {"x": 1.0}, post=fake.post, get=fake.get)
    batch = next(b for m, p, b in fake.calls if p == "runs/log-batch")
    assert {p["key"] for p in batch["params"]} == {"split", "seeds"}
    assert batch["tags"] == [{"key": "rsi.param.git_sha", "value": "bbb"}]
    assert [m["key"] for m in batch["metrics"]] == ["x"]
