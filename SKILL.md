---
name: weekly-skill
description: "Evidence-first statistical analysis for research tables: audit missing values, invalid numeric entries, duplicates and outliers; compute assumption-aware group tests, effect sizes and confidence intervals; read CSV/JSON/SQLite; and emit reproducible report, cleaned table and result.json evidence."
---

# StatAudit — evidence-first statistical analysis

Use this Skill whenever a research task asks you to describe data, compare groups, quantify an association, interpret a confidence interval or effect size, or produce a reproducible statistical report from tabular inputs. It is designed for messy scientific tables and mixed CSV/JSON/SQLite materials. It produces evidence; the Agent remains responsible for reading the real task and mapping the requested output contract.

## Non-negotiable operating rules

1. **Read the actual inputs first.** Inspect the runtime `task.md`, `case.json`, and any `environment/resources.yaml`. Use actual columns, units, study design and output requirements. Never substitute remembered values for an Iris, Wine, Concrete or other named dataset; never assume a domain label makes a method appropriate.
2. **Compute, do not invent.** Every reported number must come from executing code on the supplied values or from supplied metadata. Preserve nulls and failures as nulls with reasons. Do not fill missing values with zero or fabricate a p-value.
3. **Respect the stated estimand and design.** Auto screening is exploratory. If the task asks a specific comparison, outcome, method, multiplicity family, equivalence margin, or output schema, express that request in a plan and report it as the primary analysis. Do not choose the method that gives the smallest p-value.
4. **Clean transparently.** Missing, invalid numeric text, exact duplicates and distribution-tail candidates are separate ledgers. The default retains rows and flags issues. Use `drop_exact` only when the task/provenance explicitly justifies exact-row deduplication; an identical feature vector is not automatically a duplicate person or specimen. Never silently remove outliers.
5. **Bring magnitude and uncertainty with every claim.** Report estimates in original units, compatible confidence intervals, effect size with its definition/direction, exact test statistic and df where applicable, raw and adjusted p-values when multiplicities exist, and the assumptions that remain unverified.
6. **Never overstate.** A significant result is evidence against a null model, not proof of efficacy or causation. A non-significant result is not proof of no difference or equivalence. A 95% CI for a mean is not a 95% range of individuals. Rank tests are not automatically median tests.
7. **Finish the contract.** `result.json` must contain `case_id`, all original `output_contract` fields at its top level, and honest `status`, `sources`, `uncertainty`, `change_record`, `artifacts`. Do not leave an auto-generated draft unmapped. The runtime says final actual results belong under `/app/output`.

## Locate the installed Skill

Let `SKILL_DIR` be the directory containing this `SKILL.md` (the platform installs it at `/skills/weekly-skill`). Let `PY` be an interpreter with NumPy and SciPy (`python3`, or `python` if needed). Paths below assume the runtime contract `/input`, `/app/work`, `/app/output`; if the current task supplies different paths, use the actual paths.

```bash
SKILL_DIR="/skills/weekly-skill"          # or the directory where this SKILL.md was loaded from
PY=python3
"$PY" "$SKILL_DIR/scripts/statlab.py" --version
"$PY" "$SKILL_DIR/scripts/multistep.py" --version
```

`inspect` only discovers inputs and roles. It does not test hypotheses. Supported readers include sniffed CSV/TSV, JSON/JSONL tables, inline JSON rows, SQLite tables/views, and a single read-only `SELECT`/`WITH` query from `case.json` or a `.sql` file. If an optional format (for example XLSX without its reader) is not parsed, record it and use a real available converter; do not pretend it was analyzed.

## Multi-step workflow and checkpoints

Run the chain in this order and keep every stage's artifact:

1. **Inventory / alignment:** `inspect` → `/app/work/inventory.json` (source hashes, tables, candidate SQL, column roles/units/missingness). Check that the fields named by the task actually exist before proceeding.
2. **Import + cleaning ledger:** `analyze` reads only the real supplied files and writes raw snapshots, canonical cleaned table, per-row quality flags and explicit change records. Missing/invalid/duplicate/outlier handling is never silent.
3. **Design + diagnostic gate:** an explicit manifest `analysis_plan` is compiled automatically (including `derive` bins/ratios and `group_order`); otherwise write a plan naming the real outcome/group or x/y columns. Diagnostics are computed before the primary method is selected, and the other applicable method remains in `sensitivity`.
4. **Evidence computation + figures:** primary estimates, compatible effect sizes/CIs, multiplicity and guarded interpretations are written to `result.json`; charts are selected for the data shape (group boxplots, distribution histograms, correlation heatmap) and reference the same computed evidence.
5. **Report + contract handoff:** `report.md` is generated from the same evidence object; common unambiguous contract fields are mapped automatically with their basis recorded. Review `contract_validation`, map/override task-specific fields via `finalize`, then run `validate-output`.

`scripts/multistep.py` is the checkpointed runner for this chain. It writes `/app/work/pipeline_state.json` and `/app/output/pipeline_manifest.json`: each stage's command, UTC start time, wall time, return code, hashes/bytes of its actual outputs, and bounded stdout/stderr tail. `multistep.py resume ...` skips a stage only when its prior `status=ok`, input/plan/value signature is unchanged, and every expected output still exists and is non-empty; re-running an upstream stage invalidates all downstream checkpoints. Exit codes: `0` completed and contract valid, `3` analysis completed but contract/validation needs review, `1` inspect/analyze failed. This is recovery without silently reusing stale evidence.

If a stage fails, read its recorded reason instead of skipping it: `pipeline_manifest.json`, `run.log`, `status_reasons`, `warnings`, `input_notes`, `datasets[*].analysis_errors` and `contract_validation` point to the failed stage. A failed optional figure or optional format does not erase successfully computed evidence; a missing table or unavailable inference keeps an honest `insufficient_evidence`/`partial` status. Re-run with `multistep.py resume`; add `--no-figures` only to isolate a plotting dependency problem.

## Fast path: run the evidence engine

First run the evidence engine on the actual input. If the runtime `case.json` carries an explicit `analysis_plan` (also accepted as `analysisPlan` / `plan.questions`), the engine automatically compiles it into a confirmatory plan: `group_compare` / `group_comparison`, `correlation`, `paired`, `ols`, `categorical_association`, and `descriptive` are recognized; common explicit test names (for example `welch_anova`, `kruskal`, `mann_whitney`, `pearson`, `paired_t`) are preserved as requested methods. A `derive` block in the manifest is applied and audited before analysis (numeric binning with edge labels, numerator/denominator ratios, or safe arithmetic expressions); `group_order` controls categorical display order and `cleaning.duplicate_policy` is honored. `result.json.applied_plan.source` records what was used. With no explicit plan, the same command runs the disclosed auto exploratory screen: it profiles every table, computes numeric/categorical descriptives, audits quality, screens each categorical grouping variable against each numeric outcome, computes numeric correlations with multiplicity adjustments, fits an exploratory OLS only when a target-like name is present, and generates descriptive figures.

```bash
"$PY" "$SKILL_DIR/scripts/multistep.py" run \
  --input /input --case /input/case.json \
  --out /app/output --work /app/work \
  --seed 20250308 --bootstrap 1500 --timeout 780
```

If `/input/case.json` does not exist, omit `--case`. The runner invokes the same evidence engine (`statlab.py inspect` → `statlab.py analyze` → optional `finalize` → `validate-output`) and writes:

- `/app/output/result.json` — canonical machine-readable values and all evidence; `/app/output/analysis_evidence.json` is an untouched copy of this computed evidence.
- `/app/output/report.md` — human-readable tables and guarded interpretations.
- `/app/output/cleaned_<dataset_id>.csv` and `/app/output/cleaned.csv` — canonicalized primary-view values (numeric strings normalized, missing blank); original values remain in `evidence/raw_snapshot_*.csv` and the unmodified source.
- `/app/output/audit/row_quality_<dataset_id>.csv` — row-level missing/invalid/duplicate/outlier flags.
- `/app/output/figures/*.png` and `*.svg` when plotting is available — descriptive figures only.
- `/app/output/run.log` — settings, input hashes and completed actions.
- `/app/output/pipeline_manifest.json` — stage-by-stage checkpoint/receipt chain with durations, return codes and actual output hashes; `/app/work/pipeline_state.json` is the resumable ledger.

Read the JSON summary printed to stdout, then **actually open** `result.json` and `report.md`. In `result.json`, dataset-level evidence is under `datasets[*]`; primary found effects are under `primary_results`; inferential objects are in both `datasets[*].results` and top-level `results`. `derived_columns` records every bin/ratio/expression applied. When an `output_contract` is present, common unambiguous required names (for example `n_rows`, `variables`, `key_findings`, `assumptions`, `outputs`, `cleaned_data`, `report_path`, `p_value`, `effect_size`, `confidence_interval`) are also mapped to the top level automatically and listed in `contract_validation.auto_mapped_fields`; `contract_validation.valid` and `output_contract.needs_agent_mapping` say what still needs review.

### Interpret the schema before believing the screen

- `status: ok` means the engine completed; it does not mean every assumption passed or every result is confirmatory.
- `analysis_mode: auto_exploratory` is a broad screen. Its `multiple_testing` annotations state the family. Use it to orient, then write a plan for the task's actual primary questions.
- Every group result contains `unit`, `group` summaries with n, `n_used`, `n_excluded`, `assumptions`, `method_selection.primary_short` and `reason`, `primary`, `sensitivity`, optional `posthoc`, and `multiple_testing`.
- `primary.estimates` contains raw-unit estimates with CIs (for example mean difference, Hodges–Lehmann shift). `primary.effect_sizes` contains named dimensionless effects, each with `estimate`, `direction`, optional `ci`, and a heuristic magnitude label. Treat heuristic labels as conventional, not domain thresholds.
- `audit` holds missing counts/IDs, invalid numeric text, exact-duplicate groups, and Tukey/modified-z tail candidates. `cleaning_ledger` explicitly records any deletion; an empty ledger means rows were retained. `rows_in_primary_view` is the row count after only the declared global policy; each analysis still excludes its own invalid/missing outcome values and reports that n.
- If `status` is `partial` or `insufficient_evidence`, read `status_reasons`, `reason`, and `analysis_errors`. Report the supported part and the precise limitation; never upgrade it to a completed claim.

## Plan mode: bind the analysis to the task

Auto mode cannot infer the study design or which outcome is primary. After inspecting the task and actual columns, write `/app/work/plan.json`, then rerun with `--plan`. A plan does not embed data or answers. See `templates/plan.example.json` and `references/plan-schema.md`.

```json
{
  "seed": 20250308,
  "bootstrap": 1500,
  "alpha": 0.05,
  "cleaning": {"duplicate_policy": "retain", "outlier_policy": "flag_and_retain"},
  "analyses": [
    {"id": "primary_groups", "type": "group_comparison", "dataset": "data.csv",
     "outcome": "actual_outcome_column", "group": "actual_group_column", "method": "auto",
     "question": "Copy the specific research question here"},
    {"id": "association", "type": "correlation", "x": "actual_x", "y": "actual_y", "method": "auto"},
    {"id": "adjusted_model", "type": "ols", "target": "actual_y", "predictors": ["actual_x1", "actual_x2"]}
  ]
}
```

Replace every placeholder with actual column names; the snippet is an interface example, not a finding. Supported operation types:

| Task asks for | Plan `type` | Required keys | Optional |
|---|---|---|---|
| Compare a numeric outcome across a categorical group | `group_comparison` | `outcome`, `group` | `method`: `auto` (default), `student_t`, `welch_t`, `mann_whitney`, `anova`, `welch_anova`, `kruskal`; `alpha`, `seed`, `bootstrap`, `question`, `id` |
| Compare two measurements on the same rows | `paired_comparison` | `columns`: `[col1, col2]` | `method`: `auto`, `paired_t`, `wilcoxon`; `alpha`, etc. Use only when row pairing is real, not merely adjacent columns |
| Numeric–numeric association | `correlation` | `x`, `y` | `method`: `auto`, `pearson`, `spearman` |
| Two categorical variables / contingency table | `categorical_association` | `x`, `y` | `alpha`, etc. |
| Adjusted linear association | `ols` | `target`, `predictors` (numeric columns) | `alpha`, etc. |
| Only describe columns | `describe` | optional `columns` | Results are already in `datasets[*].descriptive` |

For legacy convenience, a group operation may instead use `type` equal to an explicit method name (`welch_anova`, `kruskal`, etc.); its method then defaults to that name. `method: auto` uses a disclosed rule based on diagnostics, never on p-values. State a method explicitly only when the task/protocol requires it; still report the diagnostics and the other methods as sensitivity.

`cleaning.duplicate_policy` is global (`retain` default, or `drop_exact` only with justification). A per-dataset override may be placed in top-level `datasets: {"<dataset_id-or-label>": {"duplicate_policy": "..."}}`. Outliers are always flagged and retained. With multiple discovered tables, provide `dataset` for each operation using a dataset ID from `inspect`/`result.json`, a source filename, or a SQLite table name; otherwise the ambiguous operation is recorded as a failure. If multiple tables are really one logical SQL join, put the explicit read-only join as `sql` in the manifest or run it yourself with sqlite3 and save its real result as CSV under `/app/work`, then point the plan at both the raw tables and the derived table.

## Output-contract completion — mandatory before answering

The canonical engine cannot know what arbitrary `output_contract` field names mean. The runtime requires final `/app/output/result.json` to include **every original `output_contract` field at top level plus `case_id`**, with honest status, sources, uncertainty and change records. Do the following after the analysis is complete (auto or plan):

1. Re-read `/input/case.json`'s actual `output_contract` and any schema in `/input/task.md`. `result.json` records `output_contract.required_fields`, `contract_validation` and `needs_agent_mapping`. If `contract_validation.valid` is already `true` and the auto-mapped meanings match the task, no extra overlay is required; otherwise continue below. Treat `auto:` mappings as a reviewed starting point, not as permission to leave a semantically wrong value in place.
2. Compute the real requested values from the governing evidence object(s). Do not confuse units: a mean difference uses original units; standardized effect uses its symbol; a multi-group omnibus p is not a pairwise adjusted p. If the task asks for tables, include arrays/objects; cleaned data/report/figure paths should point to files that actually exist under `/app/output`.
3. Write only a JSON object of field→value mappings to `/app/work/contract_values.json`. You may use a small Python script to pull values from `result.json`; never hand-type a statistic. For example, mapping a hypothetical contract with `primary_p_value` and `cleaned_rows` uses the actual primary result's `primary.p_value` and the dataset's `rows_in_primary_view`. Put human-readable conclusions in clearly text contract fields without adding claims absent from evidence.
4. Merge and validate atomically:

```bash
"$PY" "$SKILL_DIR/scripts/statlab.py" finalize \
  --input /input/case.json --canonical /app/output/result.json \
  --values /app/work/contract_values.json --out /app/output/result.json
"$PY" "$SKILL_DIR/scripts/statlab.py" validate-output \
  --input /input/case.json --result /app/output/result.json
```

`finalize` keeps all computed evidence, overlays top-level contract fields, refuses a wrong `case_id`, writes `contract_validation`, and exits nonzero if required keys are missing. An `ok` result may not leave a required field null; for a genuinely `partial`/`insufficient_evidence` result, put the key with null/[] plus the reason in `uncertainty` or the mapped explanation field and state the limit. Never rename or drop an original contract key. If no `output_contract` exists in the input, still retain the canonical `case_id`, status and evidence companions and tailor `report.md`/an added `answer.md` to the narrative request. See `references/contract-and-outputs.md` for schema and mapping patterns.

## If the task needs more than the built-in operations

- First use plan mode for every supported question. Avoid fitting every available column just because a dataset has many columns.
- For an outcome not covered (for example equivalence/non-inferiority, survival, mixed models, multiple imputation, mediation, clustering, or a specific contrast), the CLI's standard tests are **not** that analysis. State the limitation and implement the correct pre-specified analysis with installed scientific libraries if feasible; preserve the same evidence fields, n/exclusions, assumptions, estimate, CI, effect and source trail. Never substitute a different routine test and label it as the requested one.
- For a hypothesis about a subgroup or covariate-adjusted contrast, do not present an unadjusted overall test as if it answered it. Create the real subset/adjustment, log it, and report reduced n or model assumptions.
- If software is unavailable, try the other installed numeric interpreter or use another installed statistics environment; record the failure honestly if none can run. The package requirements and optional boundaries are in `references/methods.md`.
- Additional human-readable synthesis may go in `/app/output/answer.md`; the machine truth stays in `result.json`, and all numbers in prose must match it.

## Final response checklist

- [ ] Actual input files were read; dataset IDs, source locations and SHA-256 provenance are present.
- [ ] Missing/invalid/duplicate/outlier audit is reported, including zeros where none found; no silent deletion or imputation.
- [ ] The primary design/estimand is named; paired/clustered data were not treated as independent groups.
- [ ] Distribution and variance diagnostics were examined; the selected method, alternatives and limitations are explicit. Unverified independence is flagged.
- [ ] Raw-unit estimate and CI, compatible effect size and CI, statistic/df/p are mutually consistent; p-values are not written as `p<0.05` when a numeric value exists.
- [ ] Multiplicity adjustments name their family; exploratory results are not stated as confirmed effects.
- [ ] Interpretation distinguishes statistical from practical/causal claims and reports remaining uncertainty.
- [ ] `report.md`, cleaned table, row-quality evidence, `result.json` and any claimed figure exist and agree.
- [ ] Every `output_contract` key is at top level of final `result.json`; `validate-output` reports `"valid": true` or the response honestly explains the missing/blocked item and partial status.

Detailed formulas, decision rules, file schema, and recovery procedures: [methods](references/methods.md), [contract and outputs](references/contract-and-outputs.md), [plan schema](references/plan-schema.md), [troubleshooting](references/troubleshooting.md). A synthetic worked interface example is in `examples/minimal_demo/` and is explicitly **not** an official result.
