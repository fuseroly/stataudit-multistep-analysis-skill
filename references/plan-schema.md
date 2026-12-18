# StatAudit plan JSON

A plan selects datasets and real columns. It contains no rows, no answers and no hard-coded statistics. Unknown keys are ignored (except documented ones); unknown `type` produces a visible failed operation, not a silent skip. Missing required column/key yields an `insufficient_evidence` or failed operation rather than invented numbers.

When `/input/case.json` itself contains `analysis_plan` (or `analysisPlan` / `plan.questions`), StatAudit compiles that manifest plan automatically with `scripts/case_adapter.py`; no separate plan file is then needed. The adapter accepts `group_compare`/`group_comparison`, `correlation`, `paired`, `ols`, `categorical_association` and `descriptive`, infers a missing type only from explicit `outcome+group` or `x+y` fields, preserves explicitly named tests and optional `groups` subsets, and records notes in `applied_plan.plan_adapter_notes`. It also applies a manifest `derive` block (right-closed numeric bins with labels, numerator/denominator ratios, or safe arithmetic expressions) before schema inference; every derived column appears in `result.json.derived_columns`. Column references are resolved case/punctuation-insensitively to actual columns, but ambiguous names remain unresolved and fail visibly.

## Top-level

| Key | Type | Default | Meaning |
|---|---|---|---|
| `seed` | nonnegative int | `20250308` | Base deterministic RNG seed |
| `bootstrap` | int ≥20 | `1500` | Requested stratified/paired bootstrap replicates; some auto correlation/rank paths cap at 1200/1000/400 for responsiveness and report actual count |
| `alpha` | 0<α<1 | `0.05` | Two-sided decision/CI level |
| `cleaning.duplicate_policy` | `retain` or `drop_exact` | `retain` | Global exact-row handling. Drop only with documented justification |
| `cleaning.outlier_policy` | documented string | `flag_and_retain` | Automatic deletion is intentionally unsupported; any other value is recorded in settings but tails remain retained |
| `dataset` | str/int | none | Default table for operations when multiple discovered. Single-table auto-resolution works without it |
| `datasets` | object | none | Per-dataset override, keyed by dataset ID or label, currently `duplicate_policy` |
| `analyses` | array | required for explicit plan | Ordered operations; result order and IDs follow it |

CLI `--seed`, `--bootstrap`, `--alpha` override plan values when explicitly supplied. Operation-level `seed`, `bootstrap`, `alpha` override globals for that operation. `id` must be unique and filesystem-safe-ish for figure filenames; duplicate IDs are allowed in JSON but make referencing ambiguous, so prefer unique descriptive IDs.

## Operations

### `group_comparison`

`outcome` (numeric column), `group` (categorical/discrete column with 2–30 observed levels). `method`: `auto` default; for two groups `student_t`, `welch_t`, `mann_whitney`; for ≥3 `anova`, `welch_anova`, `kruskal`. Explicit method that does not fit k returns `insufficient_evidence`. `question` copies the task question. `type` may itself be an explicit method alias (`welch_anova`, `kruskal`, `welch_t`, etc.).

### `paired_comparison`

`columns:[first, second]` or `col1`/`col2` (or `x`/`y`); numeric, paired by valid row position. `method`: `auto` default, `paired_t`, `wilcoxon`; `type:"paired_t"` aliases. `outcome_1/2` are accepted through `columns` only. Do not use two-group independent path on matched data.

### `correlation`

`x`,`y` numeric; `method`: `auto`, `pearson`, `spearman`. Both coefficients/p always stored. Missing one of pair excludes that row from this analysis only.

### `categorical_association`

`x`,`y` distinct columns; builds contingency counts from complete non-missing pairs. Both should be categorical/discrete for subject meaning; numeric-like category codes may be used if the task defines them as categories. Primary χ² except small 2×2 uses Fisher exact.

### `ols`

`target` numeric; `predictors` nonempty array of distinct other numeric columns. List confounders/adjusters based on the task/causal diagram, not stepwise p-value selection. Returns adjusted associations only.

### `describe`

Optional `columns`; descriptive results already cover every column. Useful only to record that a descriptive request was intentional. `status:"ok"` for fulfillment marker, not a new test.

## Example skeleton (synthetic column names)

```json
{
  "seed": 20250308,
  "bootstrap": 1500,
  "alpha": 0.05,
  "cleaning": {"duplicate_policy": "retain", "outlier_policy": "flag_and_retain"},
  "dataset": "study.csv",
  "analyses": [
    {"id":"score_by_treatment","type":"group_comparison","outcome":"score","group":"treatment","method":"auto","question":"Does score differ across treatment arms?"},
    {"id":"dose_response","type":"correlation","x":"dose","y":"score","method":"auto"},
    {"id":"adjusted_score","type":"ols","target":"score","predictors":["dose","baseline_score"]},
    {"id":"paired_week","type":"paired_comparison","columns":["week4_score","baseline_score"],"method":"auto"}
  ]
}
```

Run only operations that answer the task; this skeleton intentionally spans every interface. It is not a recommended shotgun analysis of one study. If both treatment arms and week columns exist, model design explicitly and avoid duplicate/conflicting primary questions.

## Selection and reporting notes

- Auto method uses distribution/scale diagnostics and never p-values. Explicit method is allowed when the task prescribes it, but still read `assumptions` and `sensitivity`; report assumption failures.
- Confirmatory multiple comparisons: choose the family from the protocol. Built-in post-hoc family is attached to primary omnibus. For several pre-specified primary outcomes or custom contrasts, record/adjust that family explicitly in the Agent's synthesis using standard Holm/BH formulas, or run an appropriate model; do not call auto screening confirmatory.
- If several independent tables are present and only some matter, set `dataset` on each operation. Unselected tables still get audit/descriptive evidence but no planned inference.
- If a plan operation requests a nonexistent column or unsupported type, it is recorded in `analysis_errors` and the overall status becomes `partial`; fix the plan from actual inventory and rerun, do not ignore a failed primary.
