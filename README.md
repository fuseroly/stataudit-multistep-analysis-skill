English | [简体中文](README.zh-CN.md)

# StatAudit — Evidence-First Statistical Analysis Skill

StatAudit is a text-only Agent Skill for **Agentic Science Playground challenge `agent-6aefb2fd` — Multi-Step Data Analysis Agent**. It helps an Agent analyze real research tables without losing the calculation trail: audit dirty data, choose a test based on design and diagnostics, report estimates with confidence intervals and compatible effect sizes, plot the right summary, and explain what the evidence does **not** establish.

> Official benchmark cases are supplied only by the platform at evaluation time. This repository contains the reusable Skill, general methods, synthetic examples and validation evidence — **not precomputed official answers**. The platform-assigned result for the submitted bundle is recorded below; no per-case hidden outputs or component sub-scores are claimed.

## What it solves

A number from a statistical package is not yet a defensible scientific result. Missing values may be zeros by accident; malformed numerics may silently become `NaN`; exact duplicate rows may inflate n; tails may be real observations rather than errors; non-normal small groups and unequal variances may invalidate a default t-test or ANOVA; p-values alone hide magnitude and uncertainty. StatAudit makes those decisions explicit, reproducible and reviewable.

## Core capabilities

| Area | What is delivered |
|---|---|
| Transparent ingest | CSV/TSV/text tables with delimiter/encoding detection, JSON/JSONL and inline rows, SQLite tables/views, one read-only `SELECT`/`WITH` query from a manifest or `.sql`; headerless numeric `.data` files receive honest generic names; every source has provenance |
| Quality ledger | Per-column missing vs invalid numeric counts and row IDs; exact full-row duplicate groups; Tukey 1.5/3 IQR fences and MAD-based modified-z tail candidates; units only from supplied metadata; **flag first, never silently delete or zero-fill** |
| Describe | n/sum, mean, sample SD, SEM, Student-t CI for the mean, linear type-7 quartiles, median, extrema, IQR, adjusted skewness/excess kurtosis, MAD, CV; categorical frequencies |
| Two-group inference | Diagnostic-driven Student pooled t, Welch unequal-variance t, or Mann–Whitney; raw mean-difference intervals, Cohen d/Hedges g with intervals, rank-biserial correlation, Hodges–Lehmann shift, probability of superiority |
| Multi-group inference | Classical one-way ANOVA (η², ω² with within-group bootstrap intervals), Welch ANOVA, Kruskal–Wallis; Tukey HSD, Games–Howell or tie-corrected Dunn with Holm as appropriate; sensitivity results retained; auto-screen multiplicity families reported |
| Paired and association | Paired t / Cohen dz and its interval, Wilcoxon signed-rank with matched rank-biserial; Pearson/Spearman correlation with CI; chi-square, small-cell Fisher exact for 2×2, odds ratio and Cramér V; explicit warning when units prevent meaningful raw differences |
| Adjusted linear model | Exploratory numeric OLS with coefficient estimates/SE/t/p/CI, overall F, R²/adj R², residual Shapiro–Wilk, Breusch–Pagan, VIF and condition number; no causal overclaim or p-value variable selection |
| Reproducible outputs | Machine-readable `result.json` with full evidence, guarded `report.md`, canonical `cleaned*.csv`, raw-value snapshots, row-level quality CSV, optional PNG/SVG descriptive figures, input SHA-256 and package versions, fixed seed and deterministic bootstrap |
| Contract discipline | Conservative automatic mapping of unambiguous common `output_contract` names, explicit Agent review/override for task-specific meanings, atomic `finalize`, mandatory `case_id` match and `validate-output` fail-closed check |

### Multi-step chain covered by one call

`inspect → import/align → quality audit → plan → analyze → figures → report → contract review` are explicit stages. `inspect` writes the input inventory; `analyze` records stage outputs in `result.json`, `run.log`, cleaned/raw snapshots, row-quality ledger and `figures/`, then `validate-output` checks the final contract. Each stage writes a durable artifact, so a later stage can be inspected or rerun without starting from scratch. The manuscript and charts are generated from the same computed evidence; the Agent reviews semantic mapping and failure/uncertainty records before handoff.

See [SKILL.md](SKILL.md) for the operational playbook and [references/methods.md](references/methods.md) for formulas, assumptions and limits.

## Quick start

Requirements: Python ≥3.10, NumPy and SciPy; matplotlib only for figures. Locally validated versions are in [requirements.txt](requirements.txt). No runtime network access is required. Set `SKILL_DIR` to this repository root (the evaluator installs the same content under `/skills/weekly-skill`).

```bash
python3 "$SKILL_DIR/scripts/multistep.py" --version
python3 "$SKILL_DIR/scripts/multistep.py" run \
  --input /input --case /input/case.json \
  --out /app/output --work /app/work \
  --seed 20250308 --bootstrap 1500 --timeout 780
```

The checkpointed runner executes `inspect` → `analyze` (import/audit/plan/diagnostics/inference/figures/report) → optional contract `finalize` → `validate-output`, recording each stage in `/app/output/pipeline_manifest.json` and `/app/work/pipeline_state.json`. Use `multistep.py resume` with the same arguments after an interruption: only valid completed checkpoints are skipped; re-running an upstream stage invalidates downstream checkpoints. Exit `0` means contract valid, `3` means analysis finished but contract needs review, `1` means failure. The lower-level commands remain available for targeted debugging.

If the actual `case.json` carries `analysis_plan`/`analysisPlan` (with optional `derive`, `group_order`, and `cleaning.duplicate_policy`), `analyze` compiles and runs that explicit plan automatically; `applied_plan.source` records this. With no supplied plan, `analyze` is an **exploratory evidence screen**. For confirmatory questions not stated in the manifest, inspect the actual files, write a plan that names real columns/design, and rerun with `--plan /app/work/plan.json`. A synthetic template is [templates/plan.example.json](templates/plan.example.json); full schema and examples are in [references/plan-schema.md](references/plan-schema.md).

The engine automatically maps common unambiguous contract names (such as `n_rows`, `variables`, `key_findings`, `assumptions`, `outputs`, `cleaned_data`, `report_path`, `p_value`, `effect_size`, `confidence_interval`) and records the basis under `contract_validation.auto_mapping_basis`. After reading the actual task and computed evidence, review those values and explicitly map or override any task-specific field:

```bash
python3 "$SKILL_DIR/scripts/statlab.py" finalize \
  --input /input/case.json --canonical /app/output/result.json \
  --values /app/work/contract_values.json --out /app/output/result.json
python3 "$SKILL_DIR/scripts/statlab.py" validate-output \
  --input /input/case.json --result /app/output/result.json
```

Unrecognized or genuinely ambiguous names stay in `needs_agent_mapping`; the generic engine never invents a statistic. See [references/contract-and-outputs.md](references/contract-and-outputs.md) for field paths, a worked mapping table and honest partial-status rules.

## Minimal worked example (synthetic, illustrative only)

[examples/minimal_demo](examples/minimal_demo/README.md) contains 18 deliberately constructed observations, a toy contract with four fields, the exact invocation and real generated output. **It is labelled `example-synthetic-not-official-001`; it is not real experimental data or an official case answer.** It shows the full analyze → inspect evidence → overlay computed values → validate cycle.

## Repository map

```text
submission/                         # Git repository root and Skill submission root
├── SKILL.md                        # installable Agent Skill (frontmatter name: weekly-skill)
├── SUBMISSION.md                   # Chinese submission narrative: good task / work / effect
├── GITHUB_URL.txt                  # public repository link for the competition form
├── README.md / README.zh-CN.md     # English / Chinese project documentation
├── requirements.txt                # validated dependency versions and optional packages
├── scripts/
│   ├── multistep.py                # checkpointed chain runner: inspect→analyze→finalize→validate
│   ├── statlab.py                  # CLI, readers, audit ledger, plots, report, contract tools
│   ├── case_adapter.py             # case.json plan/derive compiler and conservative contract mapper
│   └── statcore.py                 # numerical inference and effect/interval calculations
├── references/
│   ├── methods.md                  # formulas, diagnostic rules, scope and interpretation limits
│   ├── contract-and-outputs.md     # evidence schema, mapping, finalization and partial results
│   ├── plan-schema.md              # explicit analysis-plan interface
│   └── troubleshooting.md          # failure handling and recovery
├── templates/                      # clearly marked interface-only plan and overlay examples
└── examples/minimal_demo/          # synthetic input + illustrative output, never official results
```

Developer validation scripts, public-data smoke runs and generated runtime artifacts are kept outside the Git repository in the sibling project workspace; they are not part of the submitted Skill package.

## Verification and known boundaries

- **Numerical checks:** 90/90 passed against SciPy/statsmodels/closed-form references (test, df, p, intervals, effect sizes, Tukey, Welch ANOVA, OLS inference, VIF, Breusch–Pagan).
- **Checkpointed orchestration check:** synthetic end-to-end demo completed all four stages; a second `resume` skipped all four valid checkpoints; after deleting `report.md`, `resume` re-ran only `analyze` and then invalidated/re-ran `finalize` and `validate`, restoring the validated contract.
- **Manifest adapter checks:** 6/6 passed for `analysis_plan` aliases/nested questions, conservative `derive` (bin/ratio/expression), case/space-insensitive column resolution, explicit subset/group order, JSON-Schema required-vs-optional handling, contract auto-mapping/status enum, and leaving an unknown field unresolved rather than fabricating it.
- **End-to-end synthetic checks:** dirty CSV audit/determinism, explicit dedup ledger, five planned operations, SQLite tables + read-only query + failed-query logging, numeric OLS, inline JSON, contract round-trip/wrong-case rejection, degenerate inputs and missing-table honesty all passed.
- **Scale smoke:** public-shape Iris/Wine/Concrete runs completed without analysis errors; Wine 178×14 with default bootstrap produced 13 group analyses and 12 figures in about 17 seconds on the local machine. These are engineering observations, not official scores.
- **Not provided:** inferential procedures for complex designs (survival, longitudinal/mixed, clustered, multiple imputation, formal equivalence/non-inferiority, causal identification). StatAudit states these boundaries rather than mislabelling a generic test. It does not design experiments, estimate sample size or write papers.

## Competition alignment and compliance

- **Evidence over assertion:** every statistics claim has machine-readable values, n/exclusions, assumptions, alternatives, sources, uncertainty and a change record.
- **Reproducibility:** fixed seed, actual package versions, raw snapshots, SHA-256, deterministic point calculations and seeded percentile intervals; reports generated from the same result object rather than retyped.
- **Reliability:** insufficient/degenerate cases yield explicit reasons; malformed numeric entries and SQL failures stay visible; no fabricated software state or data.
- **Reusable ecology:** English Skill instructions, formulas, schema maps, templates, troubleshooting and a labelled synthetic example can be used beyond these three cases.
- **Submission hygiene:** Skill resources are plain text, no symlinks or official precomputed outputs; `SUBMISSION.md` contains no credentials. Never commit API tokens, passwords, personal or private runtime data. The repository is readable without authentication and distinguishes local engineering validation from platform-controlled scoring.

中文读者请转到 [简体中文 README](README.zh-CN.md)。
