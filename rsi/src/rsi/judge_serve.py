"""`rsi judge-serve`: the frozen Opus 5.5 judge as a loopback OpenAI-compatible endpoint.

convomem-arena's judges call `POST <base_url>/chat/completions`. Claude runs only through Claude
Code on the maintainer's subscription (no paid API), so this server answers each request with one
`claude -p` call (`claude_command`), tools, MCP servers and slash commands off, and returns the text
in OpenAI's response shape. Point the judge at `http://127.0.0.1:<port>/v1`.

- Only `claude-opus-5-5` is served: a request naming another model is refused, and so is a reply
  whose Claude Code JSON output (`modelUsage`) lacks it or shows another model writing more
  output (small helper calls may be listed too).
- `claude` runs with no settings sources, hooks, MCP servers, tools, slash commands, auto-memory
  or CLAUDE.md files, in an empty directory, so the user's own setup never reaches the judge.
- Verdicts are cached on disk by (judge card hash, request hash) under
  `~/.vellum-rsi/judge/cache/`, so the same request is never sent twice. Errors are never cached.
- `POST /nocache/v1/chat/completions` neither reads nor writes the cache: the calibration check
  (`rsi judge check`) uses it, so it measures the judge as it is now.
- Effort and thinking come from the judge card (`rsi/eval/judge-card.toml`), and a card that
  pins `claude_code_version` refuses to serve on another Claude Code version.
- At most `concurrency` (default 2) `claude` calls run at once; rate-limit replies are retried
  with exponential back-off up to `max_retries`.
- The server binds loopback addresses only.

Claude Code has no temperature flag; the cache is what makes a re-grade repeat its verdicts.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rsi import paths
from rsi.spec import card_hash, load_card

JUDGE_MODEL = "claude-opus-5-5"
SYSTEM_PROMPT = "You are a grader. Follow the grading instructions in the user's message exactly."
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
RATE_LIMIT = re.compile(r"rate.?limit|\b429\b|overloaded|too many requests", re.IGNORECASE)

# A runner takes the prompt and returns Claude Code's parsed `--output-format json` result.
Runner = Callable[[str], dict]


class JudgeError(Exception):
    status = 502


class WrongModel(JudgeError):
    status = 400


class RateLimited(JudgeError):
    status = 503


def claude_command(
    claude: str = "claude", effort: str | None = None, thinking: bool = True
) -> list[str]:
    """The exact `claude` call for one judge request (the prompt goes on stdin)."""
    settings = {"disableAllHooks": True}
    if not thinking:
        settings["alwaysThinkingEnabled"] = False
    return [
        claude,
        "-p",
        "--model",
        JUDGE_MODEL,
        "--output-format",
        "json",
        "--tools",
        "",
        "--setting-sources",
        "",
        "--settings",
        json.dumps(settings),
        *(["--effort", effort] if effort else []),
        "--strict-mcp-config",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--system-prompt",
        SYSTEM_PROMPT,
    ]


# Auto-memory and CLAUDE.md files (the user's too) stay out of the judge's context.
CLAUDE_ENV = {"CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1", "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1"}
NO_THINKING_ENV = {"MAX_THINKING_TOKENS": "0"}


def claude_version(claude: str = "claude") -> str:
    """`claude --version`'s version number, e.g. `2.1.332`."""
    out = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=60)
    return out.stdout.strip().split()[0] if out.stdout.strip() else ""


def claude_runner(
    claude: str = "claude", timeout: float = 240, effort: str | None = None, thinking: bool = True
) -> Runner:
    """Run `claude -p` in an empty directory with no settings sources, hooks, auto-memory or
    CLAUDE.md, so the judge sees only the grading prompt."""

    def run(prompt: str) -> dict:
        with tempfile.TemporaryDirectory(prefix="rsi-judge-") as cwd:
            proc = subprocess.run(
                claude_command(claude, effort, thinking),
                input=prompt,
                capture_output=True,
                text=True,
                timeout=timeout,
                cwd=cwd,
                env={**os.environ, **CLAUDE_ENV, **({} if thinking else NO_THINKING_ENV)},
            )
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError:
            detail = (proc.stderr or proc.stdout).strip()[-300:]
            if RATE_LIMIT.search(detail):
                raise RateLimited(detail) from None
            raise JudgeError(f"claude exited {proc.returncode}: {detail}") from None

    return run


def _base_model(name: str) -> str:
    """`claude-opus-5-5[1m]` -> `claude-opus-5-5`."""
    return name.split("[", 1)[0]


def served_models(result: dict) -> list[str]:
    return sorted({_base_model(m) for m in (result.get("modelUsage") or {})})


def answered_by_judge(result: dict) -> bool:
    """The judge model is in `modelUsage` and wrote at least as many output tokens as any other
    model (Claude Code can list small helper calls there too)."""
    out: dict[str, int] = {}
    for name, usage in (result.get("modelUsage") or {}).items():
        tokens = (usage or {}).get("outputTokens", 0) if isinstance(usage, dict) else 0
        out[_base_model(name)] = out.get(_base_model(name), 0) + int(tokens or 0)
    if JUDGE_MODEL not in out:
        return False
    return all(t <= out[JUDGE_MODEL] for m, t in out.items() if m != JUDGE_MODEL)


def prompt_of(messages: list[dict]) -> str:
    """One user message is sent as is; a conversation is flattened as `role: content` blocks."""
    if len(messages) == 1 and messages[0].get("role") == "user":
        return str(messages[0].get("content") or "")
    return "\n\n".join(f"{m.get('role', 'user')}: {m.get('content') or ''}" for m in messages)


def request_hash(messages: list[dict]) -> str:
    body = {"model": JUDGE_MODEL, "system": SYSTEM_PROMPT, "messages": messages}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


@dataclass
class Judge:
    runner: Runner
    card_hash: str = "none"
    cache_dir: Path | None = None
    concurrency: int = 2
    max_retries: int = 5
    backoff_s: float = 5.0
    max_backoff_s: float = 120.0
    sleep: Callable[[float], None] = time.sleep
    calls: int = field(default=0, init=False)
    _slots: threading.Semaphore = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self._slots = threading.Semaphore(self.concurrency)
        if self.cache_dir is None:
            self.cache_dir = paths.rsi_home() / "judge" / "cache"

    def _cache_file(self, req: str) -> Path:
        return self.cache_dir / self.card_hash / f"{req}.json"

    def _call(self, prompt: str) -> dict:
        delay = self.backoff_s
        for attempt in range(self.max_retries + 1):
            try:
                with self._slots:
                    self.calls += 1
                    result = self.runner(prompt)
                if result.get("is_error") and RATE_LIMIT.search(str(result.get("result", ""))):
                    raise RateLimited(str(result.get("result"))[:300])
                return result
            except RateLimited:
                if attempt == self.max_retries:
                    raise
                self.sleep(delay)
                delay = min(delay * 2, self.max_backoff_s)
        raise AssertionError("unreachable")

    def complete(self, body: dict, use_cache: bool = True) -> dict:
        """An OpenAI chat completion for `body`, from the cache or one `claude` call.

        With `use_cache` False (the calibration check) the cache is neither read nor written."""
        model = body.get("model")
        if model != JUDGE_MODEL:
            raise WrongModel(f"this judge serves only {JUDGE_MODEL}, not {model!r}")
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            raise WrongModel("messages must be a non-empty list")
        req = request_hash(messages)
        path = self._cache_file(req)
        cached = use_cache and path.is_file()
        if cached:
            entry = json.loads(path.read_text())
        else:
            result = self._call(prompt_of(messages))
            if result.get("is_error"):
                raise JudgeError(f"claude reported an error: {str(result.get('result'))[:300]}")
            served = served_models(result)
            if not answered_by_judge(result):
                raise JudgeError(f"expected {JUDGE_MODEL} to answer, Claude Code reports {served}")
            entry = {
                "text": str(result.get("result") or ""),
                "served_models": served,
                "card_hash": self.card_hash,
                "created": int(time.time()),
            }
            if use_cache:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(entry, sort_keys=True))
                tmp.replace(path)
        return {
            "id": f"rsi-judge-{req[:16]}",
            "object": "chat.completion",
            "created": entry["created"],
            "model": JUDGE_MODEL,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": entry["text"]},
                    "finish_reason": "stop",
                }
            ],
            "rsi": {
                "cached": cached,
                "served_models": entry["served_models"],
                "card_hash": entry["card_hash"],
            },
        }


def make_handler(judge: Judge) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 - http.server API
            if self.path.rstrip("/") in ("/v1/models", "/models"):
                self._send(200, {"object": "list", "data": [{"id": JUDGE_MODEL}]})
            else:
                self._send(404, {"error": {"message": "not found"}})

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            route = self.path.rstrip("/")
            use_cache = not route.startswith("/nocache/")
            if route.removeprefix("/nocache") not in ("/v1/chat/completions", "/chat/completions"):
                self._send(404, {"error": {"message": "not found"}})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                self._send(200, judge.complete(body, use_cache=use_cache))
            except json.JSONDecodeError:
                self._send(400, {"error": {"message": "body is not JSON"}})
            except JudgeError as err:
                self._send(err.status, {"error": {"message": str(err), "type": type(err).__name__}})
            except Exception as err:  # noqa: BLE001 - one bad request must not stop the server
                self._send(500, {"error": {"message": f"{type(err).__name__}: {err}"}})

        def log_message(self, format: str, *args) -> None:  # noqa: A002 - http.server API
            return  # request lines hold no text, but stay quiet like the rest of rsi

    return Handler


def make_server(judge: Judge, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    if host not in LOOPBACK:
        raise ValueError(f"judge-serve binds loopback only, got {host}")
    server_class = ThreadingHTTPServer
    if ":" in host:

        class V6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6

        server_class = V6Server
    return server_class((host, port), make_handler(judge))


def default_card() -> tuple[dict, str]:
    """The committed judge card (`rsi/eval/judge-card.toml`) and its hash, or ({}, "none")."""
    path = paths.repo_root() / "rsi" / "eval" / "judge-card.toml"
    if not path.is_file():
        return {}, "none"
    card = load_card(path)
    return card, card_hash(card)
