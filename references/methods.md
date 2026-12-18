# StatAudit methods and interpretation reference

This document describes what version 1.0.0 computes. The engine is deliberately small and auditable; it is not a substitute for a pre-specified complex design.

## 1. Dependencies and environment

Required: Python ≥3.10, NumPy, SciPy. Optional: matplotlib (PNG/SVG descriptive figures), pandas+openpyxl (XLSX reading). No network, R, database server, or shell-outs are needed. `statsmodels` is used only in the developer cross-check suite, not at runtime. See `requirements.txt` for the locally validated versions. Exact versions actually present in a run are stored in `result.json.environment`.

## 2. Ingest, types, units and exclusions

- Delimited text is decoded UTF-8 (with/without BOM), cp1252 or Latin-1. A strict CSV sniffer chooses comma, tab, semicolon or pipe. JSON/JSONL, inline rows and SQLite tables are converted to an internal raw table with stable `_row_id` values (`r00001`, ...; inline `i1_r...`; query `q_r...`). Blank lines and ragged rows are not invented; normalization/ragged counts are recorded where applicable.
- Missing tokens (case-insensitive): blank, `NA`, `N/A`, `NaN`, `null`, `none`, `missing`, `?`, `.`, `not available`. These are missing, never zero. Non-finite numeric strings are rejected as numeric. A numeric-looking column with ≥80% valid numeric non-missing values and at least four non-missing values has role `numeric`; remaining non-missing entries are `n_invalid_numeric` and excluded from numeric calculations with row IDs retained. This threshold prevents mostly-text columns from being coerced, but every invalid entry is still counted and visible.
- A column named like a known category (`class`, `cultivar`, `species`, `group`, `treatment`, etc.) whose values are integers with ≤12 distinct observed levels is treated as categorical. Names matching id/uuid/row id are identifiers. Other low-cardinality fields are categorical; high-cardinality strings are text. A date-looking field is recognized as datetime. Role inference is visible in `schema` and can be overridden only by an explicit, documented transformation; memory of a named dataset is not evidence.
- Units are copied only from manifest metadata such as `unit`, `units`, `column_units`, or records with `name`/`unit`. Otherwise the unit is `not specified`. The engine never guesses mg versus μg from magnitude. Raw-unit differences across different/unresolved units are flagged; paired tests with unequal/unresolved units are not interpreted as meaningful raw changes.
- Numeric strings may contain sign, decimal point, scientific notation, or correctly grouped thousands commas. Units embedded in text (e.g. `12 mg`) are not silently stripped. Normalizing a numeric string to canonical numeric form changes representation only; raw snapshots and source hashes remain.

## 3. Data-quality ledger

### Missing and invalid values

For each column, `n_missing`, percent, examples of row IDs; for numeric columns, invalid count and first invalid row IDs. The row-quality CSV stores complete row flags. Analyses use available valid values for the variables needed by that analysis and report `n_used` plus exclusions. Missingness mechanisms (MCAR/MAR/MNAR) cannot be identified from observed values alone; no imputation is performed. Complete-pair correlation/regression/paired analyses exclude rows lacking any required field and disclose the count. With high missingness or putatively non-ignorable mechanisms, a complete-case result may not generalize; a proper sensitivity/imputation model is outside the built-in engine.

### Exact duplicate records

Equality is over normalized text across **all** original columns. The engine reports duplicate groups and extra rows, marking each member. Default `retain` keeps them because identical measurements can be distinct genuine observations. If the task or validated key provenance establishes data-entry duplication, set `cleaning.duplicate_policy="drop_exact"` (or a per-dataset override): first occurrence retained, later occurrences removed, removed IDs and counts written to `cleaning_ledger`. The raw audit still describes the original table. Never call near-duplicates exact duplicates without a key/threshold rule; such a rule is not implemented automatically.

### Outliers / distribution tails

For each numeric column with valid values, linear type-7 quartiles Q1/Q3/IQR give Tukey fences Q1−1.5·IQR/Q3+1.5·IQR and outer fences at 3·IQR. Modified z uses `0.6744897501960817*(x−median)/MAD`, MAD=median(|x−median|), flagging |z|>3.5 when MAD>0. Counts and row IDs are reported. These are **distribution-tail candidates**, not proof of measurement error. Zero IQR can make any differing value lie outside Tukey fences; inspect the warnings/data. No candidate is removed automatically. Sensitivity methods (rank tests, robust summaries, alternative variance procedures, OLS residual diagnostics) help judge dependence on tails. Automatic exclusion is deliberately unsupported: it would silence potentially real extreme science.

## 4. Descriptive statistics and intervals

- n valid; arithmetic mean; sample SD with n−1; SEM=SD/√n; minimum, Q1, median, Q3, maximum, IQR, range using linear type-7 quantiles (NumPy default).
- Adjusted Fisher–Pearson sample skewness (bias=False) and excess kurtosis for n≥3/n≥4. MAD raw and scaled by 1.4826 for normal consistency. CV=SD/|mean| when mean≠0; it is not meaningful on interval/ratio-invalid scales or near zero and is auxiliary only.
- Two-sided `100(1−α)%` mean CI: mean ± t₁₋α/₂,n₋₁·SD/√n. For n=1 or zero SD it is reported as unavailable/zero-width with a degeneracy label. This is uncertainty of the population mean, not a prediction/individual reference interval.
- Categorical summaries: level counts and percent among non-missing values; missing excluded from denominator and shown separately.

## 5. Assumption diagnostics and automatic selection

All tests are two-sided at the requested α (default 0.05). `method: auto` follows the rules below **before inspecting significance**. Independence is never tested by these diagnostics; it must come from design/provenance. For paired/repeated/clustered/longitudinal data, do not use independent-group paths merely because a group column exists.

### Normality

Per relevant group or paired-difference vector: Shapiro–Wilk for 3≤n≤5000; D'Agostino K² for n>5000; n<3 or constant data are not testable. “Material non-normality” is (a) Shapiro/D'Agostino p<α in a group with n<30, or (b) absolute sample skewness >1.5. Otherwise normal-theory inference may be used with the large-sample/symmetry rationale stated; a significant normality test alone in a large approximately symmetric group is displayed but does not force a rank test. This is a transparent heuristic, not a theorem; inspect figures/tails and the alternative result. Normality tests have low power in tiny samples and excessive power in huge samples.

### Variance

Levene–Brown–Forsythe median-centered test primary; mean-centered Levene, Fligner–Killeen and group SDs also available. Equality decision uses median-centered p≥α. This does not prove equal variance, only fails to detect a difference.

### Two independent groups (k=2)

1. Material non-normality → Mann–Whitney U (auto SciPy exact/asymptotic handling). Otherwise, if both groups constant → no inferential p/effect. Otherwise Levene p<α → Welch t; else pooled Student t.
2. Always compute the applicable Student, Welch and Mann–Whitney results when defined; non-primary tests appear under `sensitivity`. The primary procedure is not changed after seeing its p-value.

- **Student pooled t:** t=(x̄₁−x̄₂)/[s_p√(1/n₁+1/n₂)], df=n₁+n₂−2; raw difference CI uses pooled SE. Requires independent groups, approximately normal sampling means and equal variance under the chosen workflow.
- **Welch t:** same numerator, SE=√(s₁²/n₁+s₂²/n₂), Welch–Satterthwaite df. Raw CI uses t critical with Welch df. Robust when variances are unequal; large-sample normal-theory properties require finite variance/appropriate design.
- **Cohen d (pooled SD):** difference divided by `sqrt(((n1−1)s1²+(n2−1)s2²)/(n1+n2−2))`. **Hedges g:** J·d, J=1−3/(4(N−2)−1), reducing small-sample bias. Direction is group 1 minus group 2 as listed in `groups` (numeric-coded group labels sorted numerically, otherwise lexicographically). Student intervals invert the noncentral t distribution for d and scale by J. Welch intervals are stratified percentile bootstrap over observations (fixed seed); d limits are the g limits divided by observed J. No universal “small/medium/large” boundary replaces domain judgment.
- **Mann–Whitney U:** tests stochastic ordering/equal distributions under broader exchangeability; U is for first listed group. Rank-biserial correlation r_rb=2U/(n₁n₂)−1 (positive: first tends larger); percentile bootstrap CI resamples observations within each group. Hodges–Lehmann shift = median of all n₁n₂ differences xᵢ−yⱼ; its tie-aware asymptotic order-statistic interval uses Var(U)=n1n2/12·[(N+1)−Σ(t³−t)/(N(N−1))]. Probability of superiority=U/(n₁n₂)=P(X>Y)+0.5P(tie). A significant rank test does not by itself establish a median difference unless shapes are sufficiently similar; it may reflect distribution shape/spread.

### k≥3 independent groups

1. Material non-normality in any group (same rule) → Kruskal–Wallis. All groups constant → no omnibus inference. Otherwise Levene p<α → Welch ANOVA; else classical one-way ANOVA.
2. Other omnibus procedures are disclosed as sensitivity. Post-hoc family is fixed by the primary procedure.

- **Classical ANOVA:** SS_between=Σnᵢ(x̄ᵢ−x̄)², SS_within=ΣΣ(xᵢⱼ−x̄ᵢ)², df=(k−1,N−k), F=MSb/MSw. **Eta squared η²=SSb/SSt** (sample variance accounted for, biased upward); **omega squared ω²=(SSb−dfb·MSw)/(SSt+MSw)** (less biased, may be slightly negative). Their percentile intervals resample observations within each original group with fixed seed.
- **Welch ANOVA:** wᵢ=nᵢ/sᵢ², W=Σwᵢ, weighted mean m̃=Σwᵢx̄ᵢ/W, A=Σwᵢ(x̄ᵢ−m̃)²/(k−1), B=1+[2(k−2)/(k²−1)]Σ[(1−wᵢ/W)²/(nᵢ−1)], F=A/B, df₂=(k²−1)/[3Σ((1−wᵢ/W)²/(nᵢ−1))], df₁=k−1. Requires positive variances in each group; if undefined another valid primary must be selected explicitly or degenerate status reported. η²/ω² attached to Welch are labeled classical descriptive variance indices, not Welch-adjusted effect definitions.
- **Tukey HSD** after classical ANOVA: studentized-range q for each pair using MSw and dfw, simultaneous intervals, adjusted p directly from the studentized range. Controls family-wise error for all pairwise mean contrasts under assumptions.
- **Games–Howell** after Welch ANOVA: pair difference with SE=√(sᵢ²/nᵢ+sⱼ²/nⱼ), q=|diff|/(SE/√2), df Welch–Satterthwaite per pair, studentized-range p/interval with k groups. Handles unequal variances; planned contrasts beyond all pairwise need a separate multiplicity plan.
- **Kruskal–Wallis H** with SciPy tie correction, df=k−1. **Rank epsilon squared ε²_R=H/(N−1)** (percentile within-group bootstrap interval); adjusted variant (H−k+1)/(N−k) also shown. Post-hoc **Dunn**: mean ranks R̄ᵢ with tie-corrected variance `[N(N+1)/12−Σ(t³−t)/(12(N−1))](1/nᵢ+1/nⱼ)`; z=(R̄ᵢ−R̄ⱼ)/SE; two-sided normal p adjusted by Holm over all pairwise contrasts. Pair effect shown is rank-biserial; direction positive means first tends larger. Rank omnibus rejects exchangeability/equal distribution broadly, not automatically equal medians.
- **Holm:** sort m valid p ascending, p_(k) multiplied by m−k+1 with monotone running maximum capped at 1; controls FWER under arbitrary dependence. **Benjamini–Hochberg:** step-up adjusted p with monotone cap, controls FDR under independence/positive-dependence assumptions. Auto screens also report both an across-outcome Holm/BH family per grouping and a BH/Holm family across all numeric pairs; these screens are exploratory, not a license for data-dredged confirmation.

## 6. Paired measurements

Input is two numeric columns already aligned as real pairs. Valid complete pairs only; row pairing by position must be justified by data dictionary/provenance. If units differ/unresolved, a warning is recorded; raw difference transformation is not invented. Difference D=first−second. Normality/skew of D apply the same rule; otherwise degenerate zero differences yield no test.

- **Paired t:** t=mean(D)/(SD(D)/√n), df=n−1; paired-t interval for mean D. **Cohen d_z=mean(D)/SD(D)** with noncentral-t CI. Standardized by SD of differences, not pooled between-person SD; not interchangeable with independent d or repeated-measures d_av.
- **Wilcoxon signed-rank:** two-sided, zero differences discarded per `zero_method="wilcox"`, SciPy exact/asymptotic. Matched-pairs rank-biserial=(W₊−W₋)/(W₊+W₋), range [−1,1]; percentile bootstrap over resampled pairs. Test assumes symmetric differences under the null for a pure location-shift reading; it is not merely a median test. Descriptive median difference is reported without a distribution-free CI here; do not invent one.

## 7. Correlation and contingency association

### Numeric–numeric

Pairwise complete valid rows, n≥3, both variables nonconstant. Pearson r estimates linear association; its two-sided p uses t(r√(n−2)/√(1−r²), n−2); Fisher z interval `tanh(atanh(r) ± zcrit/√(n−3))` for n>3 (boundary handled). Spearman ρ is Pearson correlation of average ranks; SciPy two-sided p; percentile paired-row bootstrap CI when selected. Auto chooses Spearman if either variable is materially non-normal by the stated rule (small-n significant normality or |skew|>1.5), otherwise Pearson. Both coefficients and p-values always stored; each is adjusted across all auto pairs by BH. Pearson r is not robust to outliers, not bounded to a slope, and cannot establish linearity, causation, reliability, or agreement; Spearman measures monotone association. A scatterplot is advised before substantive interpretation.

### Categorical × categorical

Joint non-missing rows form an r×c count table; row/column margin totals are not imputed. Pearson χ² without Yates correction, df=(r−1)(c−1). **Cramér V=√[χ²/(n·min(r−1,c−1))]** with joint-row percentile bootstrap CI. Small-cell rule: any expected<1 or >20% expected<5 triggers warning; a 2×2 table then reports two-sided Fisher exact p as primary and conditional odds ratio `(cell11·cell22)/(cell12·cell21)` (may be 0/infinite; no fabricated Haldane CI). Larger sparse tables keep χ² p with a visible reliability warning; exact or permutation methods should be used if required. Association is not causation; paired/ordered categories require methods not supplied here. Marginal percentages in descriptive frequencies exclude missing per variable; a contingency test uses complete pairs and reports its own n.

## 8. Exploratory ordinary least squares (OLS)

Plan `ols` supplies a numeric target and numeric predictors; auto runs it only for a target-like name (`target`, `outcome`, `response`, `dependent`, `strength`, `compressive`, `price`, `mpg`, `salary`, `sales`, `profit`, `yield`) not class/group-like. Complete rows are required across target and all predictors; exclusions by column are recorded. Model y=β₀+Σβⱼxⱼ+ε with intercept fitted by least squares. Rank deficiency/constant predictor/n too small returns `insufficient_evidence`, not a fake model. Coefficients use original units, SE from σ̂²(XᵀX)⁻¹, t with n−p df, conventional t intervals/p. Slopes additionally get BH q-values across listed predictors. R², adjusted R², overall F with df_model=p−1 and df_residual=n−p. Residual: Shapiro–Wilk; Breusch–Pagan LM=n·R² from squaring residuals regressed on original design, χ² df=p−1; VIF from each predictor regressed on other predictors (`1/(1−R²ⱼ)`, 1 for one predictor); standardized-predictor condition number. Warnings for VIF>10, condition number>30, heteroscedasticity, non-normal residuals are guidance, not automated model repairs. OLS assumptions also include independent errors, correct mean specification/linearity, no omitted-variable bias, no influential errors; diagnostics cannot prove causality or fix confounding. Multicollinearity makes individual coefficients/p-values unstable—do not drop terms just to chase significance. This is not regularized prediction, logistic regression, survival, mixed-effects, or causal inference. Additional planned tests are not adjusted by this OLS coefficient family unless explicitly specified in the analysis report.

## 9. Uncertainty, multiplicity and reporting limits

- All random resampling is NumPy PCG64 via `default_rng` with an explicitly recorded integer seed; semantic seeds are SHA-256-derived and process-independent. Default bootstrap attempts 1500 replicates (some rank correlation/pivot paths cap lower for responsiveness; reported method includes actual finite resamples). Percentile interval: α/2 and 1−α/2 empirical quantiles. It is not a Bayesian posterior or a guarantee of exact nominal coverage in tiny/heavy-tailed samples. Degenerate resamples (<80% finite or <20) yield CI unavailable rather than fabricated bounds.
- Raw p-values are saved at double precision and shown with controlled formatting. Extremely tiny underflow may display `<1e-300`; zero-width/degenerate intervals are labeled. JSON never emits NaN/Infinity; unavailable numeric results are null with reason/status.
- Confirmatory primary tests retain raw p and effect CI; post-hoc adjusted p follows the stated family. Auto screen records multiplicity but remains exploratory. Reporting both sensitivity methods is transparency, not selecting whichever agrees with the preferred story.
- Unit-less standardized effects are not percentage changes or raw-unit effects. Absolute value thresholds (0.1/0.3/0.5/0.8 for d/g/ρ type and 0.01/0.06/0.14 for variance-accounted-for type) are conventional heuristics marked as such; Cramér V thresholds depend on df and no heuristic is emitted for it.
- Practical significance needs domain cutoffs/cost context; causality needs design/identification assumptions; generalizability needs sampling-frame evidence. None is supplied by p-values.
