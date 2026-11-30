"""`rsi judge-serve` with a fake `claude` runner. Never calls Claude Code or the network beyond
a loopback socket in this process."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from rsi import cli
from rsi.judge_serve import (
    JUDGE_MODEL,
    Judge,
    JudgeError,
    RateLimited,
    WrongModel,
    claude_command,
    make_server,
)

REQUEST = {
    "model": JUDGE_MODEL,
    "messages": [{"role": "user", "content": "Is the answer right? Reply RIGHT or WRONG."}],
    "temperature": 0.0,
}


def ok(text="RIGHT", model=JUDGE_MODEL, **helpers):
    usage = {model: {"outputTokens": 40}, **{m: {"outputTokens": t} for m, t in helpers.items()}}
    return {"type": "result", "is_error": False, "result": text, "modelUsage": usage}


class FakeRunner:
    def __init__(self, *results):
        self.results = list(results)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def judge(tmp_path, runner, **kw):
    return Judge(runner=runner, card_hash="card1", cache_dir=tmp_path / "cache", **kw)


def test_completion_shape_and_cache(tmp_path):
    runner = FakeRunner(ok("RIGHT"))
    j = judge(tmp_path, runner)
    first = j.complete(REQUEST)
    assert first["choices"][0]["message"]["content"] == "RIGHT"
    assert first["object"] == "chat.completion" and first["model"] == JUDGE_MODEL
    assert first["rsi"]["cached"] is False
    second = j.complete(REQUEST)
    assert second["rsi"]["cached"] is True
    assert second["choices"] == first["choices"]
    assert runner.prompts == [REQUEST["messages"][0]["content"]]
    assert list((tmp_path / "cache" / "card1").glob("*.json"))
    # Another judge card is another cache namespace.
    other = Judge(runner=FakeRunner(ok("WRONG")), card_hash="card2", cache_dir=tmp_path / "cache")
    assert other.complete(REQUEST)["choices"][0]["message"]["content"] == "WRONG"


def test_other_model_requested_is_refused(tmp_path):
    runner = FakeRunner()
    with pytest.raises(WrongModel):
        judge(tmp_path, runner).complete({**REQUEST, "model": "qwen3:30b-a3b"})
    assert runner.prompts == []


def test_other_served_model_is_refused_and_not_cached(tmp_path):
    runner = FakeRunner(ok(model="claude-sonnet-5-5"), ok())
    j = judge(tmp_path, runner)
    with pytest.raises(JudgeError, match="Claude Code reports"):
        j.complete(REQUEST)
    assert j.complete(REQUEST)["rsi"]["cached"] is False


def test_small_helper_calls_are_recorded_not_refused(tmp_path):
    j = judge(tmp_path, FakeRunner(ok(**{"claude-haiku-5-5": 5})))
    assert j.complete(REQUEST)["rsi"]["served_models"] == ["claude-haiku-5-5", JUDGE_MODEL]
    j = judge(tmp_path / "b", FakeRunner(ok(**{"claude-sonnet-5-5": 400})))
    with pytest.raises(JudgeError):
        j.complete(REQUEST)


def test_long_context_suffix_counts_as_the_judge_model(tmp_path):
    j = judge(tmp_path, FakeRunner(ok(model=f"{JUDGE_MODEL}[1m]")))
    assert j.complete(REQUEST)["rsi"]["served_models"] == [JUDGE_MODEL]


def test_claude_error_is_not_a_verdict(tmp_path):
    j = judge(tmp_path, FakeRunner({"is_error": True, "result": "boom", "modelUsage": {}}))
    with pytest.raises(JudgeError, match="boom"):
        j.complete(REQUEST)


def test_rate_limits_are_retried_with_backoff_up_to_a_cap(tmp_path):
    sleeps = []
    limited = {"is_error": True, "result": "API Error: 429 rate_limit_error", "modelUsage": {}}
    runner = FakeRunner(RateLimited("429"), limited, ok())
    j = judge(tmp_path, runner, sleep=sleeps.append, backoff_s=1, max_backoff_s=1.5)
    assert j.complete(REQUEST)["choices"][0]["message"]["content"] == "RIGHT"
    assert sleeps == [1, 1.5]
    runner = FakeRunner(*[RateLimited("429")] * 3)
    j = judge(tmp_path, runner, sleep=sleeps.append, max_retries=2)
    with pytest.raises(RateLimited):
        j.complete({**REQUEST, "messages": [{"role": "user", "content": "other"}]})
    assert len(runner.prompts) == 3


def test_non_loopback_bind_is_refused(tmp_path):
    with pytest.raises(ValueError, match="loopback"):
        make_server(judge(tmp_path, FakeRunner()), host="0.0.0.0", port=0)
    assert cli.main(["judge-serve", "--host", "192.168.1.5", "--card-hash", "x"]) == 2


def test_http_round_trip(tmp_path):
    server = make_server(judge(tmp_path, FakeRunner(ok("WRONG"))), port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}/v1"
    try:

        def post(body):
            req = urllib.request.Request(
                base + "/chat/completions",
                json.dumps(body).encode(),
                {"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                return json.loads(resp.read())

        assert post(REQUEST)["choices"][0]["message"]["content"] == "WRONG"
        with pytest.raises(urllib.error.HTTPError) as err:
            post({**REQUEST, "model": "other"})
        assert err.value.code == 400
        with urllib.request.urlopen(base + "/models", timeout=5) as resp:
            assert json.loads(resp.read())["data"][0]["id"] == JUDGE_MODEL
    finally:
        server.shutdown()
        server.server_close()


def test_claude_command_pins_the_model_and_turns_tools_off():
    cmd = claude_command()
    assert cmd[:2] == ["claude", "-p"]
    assert cmd[cmd.index("--model") + 1] == "claude-opus-5-5"
    assert cmd[cmd.index("--tools") + 1] == ""
    assert cmd[cmd.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in cmd and cmd[cmd.index("--output-format") + 1] == "json"


def test_nocache_route_neither_reads_nor_writes_the_cache(tmp_path):
    runner = FakeRunner(ok("RIGHT"), ok("WRONG"), ok("RIGHT"))
    j = judge(tmp_path, runner)
    assert j.complete(REQUEST)["rsi"]["cached"] is False
    fresh = j.complete(REQUEST, use_cache=False)
    assert fresh["choices"][0]["message"]["content"] == "WRONG"
    assert j.complete(REQUEST)["choices"][0]["message"]["content"] == "RIGHT"  # cache kept
    server = make_server(judge(tmp_path / "s", FakeRunner(ok(), ok())), port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for path in ("/nocache/v1/chat/completions", "/nocache/v1/chat/completions"):
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}{path}",
                json.dumps(REQUEST).encode(),
                {"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                assert json.loads(resp.read())["rsi"]["cached"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_card_settings_reach_the_command():
    cmd = claude_command(effort="low", thinking=False)
    assert cmd[cmd.index("--effort") + 1] == "low"
    settings = json.loads(cmd[cmd.index("--settings") + 1])
    assert settings == {"disableAllHooks": True, "alwaysThinkingEnabled": False}
    assert "--effort" not in claude_command()
