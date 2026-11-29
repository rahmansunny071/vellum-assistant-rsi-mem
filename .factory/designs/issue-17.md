# Issue #17: GRPO on a small local model

## Decisions
- Dependency: `mlx-lm-lora==5.10.2` (Apache-2.0) in the `train` extra with the Apple Silicon
  marker; it resolves `mlx-lm` to the 0.32.2 pin. Run as a subprocess
  (`python -m mlx_lm_lora.train -c <yaml>`), never imported by `rsi`, so tests mock it.
- Config committed as TOML (`rsi/train/grpo.toml`), rendered with the same YAML emitter as SFT.
  Every key written is one mlx-lm-lora reads (a test pins the set). Base
  `mlx-community/Qwen3-1.7B-4bit`, group size 4, completions up to 256 tokens, beta 0.04,
  300 iterations, learning rate 1e-5.
- Reward: `rsi/train/grpo_rewards.py`, loaded by mlx-lm-lora's `reward_functions_file` inside the
  training process. It registers `convomem_exact`, which calls convomem-arena's `exact_match`
  (the frozen evaluator's scorer, imported rather than copied). `<think>` blocks are dropped first;
  an empty answer scores 0.
- The row's `type` field (passed to reward functions as `types`) carries category, question and
  evidence messages as JSON, because exact_match needs them and GRPODataset passes nothing else.
- Fact categories only. The optional `abstention` judge reward is left out: it needs a judge call
  per completion (group size times rows), too slow for a first run.
- mlx-lm-lora 5.10.2 copies a `-c` YAML key only onto arguments whose parser default is None.
  `group_size`, `max_completion_length` and `temperature` (and a few others listed in
  `MLX_LM_LORA_FLAGS`) have other defaults, so they also go on the command line, where they win.
- `fuse: false`: mlx-lm-lora otherwise saves a merged, de-quantized model next to the adapter.
- A run that exits 0 without `adapters.safetensors` (for example, the reward file failed to import
  inside the trainer) is reported as a failure.
- Shared data prep: `prepare_data` (persona split, test-persona refusal) now serves SFT and GRPO.

## Open
- The first real run on the Mac, then the result table (judged, test personas) in the plan.
- `mlx_lm.server` loading the saved adapter was checked against the 0.32.2 source only
  (`adapter_config.json` has `lora_parameters` and `num_layers`); confirm on the first run.
