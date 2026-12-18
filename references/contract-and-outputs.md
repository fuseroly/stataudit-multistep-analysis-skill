# Output contract and evidence schema

## Runtime responsibility split

StatAudit computes and stores evidence. For common unambiguous contract keys it also performs a conservative first-pass mapping from the computed evidence; the invoking Agent reviews those meanings and maps task-specific names. This split speeds routine contract completion while preventing a generic statistics script from guessing what a benchmark or scientist means by fields such as `conclusion`, `cleaned_dataset` or `test_result`.

Automatic mappings are listed in `contract_validation.auto_mapped_fields` with their source alias in `contract_validation.auto_mapping_basis`. Unknown or ambiguous keys are never filled with a placeholder: they remain in `output_contract.needs_agent_mapping` (and `contract_validation.missing_fields` until finalized). A mapping such as `confidence_interval` refers to the first primary estimate's interval; if the task asks for a different contrast or effect, override it explicitly with `finalize --values`.

Final `/app/output/result.json` top-level must include:

- `case_id`: copied from actual `case.json`; `finalize` rejects mismatched overlay IDs.
- every required field of the input `output_contract`: original key spelling, non-null for a completed `ok` result; `null`/`[]` with explicit reason only for honest partial/insufficient/blocked outcomes.
- `status`: one of `ok`, `partial`, `insufficient_evidence`, `blocked`, `failed` (the engine emits the first three; a fatal CLI failure emits `failed`).
- `sources`: file provenance and hashes; `uncertainty`: unresolved assumptions/limitations; `change_record` or `artifacts`: reproducible action log/artifact references. The canonical engine also writes `artifacts` (plural); the runtime contract additionally lists change records. Do not remove these when overlaying.

The platform's generic runtime wording is represented by `change_record`; if a task explicitly requires a top-level key with another spelling, map it explicitly in `contract_values.json` (for example copy `evidence["change_record"]` to the required key).

## Canonical `result.json`

Key paths (stable in schema `stataudit.result/v1`):

| Path | Meaning |
|---|---|
| `tool`, `schema_version`, `case_id`, `status`, `status_reasons` | Identity/completion. `ok` means computation completed, not all assumptions passed |
| `analysis_mode`, `settings`, `environment` | `auto_exploratory`/`explicit_plan`, alpha, CI level, seed, resamples, duplicate/outlier policy, Python/package versions |
| `sources` | Manifest/task hashes and each dataset source path/relative path/format/SHA-256; SQLite includes table name; read-only SQL includes exact query |
| `datasets[]` | One analyzed table or query result per entry |
| `datasets[].dataset_id`, `label`, `source` | Stable input identity used by plan `dataset` selector |
| `datasets[].schema[]` | Column role, unit, missing/invalid counts, unique count, invalid examples, missing row IDs |
| `datasets[].audit` | Row counts, missing summary, exact-duplicate groups, per-column quality, outlier candidate fences/counts/row IDs |
| `datasets[].cleaning_ledger[]` | Empty for default retain. `drop_exact` records rows before/after, removed count and IDs |
| `datasets[].rows_in_primary_view` | Rows after global/per-dataset duplicate policy only; analysis-specific valid n is separate |
| `datasets[].descriptive.numeric[]` | Per-column n, mean, SD, SEM, quantiles, extrema, skew, kurtosis, MAD, CV, mean CI |
| `datasets[].descriptive.categorical[]` | Non-missing frequencies and percentages |
| `datasets[].results[]` | Inference objects for that dataset |
| `datasets[].correlations[]`, `regression`, `analysis_errors`, `figures` | Auto screen details or plan outputs and failures |
| `datasets[].artifacts` | Cleaned table, raw snapshot, row-quality CSV and figure paths relative to output root |
| `results[]` | Same inference objects as dataset results, flattened for convenient access |
| `primary_results[]` | Short index of group comparisons and successful OLS fits with method/p/interpretation and JSON evidence pointer |
| `descriptive_statistics`, `inferential_results` | Convenience views of computed evidence; canonical values remain in `datasets` |
| `uncertainty`, `manual_confirmation`, `warnings`, `input_notes` | Missingness/outlier/unit/design limitations, parser/SQL error records, analysis exceptions |
| `change_record[]`, `artifacts[]` | Ordered actions and all claimed output paths |
| `output_contract` | Original definition (when found), required field names, mapping status, already-present vs needs-mapping keys |

All paths in `artifacts` are relative to the output directory. `analysis_evidence.json` is written before overlay and remains available as the pre-contract canonical record; after `finalize`, `result.json` preserves all original canonical keys plus overlay fields and `contract_validation`.

## Inference object field map

### `group_comparison`

- Identity: `id`, `type`, `dataset_id`, `outcome`, `group`, `question`, `unit`, `alpha`, `status`.
- Sample: `groups[]` each with group name, full descriptive stats, missing/invalid exclusions; `n_rows_in_view`, `n_used`, `n_excluded`, `exclusions_note`.
- Diagnostic: `assumptions.normality` keyed by group name or `group_1/group_2`; `assumptions.variance_homogeneity` (or `variance` for insufficient result); `assumptions.independence`, `assumptions.policy`.
- Decision: `method_selection.requested`, `primary_short`, `reason`.
- `primary`: `method`, `method_short`, `statistic_name`, `statistic`, `df` (scalar or `[num,den]`; Welch denominator can be fractional), `p_value`, `estimates[]`, `effect_sizes[]`. For ANOVA, sums of squares/mean squares also present; Welch has `df_num`, `df_den`, `lambda`. Insufficient result has `status:"insufficient_evidence"`, `reason`, no fabricated primary.
- Estimate/effect entries: `name`, `symbol`, `estimate`, `direction`, `ci` with `level`, `low`, `high`, `method`; effects add `magnitude_heuristic`. `mean_difference` always first listed group minus second. Multi-group raw effects have no single pairwise direction. `eta_squared`, `omega_squared`, `epsilon^2_R` etc are omnibus variance indices.
- `sensitivity[]`: alternative methods with their own `method`, `method_short`, statistic/df/p and estimates/effects. Never silently replace primary with sensitivity.
- `posthoc`: `method`, `alpha`, `comparisons[]`; each has `group_1/group_2`, `test`, `statistic`, `df` where available, `estimate`, optional `ci`, `p_value_raw`, `p_value_adjusted`, `adjustment`, `effect_size`. Tukey/Games-Howell `p_value_raw` is null because the reported p is already studentized-range adjusted. Welch-Holm/Dunn have both.
- `multiple_testing` (auto group screens): `family`, `n_tests_in_family`, `p_holm`, `q_bh`, `note`. Auto family is all outcomes for that dataset/grouping. Plan confirmatory result has no auto family unless you compute one externally and record it.
- `interpretation`: machine-composed guarded English summary; you may translate/rephrase for the task but must preserve numerical/directional/uncertainty substance. `plot_suggestion`: chart guidance.

### `paired_comparison`

`outcome_1`, `outcome_2`, `unit_1/2`, `n_pairs`, `n_pairs_requested_rows`, `n_excluded`, `summaries`, `warnings`; inference fields as above; primary `mean_paired_difference`, Cohen `d_z` (paired SD) or Wilcoxon W, signed-rank/matched rank-biserial, optional CI. Direction is column1 minus column2.

### `correlation`

`variable_x/y`, `n_rows_in_view`, `n_pairs`, `n_excluded`, `primary` (Pearson r or Spearman rho, p, effect with CI), `both_coefficients.pearson/spearman`, assumptions, `multiple_testing` in auto, `interpretation`. Pearson CI is Fisher-z asymptotic; Spearman auto CI is paired-row bootstrap.

### `ols_regression`

`target`, `predictors`, `n_complete`, `excluded_rows_by_column`, `coefficients[]` (`term`, estimate, std_error, t_statistic, df, p_value, ci, BH q for slopes), `model` (`r_squared`, `adjusted_r_squared`, `overall_F`, dfs, `overall_F_p`, residual SE), `diagnostics` (Shapiro residual, Breusch–Pagan LM/p, VIF, condition number), `warnings`, `interpretation`. Slopes are adjusted observational associations in target units per one predictor unit.

### `categorical_association`

`levels_x/y`, `contingency_counts`, `expected_counts`, n/exclusions, assumptions/small-cell flag, optional `odds_ratio_2x2`, primary χ² or Fisher exact and Cramér V with bootstrap CI.

## Mapping arbitrary contract fields without fabrication

1. Open `result.json` and locate `output_contract.required_fields`. If the definition is a string/description rather than a key→meaning object, read `task.md` to disambiguate.
2. For each exact key, identify the estimand/test to which it refers. Prefer the primary result for the requested outcome, not the first row when multiple datasets exist. Use `dataset_id` and result `id`.
3. Write a mapping script or JSON with computed references. Examples below use generic names; substitute **actual** keys from `/input/case.json`.

| Hypothetical required key | Evidence source |
|---|---|
| `primary_test`, `main_test` | `chosen["primary"]["method"]` |
| `statistic`, `t_statistic`, `F_statistic`, `H_statistic` | `chosen["primary"]["statistic"]` (verify requested type) |
| `degrees_of_freedom`, `df` | `chosen["primary"]["df"]` |
| `p_value`, `primary_p` | `chosen["primary"]["p_value"]` |
| `effect_size` | The requested named effect object's `estimate`, or an object `{name,symbol,estimate,ci,direction}` if contract allows |
| `confidence_interval`, `ci` | `{"level":..., "low":..., "high":..., "method":...}` from the matching estimate/effect |
| `group_summary`, `descriptive_statistics` | `dataset["descriptive"]` or `chosen["groups"]`; preserve n/mean/SD/median in units |
| `missing_values`, `outliers`, `duplicates` | `dataset["audit"]` and `cleaning_ledger` |
| `assumptions` | `chosen["assumptions"]` |
| `interpretation`, `answer_summary` | `chosen["interpretation"]` or a faithful task-language synthesis with actual numbers |
| `cleaned_data`, `cleaned_table` | Relative artifact path `dataset["artifacts"]["cleaned_table"]` or inline records if contract demands inline |
| `figure`, `plot` | Existing relative path from `dataset["artifacts"]["figures"]`, verifying it fits the asked chart type |
| `limitations`, `uncertainty` | Relevant items from top-level `uncertainty` and chosen result; do not claim none remain |

4. If contract wants a single scalar but your chosen primary is omnibus F/H with no direction, do not assign a pairwise effect to that scalar under a different name. Read task wording; if it wants a specific contrast, run that contrast/multiplicity family explicitly. If a contract field demands a prediction not computed, derive only from real fitted objects when valid; otherwise keep it honest partial and state why.
5. For additional narrative/report file requests, write real text from computed evidence, put file under output root, add its relative path to `artifacts` via overlay if needed. Do not claim a figure/table exists unless it does.

## Minimal finalize overlay (interface example only)

`contract_values.example.json`:

```json
{
  "primary_p_value": 0.0,
  "cleaned_rows": 0,
  "answer_summary": "EXAMPLE ONLY — replace with a computed, task-specific sentence."
}
```

The zeros are interface placeholders, not results. In a real run compute values directly from evidence. `finalize` refuses only a wrong `case_id`; missing required names or (for `ok`) null required fields cause a nonzero validation exit. For honest partial results, missing supporting data may map to null/[] with the limitation in the narrative field/`uncertainty`, and `validate-output` reports `valid: true` only if keys/provenance are structurally complete while status honestly stays partial. Never relabel partial as ok to pass validation.
