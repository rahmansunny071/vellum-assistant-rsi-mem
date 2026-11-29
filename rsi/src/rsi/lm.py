"""A local chat model for optimizers (reflection, proposals): OpenAI-compatible, loopback only.

The default is Ollama on this machine (`qwen3:30b-a3b`). Raw eval transcripts go into reflection
prompts, so CLAUDE.md allows only local models here: a non-loopback URL is refused. Tests inject a
fake callable instead.
"""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from rsi.mlflow import is_loopback

ChatFn = Callable[[str | list[dict]], str]

THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)


@dataclass
class LocalLM:
    model: str = "qwen3:30b-a3b"
    base_url: str = "http://127.0.0.1:11434/v1"
    timeout: float = 900
    temperature: float = 0.7

    def __post_init__(self) -> None:
        if not is_loopback(self.base_url):
            raise ValueError(
                f"optimizer models must run locally (loopback URL), got {self.base_url}"
            )

    def __call__(self, prompt: str | list[dict]) -> str:
        messages = [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
        body = {"model": self.model, "messages": messages, "temperature": self.temperature}
        req = urllib.request.Request(
            self.base_url.rstrip("/") + "/chat/completions",
            json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            data = json.loads(resp.read())
        text = data["choices"][0]["message"]["content"] or ""
        return THINK_RE.sub("", text).strip()
