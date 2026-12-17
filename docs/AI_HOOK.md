# AI hook (shadow mode)

What runs: telemetry samples are buffered (5 Hz) into a 10 s window. Once per
second a worker thread computes `ml/features.py` features and asks the active
detector for a score. The result is the `ai` block in `/ws/telemetry`,
`GET /api/ai/status`, the dashboard panel, and a row in `ai_predictions`
every 5 s per open flight.

## Guardrails (all covered by tests/test_ai_hook.py)
* Shadow mode: the AI never creates, changes or suppresses a rule alert, the
  health score or the recommendations.
* Input stale (> 3 s), window still filling, detector error or timeout (> 1 s):
  the block says so (`status`, `fallback_to_rules: true`) and the rules carry on.
* Inference never runs inside the 50 Hz polling loop.
* A model whose metadata does not match the code is refused; the baseline runs.

## Current detector
`RobustZDetector`: a per-flight statistical baseline (median/MAD of the first
30 windows). It is not a trained model. A fault present from take-off becomes
the baseline. It exists so the contract, UI and logging are in place; the
Isolation Forest v2 replaces it (docs/ML_TASKS.md).

## Configuration
| Env var | Default | Meaning |
|---|---|---|
| `AI_MODE` | `shadow` | `shadow` or `off` |
| `AI_MODEL_DIR` | unset | folder with `model_meta.json` (+ model) |
| `BATTERY_CELLS` | `3` | pack cell count, shared with the rule engine |

## `ai` block
`status` (`ok`, `warming_up`, `stale`, `no_data`, `error`, `disabled`),
`score` 0..1, `level` (`normal` < 0.4 <= `watch` < 0.7 <= `anomaly`),
`top_features` (feature, value, baseline, z), `model` (name, kind, version,
trained_on, limits), `fallback_to_rules`, `warmup_progress`, `note`, `error`.

## Not done yet
Trained-model loader, SHAP explanations, operator feedback buttons, replay
overlay, drift monitoring.
