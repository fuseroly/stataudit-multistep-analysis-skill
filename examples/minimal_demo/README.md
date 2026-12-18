# Synthetic minimal example — illustrative only

> **EXAMPLE ONLY.** Every observation below was constructed for interface demonstration. This is not an official Playground case, not a real experiment and not a precomputed benchmark answer. Do not copy its numbers into any task response.

## Input

`input/example_study.csv` contains 18 synthetic rows: nine `control` and nine `intervention` observations with outcome `response_time_ms` and a continuous `baseline_score`.

`input/case.json` is a synthetic manifest with `case_id` and an illustrative output contract requiring:

- `primary_p_value` — two-sided p for the primary independent-groups comparison;
- `hedges_g` — bias-corrected standardized mean difference, oriented as first listed group minus second (here `control` minus `intervention`; numeric-aware lexical group order), so a positive value means the control mean is higher;
- `mean_difference_ci` — raw-unit 95% CI for the primary mean difference;
- `interpretation` — guarded result interpretation.

## Invocation

From the Skill directory (or set `SKILL_DIR` to its installed path):

```bash
python3 "$SKILL_DIR/scripts/statlab.py" analyze \
  --input examples/minimal_demo/input \
  --case examples/minimal_demo/input/case.json \
  --out examples/minimal_demo/expected_illustrative \
  --work /tmp/stataudit_demo_work --bootstrap 1500 --seed 20250308 --no-figures
```

Then in that synthetic run only, the Agent reads `result.json` and reviews the conservative automatic mappings for `primary_p_value`, `mean_difference_ci`, and `interpretation` (recorded in `contract_validation.auto_mapped_fields`). The task-specific `hedges_g` remains in `needs_agent_mapping`, so the Agent locates the named `g` entry in `primary.effect_sizes` and supplies it, together with the reviewed values, in `expected_illustrative/contract_values.json`. After `finalize` and `validate-output`, the four illustrative fields are at top level and validated. The bundled `expected_illustrative/result.json` shows that completed example state. This is a synthetic interface demonstration, not evidence that every arbitrary contract name can be auto-mapped.

## What the illustrative output shows

- `report.md`: audit, descriptives, assumption diagnostics, primary Student t result, sensitivity Welch/Mann–Whitney, multiplicity note for the exploratory screen, and guarded interpretation.
- `result.json`: the same computed evidence plus the four illustrative top-level contract fields and `contract_validation.valid=true`.
- `cleaned.csv`, row-quality CSV and raw snapshot: transparent analysis view and row provenance. These are text artifacts from the synthetic input.

The observed numeric values in `expected_illustrative/` were produced by running this repository's engine on this synthetic CSV; they are not hand-typed claims. Machine-specific paths in the illustrative log/JSON were sanitized to relative example paths. Authoritative general instructions live in `../../SKILL.md`; official fixed cases are supplied only by the evaluator.
