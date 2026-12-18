# StatAudit evidence report — example-synthetic-not-official-001

**Tool:** StatAudit 1.0.0
**Status:** `ok`
**Analysis mode:** `auto_exploratory`
**Alpha:** 0.05 | **Bootstrap resamples:** 1500 | **Seed:** 20250308

## Executive evidence summary

- **ds_example_study_d161728f / group__response_time_ms__by__group:** Student independent-samples t-test (pooled variance) gave t(16)=4.413, p=0.000435151. Estimated mean difference (control minus intervention) = 15, 95% CI [7.795, 22.21]. Standardized effect: Hedges' g (small-sample bias corrected) = 1.981, 95% CI [0.8495, 3.075] (large by conventional heuristic only); direction is group 1 minus group 2. At the prespecified two-sided alpha=0.05, reject the null hypothesis. The mean-difference interval concerns the average effect, not individual values. Practical importance requires a domain threshold.
- **ds_example_study_d161728f / group__baseline_score__by__group:** Student independent-samples t-test (pooled variance) gave t(16)=1.603, p=0.128583. Estimated mean difference (control minus intervention) = 1.622, 95% CI [-0.5237, 3.768]. Standardized effect: Hedges' g (small-sample bias corrected) = 0.7195, 95% CI [-0.2049, 1.623] (large by conventional heuristic only); direction is group 1 minus group 2. At the prespecified two-sided alpha=0.05, do not reject the null hypothesis; this is not evidence that groups are equivalent. The mean-difference interval concerns the average effect, not individual values. Practical importance requires a domain threshold.
- **ds_example_study_d161728f / auto_ols__response_time_ms (OLS):** OLS on 18 complete rows explains R^2=0.7904 (adjusted R^2=0.7773); overall F p=8.114e-07. Each slope is the adjusted mean difference in the target per one-unit increase in that predictor, holding the other listed predictors fixed, with a conventional OLS confidence interval. This is observational conditional association, not a causal effect. Review VIF, residual plots, influence diagnostics and missingness before substantive interpretation.

Numeric values below are computed from the actual input. Heuristic magnitude labels (small/moderate/large) are conventional aids, not domain-specific practical-significance thresholds. Exploratory screening is labelled as such and is not confirmation.

## Dataset `ds_example_study_d161728f`

Source: `example_study.csv` | format: `csv` | SHA-256: `d161728f043b156edfbdcdc6f2be06289f4d7a5dd4f9654fe9a1951380426cdb` | rows: 18 | columns: 4.

### Data-quality audit and cleaning ledger

- Missing tokens in 0 of 18 rows (0.0%). Available-case n is reported per analysis; no missing value was replaced with zero.
- Exact duplicate scan: 0 duplicate groups and 0 extra rows. Retain all records and flag exact duplicates by default. Identical measurements can be genuine distinct observations; only a validated key or explicit plan policy can justify deletion.
- Missing mechanism: Cannot be identified from observed values alone; MCAR/MAR/MNAR is not assumed. Consult provenance or collect missingness context.

| Column | Role | Unit | Missing | Invalid numeric | Unique | Distribution-tail candidates (1.5×IQR) |
|---|---|---:|---:|---:|---:|---:|
| subject_id | identifier | not specified | 0 | 0 | 18 | — |
| group | categorical | not specified | 0 | 0 | 2 | — |
| response_time_ms | numeric | not specified | 0 | 0 | 18 | 0 |
| baseline_score | numeric | not specified | 0 | 0 | 18 | 0 |

Tail flags are not errors and were not silently removed. Full row IDs and robust modified-z flags are in `audit/row_quality_<dataset>.csv` and `result.json`.

### Descriptive statistics

| Variable | Unit | n | Mean | SD (sample) | 95% CI for mean | Median | Q1 | Q3 | Min | Max | Skewness |
|---|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|
| response_time_ms | not specified | 18 | 180.6 | 10.42 | 95% CI [175.4, 185.8] | 179.5 | 173.5 | 187.2 | 164 | 201 | 0.431 |
| baseline_score | not specified | 18 | 50.81 | 2.244 | 95% CI [49.7, 51.93] | 50.7 | 49.23 | 52.38 | 46.7 | 55 | 0.091 |

Quantiles use linear interpolation (Hyndman–Fan type 7). SD uses denominator n−1. Mean CIs use the Student-t distribution on the valid sample; they describe uncertainty in the mean, not a 95% range for individuals.

- **group** (categorical frequency, missing excluded from denominator n=18): control=9, intervention=9

### Inferential results

#### `group__response_time_ms__by__group` — response_time_ms by group

Unit: **not specified**. Rows in analysis view: 18; valid n used: **18**. Exclusions: {'group_missing_rows': 0, 'outcome_missing_rows': 0, 'outcome_invalid_numeric_rows': 0, 'outcome_missing_within_valid_groups': 0}.

| Group | n | Mean | SD | Median | Q1 | Q3 | Mean 95% CI |
|---|---:|---:|---:|---:|---:|---:|---|
| control | 9 | 188.1 | 8.462 | 188 | 182 | 195 | 95% CI [181.6, 194.6] |
| intervention | 9 | 173.1 | 5.689 | 173 | 169 | 177 | 95% CI [168.7, 177.5] |

**Interpretation:** Student independent-samples t-test (pooled variance) gave t(16)=4.413, p=0.000435151. Estimated mean difference (control minus intervention) = 15, 95% CI [7.795, 22.21]. Standardized effect: Hedges' g (small-sample bias corrected) = 1.981, 95% CI [0.8495, 3.075] (large by conventional heuristic only); direction is group 1 minus group 2. At the prespecified two-sided alpha=0.05, reject the null hypothesis. The mean-difference interval concerns the average effect, not individual values. Practical importance requires a domain threshold.

**Method-selection rule:** No material non-normality was detected under the sample-size/skew rule and equal variances were not rejected; pooled-variance t selected.

**Primary result:** Student independent-samples t-test (pooled variance); statistic t = 4.413; df = 16; two-sided p = **0.000435151**.
- mean_difference: 15 ; 95% CI [7.795, 22.21].
- Effect size: Cohen's d (pooled SD) = 2.08, 95% CI [0.892, 3.228] (large by conventional heuristic only). CI method: noncentral-t inversion.
- Effect size: Hedges' g (small-sample bias corrected) = 1.981, 95% CI [0.8495, 3.075] (large by conventional heuristic only). CI method: noncentral-t inversion followed by fixed Hedges J.
- Multiplicity across 2 auto-screened outcomes: Holm p = 0.000870303; BH q = 0.000870303.

**Assumption diagnostics:**
- Normality group_1: Shapiro-Wilk statistic=0.9726, p=0.916295 (not_rejected); skew=0.1024.
- Normality group_2: Shapiro-Wilk statistic=0.9722, p=0.912512 (not_rejected); skew=-0.07448.
- Levene-Brown-Forsythe (median centered): statistic=1.534, p=0.233372 (no_evidence_of_variance_difference). Fligner-Killeen p=0.183541.
- Independence: Not testable from the table; requires the study design/provenance. Do not assume independent observations for paired, repeated, clustered or longitudinal data.
**Sensitivity analyses (not selected by p-value):**
- Welch independent-samples t-test (unequal variances): statistic=4.413, df=14.004256489409565, p=0.000589232.
- Mann-Whitney U two-sided rank test: statistic=76, df=None, p=0.00199769.

**Figure guidance:** Boxplots with jittered individual observations for a small number of independent groups; show n per group and do not imply a causal ordering.

#### `group__baseline_score__by__group` — baseline_score by group

Unit: **not specified**. Rows in analysis view: 18; valid n used: **18**. Exclusions: {'group_missing_rows': 0, 'outcome_missing_rows': 0, 'outcome_invalid_numeric_rows': 0, 'outcome_missing_within_valid_groups': 0}.

| Group | n | Mean | SD | Median | Q1 | Q3 | Mean 95% CI |
|---|---:|---:|---:|---:|---:|---:|---|
| control | 9 | 51.62 | 2.29 | 51.5 | 50.2 | 53.1 | 95% CI [49.86, 53.38] |
| intervention | 9 | 50 | 1.994 | 50.1 | 48.9 | 51 | 95% CI [48.47, 51.53] |

**Interpretation:** Student independent-samples t-test (pooled variance) gave t(16)=1.603, p=0.128583. Estimated mean difference (control minus intervention) = 1.622, 95% CI [-0.5237, 3.768]. Standardized effect: Hedges' g (small-sample bias corrected) = 0.7195, 95% CI [-0.2049, 1.623] (large by conventional heuristic only); direction is group 1 minus group 2. At the prespecified two-sided alpha=0.05, do not reject the null hypothesis; this is not evidence that groups are equivalent. The mean-difference interval concerns the average effect, not individual values. Practical importance requires a domain threshold.

**Method-selection rule:** No material non-normality was detected under the sample-size/skew rule and equal variances were not rejected; pooled-variance t selected.

**Primary result:** Student independent-samples t-test (pooled variance); statistic t = 1.603; df = 16; two-sided p = **0.128583**.
- mean_difference: 1.622 ; 95% CI [-0.5237, 3.768].
- Effect size: Cohen's d (pooled SD) = 0.7555, 95% CI [-0.2151, 1.704] (large by conventional heuristic only). CI method: noncentral-t inversion.
- Effect size: Hedges' g (small-sample bias corrected) = 0.7195, 95% CI [-0.2049, 1.623] (large by conventional heuristic only). CI method: noncentral-t inversion followed by fixed Hedges J.
- Multiplicity across 2 auto-screened outcomes: Holm p = 0.128583; BH q = 0.128583.

**Assumption diagnostics:**
- Normality group_1: Shapiro-Wilk statistic=0.9879, p=0.992467 (not_rejected); skew=-0.1092.
- Normality group_2: Shapiro-Wilk statistic=0.9811, p=0.969839 (not_rejected); skew=-0.01945.
- Levene-Brown-Forsythe (median centered): statistic=0.1813, p=0.675939 (no_evidence_of_variance_difference). Fligner-Killeen p=0.532914.
- Independence: Not testable from the table; requires the study design/provenance. Do not assume independent observations for paired, repeated, clustered or longitudinal data.
**Sensitivity analyses (not selected by p-value):**
- Welch independent-samples t-test (unequal variances): statistic=1.603, df=15.703605918059598, p=0.128948.
- Mann-Whitney U two-sided rank test: statistic=57, df=None, p=0.157704.

**Figure guidance:** Boxplots with jittered individual observations for a small number of independent groups; show n per group and do not imply a causal ordering.

#### `auto_ols__response_time_ms` — adjusted linear model for response_time_ms

Complete n=18; R²=0.7904, adjusted R²=0.7773, overall F(1,16)=60.33, p=8.114e-07; residual SE=4.915.

| Term | Estimate (target units per predictor unit) | SE | t | p | 95% CI | BH q (slopes) |
|---|---:|---:|---:|---:|---|---:|
| intercept | -29.0467 | 27.02 | -1.075 | 0.298261 | 95% CI [-86.3198, 28.2263] | undefined |
| baseline_score | 4.12622 | 0.5312 | 7.767 | 8.114e-07 | 95% CI [3.00008, 5.25236] | 8.114e-07 |

Residual Shapiro-Wilk p=0.212858; Breusch-Pagan p=0.522078; max VIF=1.


**Interpretation:** OLS on 18 complete rows explains R^2=0.7904 (adjusted R^2=0.7773); overall F p=8.114e-07. Each slope is the adjusted mean difference in the target per one-unit increase in that predictor, holding the other listed predictors fixed, with a conventional OLS confidence interval. This is observational conditional association, not a causal effect. Review VIF, residual plots, influence diagnostics and missingness before substantive interpretation.

### Exploratory correlation screen

All pairs are in `result.json`; the table shows up to 15 with the smallest BH q-values. These are exploratory and unadjusted causal claims are never warranted.

| Pair | n | Pearson r (95% CI), p | Spearman rho, p | BH q (primary) |
|---|---:|---|---|---:|
| response_time_ms × baseline_score | 18 | 0.889 (95% CI [0.7217, 0.9582]), p=8.114e-07 | 0.872, p=2.402e-06 | 8.114e-07 |

## Limitations and items requiring human confirmation

- ds_example_study_d161728f: one or more numeric column units are not specified in supplied metadata; no unit was guessed.
- Independence of observations and validity of any pairing cannot be proven from the table; confirm the study design and data provenance.
- Conventional effect-size magnitude labels are heuristics, not thresholds for real-world importance.
- Exploratory auto screens are not confirmatory hypotheses and require independent validation; multiple-testing adjustments are recorded where a family was defined.
- No causal conclusion follows from observational associations or group differences.
- Independence, pairing validity, data provenance, variable definitions and units cannot be established by the numbers alone. Confirm them against the input task and data dictionary.
- A non-significant test is not evidence of equivalence; a significant test is not proof of a material or causal effect. Confidence intervals describe uncertainty of the stated estimand under assumptions.
- Outliers were flagged, not automatically classified as errors. Tail observations may be genuine and can carry scientific information.

## Reproducibility

- Re-run the same command with `--seed 20250308 --bootstrap 1500` on the same unmodified input. Exact tests are deterministic; bootstrap intervals use fixed seeds and stratified resampling. Environment and package versions are recorded in `result.json` under `environment`.
- Evidence artifacts: `result.json` (machine-readable values), `cleaned*.csv` (canonicalized view; original rows in raw snapshots), `audit/row_quality_*.csv` (row flags), `run.log` (execution record).
