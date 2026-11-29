"""GRPO reward for mlx-lm-lora: convomem-arena's exact_match on ConvoMem fact categories.

Loaded by `mlx_lm_lora.train --reward-functions-file` inside the training process, so that Python
needs both mlx-lm-lora and convomem-arena (see rsi/README.md). Each row's `type` field carries the
item's category, question and evidence as JSON; `answer` is the gold answer. A `<think>` block is
dropped before scoring, so the policy is rewarded for its answer only.
"""

import json
import re

from convomem_arena.exact_match import exact_match
from mlx_lm_lora.trainer.grpo_reward_functions import register_reward_function

THINK_RE = re.compile(r"<think>.*?(</think>|$)", re.DOTALL)


def score(completion: str, answer: str, meta: str | None) -> float:
    info = json.loads(meta) if meta else {}
    reply = THINK_RE.sub("", completion).strip()
    if not reply:
        return 0.0
    return float(
        exact_match(
            reply,
            answer,
            info.get("question", ""),
            info.get("category", "user_facts"),
            info.get("evidence_messages", []),
        )
    )


@register_reward_function("convomem_exact")
def convomem_exact(prompts, completions, answer, types=None):
    types = types or [None] * len(completions)
    return [score(c, a, t) for c, a, t in zip(completions, answer, types, strict=True)]
