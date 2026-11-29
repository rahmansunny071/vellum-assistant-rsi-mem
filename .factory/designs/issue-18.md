# Issue #18: DPO from judged answer pairs

## Decisions
- Sampling and judging go through convomem-arena's `score_export --samples N --temperature T`
  (convomem-arena#53). That way the labels come from the same official judges as the eval, and
  rsi never re-implements a judge. The base model is served by `mlx_lm.server` without an adapter
  and named `default_model`.
- One pair per row: the first judged-right and the first judged-wrong reply, by sample index.
  Replies without a verdict are dropped, and rows without both kinds of reply are skipped. A run
  with no pairs fails before training.
- Any category is allowed, since the judges cover all six (GRPO's exact_match covers facts only).
- Base `mlx-community/Qwen3-1.7B-4bit`, the same as GRPO, so #17 and #18 compare on one model.
  The DPO settings are beta 0.1, sigmoid loss and learning rate 5e-6. The reference model is the
  base (mlx-lm-lora's default when `reference_model_path` is unset).
- Test personas are refused before sampling (dev only). Pairs are split into train and valid by
  persona through the shared `prepare_data`.
- Shared helpers: `read_config` (one TOML loader for SFT, GRPO and DPO), `run_score_export` (score
  and sample), and `mlx_lm_lora_command`. The flags for keys a `-c` config can't set include
  `dpo_cpo_loss_type`.

## Open
- The first real run on the Mac and the DPO vs GRPO table (judged, test personas) in the plan.
