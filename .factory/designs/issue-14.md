# Issue #14: QLoRA adapters per memory type

## Decisions
- Dependency: `mlx-lm==0.32.2` (MIT, 2026-10-16) in the `train` extra, with an Apple Silicon marker
  so the lock resolves everywhere and nothing installs on Linux. Never imported by `rsi`: training
  and serving are subprocesses (`python -m mlx_lm lora | server`), so tests mock them.
- Config committed as TOML (`rsi/train/sft.toml`), rendered to mlx-lm's YAML by a tiny emitter (no
  PyYAML in `rsi`). Base `mlx-community/Qwen3-4B-Instruct-2507-4bit` (4-bit weights, so LoRA is
  QLoRA), rank 8, 600 iterations, batch 1 x 4 accumulation, max length 12288, prompt masked.
- Data guard: `persona_split` repeated from convomem-arena (rsi can't import the frozen evaluator)
  and pinned to its test names; a test persona in training data is refused, and dev personas in
  scoring rows are refused.
- Scoring through convomem-arena#51 `score_export` (context-mode prompt, official judges) against a
  loopback `mlx_lm.server`; `RSI_ARENA_PYTHON` names a Python with convomem-arena.
- `rsi eval-model` instead of the issue's `--split test` flag: the split is fixed by the rows it is
  given (a `--split test --allow-test` export), and checked.

## Open
- The first real run (three adapters, test scores) on the Mac; results table into the plan.

Scoring requests name the model `default_model`: `mlx_lm.server` attaches `--adapter-path` only to
that name, and a request naming the base repo id reloads the base without the adapter.
