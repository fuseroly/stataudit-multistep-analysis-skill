"""StatAudit core: conservative data audit and assumption-aware inference.

This module deliberately keeps estimation and hypothesis testing separate.
It never deletes an observation silently: every change to an analysis view is
returned in a ledger, while original values remain in the caller's table.

Requires Python >= 3.10, NumPy and SciPy.
"""
from __future__ import annotations

import hashlib
import itertools
import math
import re
import warnings
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Callable, Iterable, Optional, Sequence

import numpy as np
from scipy import optimize, stats

VERSION = "1.0.0"
DEFAULT_SEED = 20250308
DEFAULT_B = 1500

MISSING_TOKENS = {
    "", "na", "n/a", "nan", "null", "none", "missing", "?", ".", "not available",
}
UNIT_OR_MISSING_WORDS = {"na", "n/a", "nan", "null", "none", "missing"}
NUMBER_RE = re.compile(
    r"^[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$"
)
DATE_RE = re.compile(
    r"^\d{4}[-/]\d{1,2}[-/]\d{1,2}(?:[T ]\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?$"
)


def finite_number(x: Any) -> Optional[float]:
    """Return a JSON-safe finite float, or None."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def safe_float_list(x: Any) -> Optional[list[float]]:
    if x is None:
        return None
    try:
        vals = [finite_number(v) for v in np.asarray(x, dtype=float).reshape(-1)]
    except Exception:
        return None
    return None if any(v is None for v in vals) else vals  # type: ignore[return-value]


def as_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, bytes):
        return v.hex()
    return str(v).strip()


def is_missing(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, float) and not math.isfinite(v):
        return True
    return as_text(v).lower() in MISSING_TOKENS


def parse_number(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float, np.integer, np.floating)):
        f = float(v)
        return f if math.isfinite(f) else None
    s = as_text(v).replace("\u2212", "-").replace("\u00a0", " ")
    if s.lower() in MISSING_TOKENS or not NUMBER_RE.fullmatch(s):
        return None
    try:
        f = float(s.replace(",", ""))
    except ValueError:
        return None
    return f if math.isfinite(f) else None


def looks_like_date(v: Any) -> bool:
    s = as_text(v)
    if not DATE_RE.fullmatch(s):
        return False
    try:
        datetime.fromisoformat(s.replace("Z", "+00:00").replace("/", "-"))
        return True
    except ValueError:
        return False


def stable_seed(*parts: Any, base: int = DEFAULT_SEED) -> int:
    """Process-independent seed derived from semantic labels."""
    h = hashlib.sha256(("|".join(as_text(p) for p in parts)).encode("utf-8")).digest()
    return int(base + int.from_bytes(h[:4], "big") % 1_000_000)


def slug(text: str, maxlen: int = 48) -> str:
    s = re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_")
    return (s or "item")[:maxlen]


def ordered_levels(values: Iterable[Any]) -> list[str]:
    levels = sorted({as_text(v) for v in values if not is_missing(v)})
    try:
        return sorted(levels, key=lambda z: (float(z.replace(",", "")), z))
    except ValueError:
        return levels


def numeric_column(table: dict, column: str) -> tuple[np.ndarray, list[Any], dict]:
    """Valid numeric values with original row ids and an exclusion ledger."""
    vals: list[float] = []
    ids: list[Any] = []
    n_missing = n_invalid = 0
    for row in table["rows"]:
        raw = row.get(column)
        if is_missing(raw):
            n_missing += 1
            continue
        num = parse_number(raw)
        if num is None:
            n_invalid += 1
            continue
        vals.append(num)
        ids.append(row.get("_row_id"))
    return np.asarray(vals, dtype=float), ids, {
        "n_total": len(table["rows"]),
        "n_valid_numeric": len(vals),
        "n_missing": n_missing,
        "n_invalid_numeric": n_invalid,
    }


ID_NAME_RE = re.compile(r"(?:^|_)(?:id|uuid|rowid|row_id|serial|sample_id|index)(?:$|_)")
CATEGORY_HINTS = re.compile(
    r"(?:^|_)(?:class|cultivar|species|variety|group|category|label|sex|gender|"
    r"treatment|site|batch|arm|cluster|grade|stage|cohort)(?:$|_)"
)


def infer_schema(table: dict, units: Optional[dict[str, str]] = None) -> list[dict]:
    units = units or {}
    rows = table["rows"]
    n_total = len(rows)
    schema: list[dict] = []
    for col in table["columns"]:
        raw_vals = [r.get(col) for r in rows]
        nonmissing = [v for v in raw_vals if not is_missing(v)]
        nm = len(nonmissing)
        numeric_vals = [parse_number(v) for v in nonmissing]
        nv = sum(v is not None for v in numeric_vals)
        invalid_examples: list[str] = []
        for v in nonmissing:
            if parse_number(v) is None and as_text(v) not in invalid_examples:
                invalid_examples.append(as_text(v))
            if len(invalid_examples) >= 5:
                break
        unique_nonmissing = len({as_text(v) for v in nonmissing})
        norm = re.sub(r"[^a-z0-9]+", "_", col.lower()).strip("_")
        if nm == 0:
            role = "empty"
        elif ID_NAME_RE.search(norm) or norm.startswith("unnamed") and unique_nonmissing == nm:
            role = "identifier"
        elif nm >= 4 and nv / nm >= 0.80:
            if (
                nv == nm
                and unique_nonmissing <= 12
                and all(float(v).is_integer() for v in numeric_vals if v is not None)
                and CATEGORY_HINTS.search(norm)
            ):
                role = "categorical"
            else:
                role = "numeric"
        elif nm >= 3 and sum(looks_like_date(v) for v in nonmissing) / nm >= 0.9:
            role = "datetime"
        elif unique_nonmissing <= max(20, int(0.5 * nm)):
            role = "categorical"
        else:
            role = "text"
        missing_ids = [
            r.get("_row_id") for r in rows if is_missing(r.get(col))
        ]
        schema.append({
            "name": col,
            "role": role,
            "unit": units.get(col) or units.get(col.strip()) or "not specified",
            "n_total": n_total,
            "n_missing": len(missing_ids),
            "missing_pct": round(100.0 * len(missing_ids) / n_total, 6) if n_total else 0.0,
            "n_nonmissing": nm,
            "n_numeric_valid": nv,
            "n_numeric_invalid": nm - nv if role == "numeric" else 0,
            "unique_nonmissing": unique_nonmissing,
            "invalid_numeric_examples": invalid_examples if role == "numeric" else [],
            "missing_row_ids_first20": missing_ids[:20],
        })
    return schema


def quantiles_tukey_1_5(vals: np.ndarray) -> dict:
    a = np.asarray(vals, dtype=float)
    q1, med, q3 = np.quantile(a, [0.25, 0.5, 0.75], method="linear")
    iqr = float(q3 - q1)
    lo, hi = float(q1 - 1.5 * iqr), float(q3 + 1.5 * iqr)
    elo, ehi = float(q1 - 3.0 * iqr), float(q3 + 3.0 * iqr)
    return {
        "q1": float(q1), "median_audit": float(med), "q3": float(q3), "iqr": iqr,
        "lower_fence_1_5": lo, "upper_fence_1_5": hi,
        "lower_fence_3": elo, "upper_fence_3": ehi,
    }


def skewness(vals: np.ndarray) -> Optional[float]:
    if len(vals) < 3 or float(np.ptp(vals)) == 0:
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return finite_number(stats.skew(vals, bias=False, nan_policy="omit"))


def kurtosis_excess(vals: np.ndarray) -> Optional[float]:
    if len(vals) < 4 or float(np.ptp(vals)) == 0:
        return None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        return finite_number(stats.kurtosis(vals, fisher=True, bias=False, nan_policy="omit"))


def describe_values(vals: Sequence[float] | np.ndarray, alpha: float = 0.05) -> dict:
    a = np.asarray(vals, dtype=float)
    a = a[np.isfinite(a)]
    n = int(len(a))
    out: dict[str, Any] = {"n": n}
    if n == 0:
        return out | {"status": "no_valid_values"}
    q = np.quantile(a, [0.25, 0.5, 0.75], method="linear")
    mean = float(np.mean(a))
    sd = float(np.std(a, ddof=1)) if n >= 2 else None
    out.update({
        "sum": float(np.sum(a)), "mean": mean, "sd_sample": sd,
        "sem": sd / math.sqrt(n) if sd is not None else None,
        "min": float(np.min(a)), "q1": float(q[0]), "median": float(q[1]),
        "q3": float(q[2]), "max": float(np.max(a)),
        "iqr": float(q[2] - q[0]), "range": float(np.max(a) - np.min(a)),
        "skewness_sample": skewness(a), "excess_kurtosis_sample": kurtosis_excess(a),
        "mad_raw": float(np.median(np.abs(a - np.median(a)))),
        "mad_scaled_normal": float(1.4826 * np.median(np.abs(a - np.median(a)))),
    })
    if n >= 2 and sd is not None:
        if sd == 0:
            lo = hi = mean
            ci_method = "degenerate zero-width interval (all observed values equal)"
        else:
            crit = float(stats.t.ppf(1 - alpha / 2, n - 1))
            half = crit * sd / math.sqrt(n)
            lo, hi = mean - half, mean + half
            ci_method = "Student-t mean interval"
        out["mean_ci"] = {"level": 1 - alpha, "low": lo, "high": hi, "method": ci_method}
        out["cv"] = sd / abs(mean) if mean != 0 else None
    else:
        out["mean_ci"] = None
        out["cv"] = None
    return out


def normality_diagnostic(vals: Sequence[float] | np.ndarray, alpha: float = 0.05) -> dict:
    a = np.asarray(vals, dtype=float)
    n = len(a)
    skew = skewness(a)
    base: dict[str, Any] = {"n": n, "skewness_sample": skew, "excess_kurtosis_sample": kurtosis_excess(a)}
    if n < 3:
        return base | {"test": None, "status": "not_testable_n_lt_3", "p_value": None}
    if float(np.ptp(a)) == 0:
        return base | {"test": None, "status": "not_testable_constant", "p_value": None}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        if n <= 5000:
            test_name = "Shapiro-Wilk"
            res = stats.shapiro(a)
            stat, p = float(res.statistic), float(res.pvalue)
        else:
            test_name = "D'Agostino K-squared (n > 5000)"
            res = stats.normaltest(a)
            stat, p = float(res.statistic), float(res.pvalue)
    return base | {
        "test": test_name, "statistic": finite_number(stat), "p_value": finite_number(p),
        "alpha": alpha, "status": "reject_normality" if p < alpha else "not_rejected",
    }


def variance_diagnostics(groups: Sequence[np.ndarray], alpha: float = 0.05) -> dict:
    usable = [np.asarray(g, dtype=float) for g in groups if len(g) >= 2]
    out: dict[str, Any] = {"n_groups_tested": len(usable), "alpha": alpha}
    if len(usable) < 2:
        return out | {"status": "not_testable"}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        stat, p = stats.levene(*usable, center="median")
        out["levene_median"] = {
            "name": "Levene-Brown-Forsythe (median centered)", "statistic": float(stat),
            "p_value": finite_number(p), "status": "heterogeneity_detected" if p < alpha else "not_rejected",
        }
        stat2, p2 = stats.levene(*usable, center="mean")
        out["levene_mean"] = {"statistic": float(stat2), "p_value": finite_number(p2)}
        try:
            stat3, p3 = stats.fligner(*usable)
            out["fligner_killeen"] = {"statistic": float(stat3), "p_value": finite_number(p3)}
        except Exception as exc:
            out["fligner_killeen"] = {"error": type(exc).__name__ + ": " + str(exc)}
    out["decision"] = "unequal_variances" if p < alpha else "no_evidence_of_variance_difference"
    return out


def holm_adjust(pvals: Sequence[Optional[float]]) -> list[Optional[float]]:
    m = len(pvals)
    out: list[Optional[float]] = [None] * m
    valid = [(i, float(p)) for i, p in enumerate(pvals) if p is not None and math.isfinite(float(p))]
    if not valid:
        return out
    valid.sort(key=lambda z: z[1])
    m_valid = len(valid)
    running = 0.0
    for rank, (i, p) in enumerate(valid):
        adj = min(1.0, max(0.0, p) * (m_valid - rank))
        running = max(running, adj)
        out[i] = min(1.0, running)
    return out


def bh_adjust(pvals: Sequence[Optional[float]]) -> list[Optional[float]]:
    m = len(pvals)
    out: list[Optional[float]] = [None] * m
    valid = [(i, float(p)) for i, p in enumerate(pvals) if p is not None and math.isfinite(float(p))]
    if not valid:
        return out
    valid.sort(key=lambda z: z[1])
    m_valid = len(valid)
    running = 1.0
    for rank in range(m_valid - 1, -1, -1):
        i, p = valid[rank]
        val = min(1.0, max(0.0, p) * m_valid / (rank + 1))
        running = min(running, val)
        out[i] = min(1.0, running)
    return out


def effect_label(value: Optional[float], kind: str) -> Optional[str]:
    if value is None or not math.isfinite(value):
        return None
    a = abs(value)
    if kind in {"d", "g", "r", "rho", "rank_biserial", "dz"}:
        cuts = (0.1, 0.3, 0.5, 0.8)
        names = ("negligible", "small", "moderate", "large")
    elif kind in {"eta2", "epsilon2", "omega2"}:
        cuts = (0.01, 0.06, 0.14, 1.01)
        names = ("negligible", "small", "moderate", "large")
    else:
        return None
    for cut, name in zip(cuts, names):
        if a < cut:
            return name
    return names[-1]


def bootstrap_percentile(
    groups: Sequence[np.ndarray], statfn: Callable[..., Any], *, B: int = DEFAULT_B,
    alpha: float = 0.05, seed: int = DEFAULT_SEED,
) -> Optional[dict]:
    """Stratified nonparametric bootstrap; fixed seed and percentile interval."""
    arrs = [np.asarray(g, dtype=float) for g in groups]
    rng = np.random.default_rng(seed)
    values: list[np.ndarray] = []
    for _ in range(max(1, int(B))):
        sample = [g[rng.integers(0, len(g), size=len(g))] for g in arrs]
        try:
            val = statfn(*sample)
            v = np.atleast_1d(np.asarray(val, dtype=float))
            if np.all(np.isfinite(v)):
                values.append(v)
        except Exception:
            continue
    if len(values) < max(20, int(0.8 * B)):
        return None
    mat = np.vstack(values)
    q = np.quantile(mat, [alpha / 2, 1 - alpha / 2], axis=0, method="linear")
    return {
        "level": 1 - alpha, "low": q[0].tolist(), "high": q[1].tolist(),
        "method": f"stratified percentile bootstrap ({len(values)} finite resamples, seed={seed})",
        "requested_resamples": int(B), "finite_resamples": len(values),
    }


def hedge_g(x: np.ndarray, y: np.ndarray) -> Optional[float]:
    n1, n2 = len(x), len(y)
    if n1 < 2 or n2 < 2:
        return None
    df = n1 + n2 - 2
    sp2 = ((n1 - 1) * np.var(x, ddof=1) + (n2 - 1) * np.var(y, ddof=1)) / df
    if sp2 <= 0:
        return None
    d = (np.mean(x) - np.mean(y)) / math.sqrt(sp2)
    J = 1.0 - 3.0 / (4.0 * df - 1.0) if df > 1 else 1.0
    return float(J * d)


def rank_biserial(x: np.ndarray, y: np.ndarray) -> Optional[float]:
    if len(x) == 0 or len(y) == 0:
        return None
    try:
        u = float(stats.mannwhitneyu(x, y, alternative="two-sided").statistic)
        return float(2.0 * u / (len(x) * len(y)) - 1.0)
    except Exception:
        return None


def matched_rank_biserial(diff: np.ndarray) -> Optional[float]:
    nz = diff[diff != 0]
    if len(nz) == 0:
        return None
    ranks = stats.rankdata(np.abs(nz), method="average")
    wplus = float(np.sum(ranks[nz > 0]))
    wminus = float(np.sum(ranks[nz < 0]))
    total = wplus + wminus
    return (wplus - wminus) / total if total > 0 else None


def _nct_ci(t_obs: float, df: float, scale: float, alpha: float) -> Optional[tuple[float, float]]:
    """Invert the noncentral-t distribution for a standardized mean difference."""
    if not all(math.isfinite(x) for x in (t_obs, df, scale)) or df <= 0 or scale <= 0:
        return None
    def lower_eq(nc: float) -> float:
        return float(stats.nct.sf(t_obs, df, nc) - alpha / 2.0)
    def upper_eq(nc: float) -> float:
        return float(stats.nct.cdf(t_obs, df, nc) - alpha / 2.0)
    span = max(80.0, 8.0 * abs(t_obs) + 40.0)
    try:
        lo_nc = optimize.brentq(lower_eq, -span, span, xtol=1e-10, maxiter=200)
        hi_nc = optimize.brentq(upper_eq, -span, span, xtol=1e-10, maxiter=200)
        return float(lo_nc * scale), float(hi_nc * scale)
    except Exception:
        return None


def _effect(name: str, symbol: str, estimate: Optional[float], *, alpha: float,
            ci_low: Optional[float] = None, ci_high: Optional[float] = None,
            ci_method: Optional[str] = None, direction: Optional[str] = None,
            label_kind: Optional[str] = None) -> dict:
    out: dict[str, Any] = {
        "name": name, "symbol": symbol, "estimate": finite_number(estimate),
        "direction": direction, "ci": None,
    }
    if ci_low is not None and ci_high is not None and finite_number(ci_low) is not None and finite_number(ci_high) is not None:
        out["ci"] = {
            "level": 1 - alpha, "low": finite_number(ci_low), "high": finite_number(ci_high),
            "method": ci_method,
        }
    if label_kind:
        out["magnitude_heuristic"] = effect_label(estimate, label_kind)
    return out


def _tipped_bounds(m: int, cov: float, alpha: float = 0.05) -> Optional[tuple[int, int]]:
    """Distribution-free asymptotic order-statistic interval for Hodges-Lehmann."""
    if m <= 0 or cov <= 0:
        return None
    z = float(stats.norm.ppf(1 - alpha / 2))
    k = int(math.floor(m / 2.0 - z * math.sqrt(m * cov)))
    k = max(1, min(k, m // 2))
    return k - 1, m - k  # zero-based indices in sorted pairwise differences


def two_group_inference(
    x: np.ndarray, y: np.ndarray, *, alpha: float = 0.05, seed: int = DEFAULT_SEED,
    B: int = DEFAULT_B, requested: str = "auto",
) -> dict:
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    n1, n2 = len(x), len(y)
    if n1 < 2 or n2 < 2:
        return {"status": "insufficient_evidence", "reason": "Each group needs at least two valid observations for interval estimation and testing."}
    norm1 = normality_diagnostic(x, alpha)
    norm2 = normality_diagnostic(y, alpha)
    var_diag = variance_diagnostics([x, y], alpha)
    skew_max = max(abs(norm1.get("skewness_sample") or 0), abs(norm2.get("skewness_sample") or 0))
    small_nonnormal = any(
        len(g) < 30 and d.get("p_value") is not None and d["p_value"] < alpha
        for g, d in ((x, norm1), (y, norm2))
    )
    large_skew = skew_max > 1.5
    nonnormal_material = small_nonnormal or large_skew
    if requested != "auto":
        if requested not in {"student_t", "welch_t", "mann_whitney"}:
            return {"status": "insufficient_evidence", "reason": f"Unknown two-group method: {requested}"}
        primary_short = requested
        reason = "Method explicitly requested in the analysis plan."
    elif nonnormal_material:
        primary_short = "mann_whitney"
        reason = "Normality was rejected in a small group or skewness exceeded 1.5; rank-based test selected before looking at p-values."
    elif float(np.var(x)) == 0 and float(np.var(y)) == 0:
        primary_short = "zero_variance"
        reason = "Both groups are constant; no non-degenerate sampling distribution is available."
    elif var_diag.get("levene_median", {}).get("p_value") is not None and var_diag["levene_median"]["p_value"] < alpha:
        primary_short = "welch_t"
        reason = "Levene-Brown-Forsythe rejected equal variances; Welch's unequal-variance t test selected."
    else:
        primary_short = "student_t"
        reason = "No material non-normality was detected under the sample-size/skew rule and equal variances were not rejected; pooled-variance t selected."
    mean_diff = float(np.mean(x) - np.mean(y))
    v1, v2 = float(np.var(x, ddof=1)), float(np.var(y, ddof=1))
    tests: dict[str, dict] = {}
    if not (v1 == 0 and v2 == 0):
        # Pooled-variance (Student) test.
        N = n1 + n2
        df_s = N - 2
        sp2 = ((n1 - 1) * v1 + (n2 - 1) * v2) / df_s
        if sp2 > 0:
            se_s = math.sqrt(sp2 * (1 / n1 + 1 / n2))
            t_s = mean_diff / se_s
            crit_s = float(stats.t.ppf(1 - alpha / 2, df_s))
            d = mean_diff / math.sqrt(sp2)
            J = 1.0 - 3.0 / (4.0 * df_s - 1.0)
            g = J * d
            ci_d = _nct_ci(t_s, df_s, math.sqrt(1 / n1 + 1 / n2), alpha)
            tests["student_t"] = {
                "method": "Student independent-samples t-test (pooled variance)",
                "statistic_name": "t", "statistic": finite_number(t_s), "df": df_s,
                "p_value": finite_number(2 * stats.t.sf(abs(t_s), df_s)),
                "estimates": [{
                    "name": "mean_difference", "symbol": "x_bar_1 - x_bar_2", "estimate": mean_diff,
                    "ci": {"level": 1 - alpha, "low": mean_diff - crit_s * se_s, "high": mean_diff + crit_s * se_s,
                           "method": "pooled-variance Student-t interval"},
                }],
                "effect_sizes": [
                    _effect("Cohen's d (pooled SD)", "d", d, alpha=alpha,
                            ci_low=ci_d[0] if ci_d else None, ci_high=ci_d[1] if ci_d else None,
                            ci_method="noncentral-t inversion", direction="group 1 minus group 2", label_kind="d"),
                    _effect("Hedges' g (small-sample bias corrected)", "g", g, alpha=alpha,
                            ci_low=J * ci_d[0] if ci_d else None, ci_high=J * ci_d[1] if ci_d else None,
                            ci_method="noncentral-t inversion followed by fixed Hedges J", direction="group 1 minus group 2", label_kind="g"),
                ],
            }
        # Welch test.
        se_w2 = v1 / n1 + v2 / n2
        if se_w2 > 0:
            se_w = math.sqrt(se_w2)
            t_w = mean_diff / se_w
            df_den = se_w2 ** 2 / ((v1 / n1) ** 2 / (n1 - 1) + (v2 / n2) ** 2 / (n2 - 1))
            crit_w = float(stats.t.ppf(1 - alpha / 2, df_den))
            # Pooled-SD standardized effect is reported descriptively; bootstrap interval reflects unequal variances.
            sp2_descr = ((n1 - 1) * v1 + (n2 - 1) * v2) / (N - 2)
            d_w = mean_diff / math.sqrt(sp2_descr) if sp2_descr > 0 else None
            J_w = 1.0 - 3.0 / (4.0 * (N - 2) - 1.0)
            g_w = J_w * d_w if d_w is not None else None
            boot = bootstrap_percentile([x, y], hedge_g, B=B, alpha=alpha, seed=seed)
            bw_lo = bw_hi = None
            if boot is not None:
                bw_lo, bw_hi = float(boot["low"][0]), float(boot["high"][0])
            tests["welch_t"] = {
                "method": "Welch independent-samples t-test (unequal variances)",
                "statistic_name": "t", "statistic": finite_number(t_w), "df": finite_number(df_den),
                "p_value": finite_number(2 * stats.t.sf(abs(t_w), df_den)),
                "estimates": [{
                    "name": "mean_difference", "symbol": "x_bar_1 - x_bar_2", "estimate": mean_diff,
                    "ci": {"level": 1 - alpha, "low": mean_diff - crit_w * se_w, "high": mean_diff + crit_w * se_w,
                           "method": "Welch-Satterthwaite t interval"},
                }],
                "effect_sizes": [
                    _effect("Cohen's d (pooled SD; descriptive)", "d", d_w, alpha=alpha,
                            ci_low=bw_lo / J_w if (bw_lo is not None and J_w) else None,
                            ci_high=bw_hi / J_w if (bw_hi is not None and J_w) else None,
                            ci_method="stratified percentile bootstrap for Hedges g, scaled to d by observed J",
                            direction="group 1 minus group 2", label_kind="d"),
                    _effect("Hedges' g (bias corrected; Welch design)", "g", g_w, alpha=alpha,
                            ci_low=bw_lo, ci_high=bw_hi, ci_method=boot["method"] if boot else None,
                            direction="group 1 minus group 2", label_kind="g"),
                ],
            }
        # Rank-based test and rank-biserial effect.
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                mw = stats.mannwhitneyu(x, y, alternative="two-sided", method="auto")
            u = float(mw.statistic)
            rb = 2 * u / (n1 * n2) - 1
            boot_rb = bootstrap_percentile([x, y], rank_biserial, B=min(B, 1200), alpha=alpha, seed=seed + 1)
            ga = x[:, None] - y[None, :]
            ga = ga.reshape(-1)
            hl = float(np.median(ga))
            var_diag_rank = variance_diagnostics([x, y], alpha)
            # Exact tie-aware variance of the Mann-Whitney statistic.
            allv = np.concatenate([x, y])
            _, counts = np.unique(allv, return_counts=True)
            tie_term = float(np.sum(counts.astype(float) ** 3 - counts))
            var_u = n1 * n2 / 12.0 * ((n1 + n2 + 1) - tie_term / ((n1 + n2) * (n1 + n2 - 1))) if n1 + n2 > 1 else None
            ci_hl = None
            if var_u and var_u > 0:
                bounds = _tipped_bounds(len(ga), var_u / (n1 * n2), alpha)  # type: ignore[arg-type]
                if bounds:
                    ga_sorted = np.sort(ga)
                    ci_hl = [float(ga_sorted[bounds[0]]), float(ga_sorted[bounds[1]])]
            tests["mann_whitney"] = {
                "method": "Mann-Whitney U two-sided rank test",
                "statistic_name": "U (first group)", "statistic": finite_number(u),
                "p_value": finite_number(mw.pvalue),
                "estimates": [
                    {"name": "hodges_lehmann_location_shift", "symbol": "median(x_i - y_j)",
                     "estimate": finite_number(hl),
                     "ci": ({"level": 1 - alpha, "low": ci_hl[0], "high": ci_hl[1],
                             "method": "asymptotic tie-aware Mann-Whitney order-statistic interval"} if ci_hl else None)},
                    {"name": "probability_of_superiority", "symbol": "P(X>Y)+0.5P(X=Y)",
                     "estimate": finite_number(u / (n1 * n2)), "ci": None},
                ],
                "effect_sizes": [
                    _effect("Rank-biserial correlation", "r_rb", rb, alpha=alpha,
                            ci_low=boot_rb["low"][0] if boot_rb else None,
                            ci_high=boot_rb["high"][0] if boot_rb else None,
                            ci_method=boot_rb["method"] if boot_rb else None,
                            direction="positive means group 1 tends to be larger", label_kind="rank_biserial"),
                ],
            }
        except Exception as exc:
            tests["mann_whitney"] = {"status": "undefined", "reason": type(exc).__name__ + ": " + str(exc)}
    primary = {
        "student_t": tests.get("student_t"), "welch_t": tests.get("welch_t"),
        "mann_whitney": tests.get("mann_whitney"), "zero_variance": None,
    }.get(primary_short)
    if primary is None:
        if primary_short == "zero_variance":
            reason = "Both groups are constant. The observed difference is deterministic in these data, but sampling uncertainty and standardized effect are undefined."
        else:
            reason = "Selected test was undefined for these data."
        return {"status": "insufficient_evidence", "reason": reason,
                "assumptions": {"normality": {"group_1": norm1, "group_2": norm2}, "variance": var_diag},
                "method_selection": {"requested": requested, "primary_short": primary_short, "reason": reason},
                "sensitivity_all": tests}
    ordered_short = ["student_t", "welch_t", "mann_whitney"]
    p_adj_family = None
    primary["method_short"] = primary_short
    return {
        "status": "ok", "primary": primary,
        "assumptions": {
            "normality": {"group_1": norm1, "group_2": norm2},
            "variance_homogeneity": var_diag,
            "independence": "Not testable from the table; requires the study design/provenance. Do not assume independent observations for paired, repeated, clustered or longitudinal data.",
            "policy": "Auto: materially non-normal small group or |skew|>1.5 -> Mann-Whitney; otherwise Levene p<alpha -> Welch, else Student. Alpha decisions are prespecified and are not selected by optimizing significance.",
        },
        "method_selection": {"requested": requested, "primary_short": primary_short, "reason": reason},
        "sensitivity": [tests[s] | {"method_short": s} for s in ordered_short if s in tests and s != primary_short],
    }


def _classical_anova_parts(groups: Sequence[np.ndarray]) -> Optional[dict]:
    k = len(groups)
    ns = [len(g) for g in groups]
    N = sum(ns)
    if k < 2 or N <= k:
        return None
    grand = sum(float(np.sum(g)) for g in groups) / N
    ssb = sum(len(g) * (float(np.mean(g)) - grand) ** 2 for g in groups)
    ssw = sum(float(np.sum((g - np.mean(g)) ** 2)) for g in groups)
    sst = ssb + ssw
    dfb, dfw = k - 1, N - k
    if dfw <= 0:
        return None
    msb, msw = ssb / dfb, ssw / dfw
    eta = ssb / sst if sst > 0 else None
    omega = (ssb - dfb * msw) / (sst + msw) if (sst + msw) > 0 else None
    return {"k": k, "N": N, "ss_between": ssb, "ss_within": ssw, "ss_total": sst,
            "df_between": dfb, "df_within": dfw, "ms_between": msb, "ms_within": msw,
            "eta_squared": eta, "omega_squared": omega}


def _eta_boot(*groups: np.ndarray) -> tuple[float, float]:
    p = _classical_anova_parts(groups)
    if not p or p["ss_total"] <= 0:
        raise ValueError("degenerate resample")
    return float(p["eta_squared"]), float(p["omega_squared"])


def _welch_anova(groups: Sequence[np.ndarray]) -> Optional[dict]:
    k = len(groups)
    ns = np.asarray([len(g) for g in groups], dtype=float)
    means = np.asarray([np.mean(g) for g in groups], dtype=float)
    vars_ = np.asarray([np.var(g, ddof=1) for g in groups], dtype=float)
    if np.any(vars_ <= 0):
        return None
    w = ns / vars_
    W = float(np.sum(w))
    mw = float(np.sum(w * means) / W)
    A = float(np.sum(w * (means - mw) ** 2) / (k - 1))
    term = float(np.sum((1 - w / W) ** 2 / (ns - 1)))
    B = 1 + (2 * (k - 2) / (k ** 2 - 1)) * term
    F = A / B if B > 0 else float("inf")
    df2 = (k ** 2 - 1) / (3 * term) if term > 0 else float("nan")
    if not math.isfinite(F) or not math.isfinite(df2) or df2 <= 0:
        return None
    return {"method": "Welch one-way ANOVA (unequal variances)", "statistic_name": "F",
            "statistic": finite_number(F), "df_num": k - 1, "df_den": finite_number(df2),
            "df": [k - 1, finite_number(df2)], "p_value": finite_number(stats.f.sf(F, k - 1, df2)),
            "weights_sum": finite_number(W), "lambda": finite_number(A)}


def _kw_stat(groups: Sequence[np.ndarray]) -> float:
    if any(len(g) == 0 for g in groups):
        raise ValueError("empty resample")
    return float(stats.kruskal(*groups).statistic)


def pairwise_tukey(groups: Sequence[np.ndarray], names: Sequence[str], parts: dict, alpha: float) -> list[dict]:
    k = len(groups)
    msw, dfw = parts["ms_within"], parts["df_within"]
    out: list[dict] = []
    if msw <= 0 or dfw <= 0:
        return out
    qcrit = float(stats.studentized_range.ppf(1 - alpha, k, dfw))
    for i, j in itertools.combinations(range(k), 2):
        x, y = groups[i], groups[j]
        diff = float(np.mean(x) - np.mean(y))
        se = math.sqrt(msw * (1 / len(x) + 1 / len(y)))
        q = abs(diff) / (se / math.sqrt(2)) if se > 0 else float("inf")
        p = float(stats.studentized_range.sf(q, k, dfw)) if math.isfinite(q) else 0.0
        g = hedge_g(x, y)
        out.append({
            "group_1": names[i], "group_2": names[j], "n_1": len(x), "n_2": len(y),
            "test": "Tukey HSD", "statistic_name": "studentized range q", "statistic": finite_number(q),
            "df": dfw, "estimate": diff, "ci": {"level": 1 - alpha, "low": diff - qcrit * se / math.sqrt(2),
                                               "high": diff + qcrit * se / math.sqrt(2), "method": "Tukey HSD simultaneous interval"},
            "p_value_raw": None, "p_value_adjusted": finite_number(p), "adjustment": "Tukey HSD studentized-range",
            "effect_size": _effect("Hedges' g", "g", g, alpha=alpha, direction=f"{names[i]} minus {names[j]}", label_kind="g"),
        })
    return out


def pairwise_games_howell(groups: Sequence[np.ndarray], names: Sequence[str], alpha: float) -> list[dict]:
    k = len(groups)
    out: list[dict] = []
    for i, j in itertools.combinations(range(k), 2):
        x, y = groups[i], groups[j]
        a, b = np.var(x, ddof=1) / len(x), np.var(y, ddof=1) / len(y)
        se2 = a + b
        if se2 <= 0 or a <= 0 or b <= 0:
            continue
        df = se2 ** 2 / (a ** 2 / (len(x) - 1) + b ** 2 / (len(y) - 1))
        diff = float(np.mean(x) - np.mean(y))
        q = abs(diff) * math.sqrt(2 / se2)
        p = float(stats.studentized_range.sf(q, k, df))
        qcrit = float(stats.studentized_range.ppf(1 - alpha, k, df))
        se = math.sqrt(se2)
        g = hedge_g(x, y)
        out.append({
            "group_1": names[i], "group_2": names[j], "n_1": len(x), "n_2": len(y),
            "test": "Games-Howell", "statistic_name": "studentized range q", "statistic": finite_number(q),
            "df": finite_number(df), "estimate": diff,
            "ci": {"level": 1 - alpha, "low": diff - qcrit * se / math.sqrt(2),
                   "high": diff + qcrit * se / math.sqrt(2), "method": "Games-Howell simultaneous interval"},
            "p_value_raw": None, "p_value_adjusted": finite_number(p), "adjustment": "Games-Howell studentized-range",
            "effect_size": _effect("Hedges' g", "g", g, alpha=alpha, direction=f"{names[i]} minus {names[j]}", label_kind="g"),
        })
    return out


def _welch_pair(x: np.ndarray, y: np.ndarray, alpha: float) -> dict:
    diff = float(np.mean(x) - np.mean(y))
    a, b = np.var(x, ddof=1) / len(x), np.var(y, ddof=1) / len(y)
    se2 = a + b
    if se2 <= 0:
        return {"estimate": diff, "statistic": None, "df": None, "p_value": None, "ci": None}
    se = math.sqrt(se2)
    t = diff / se
    df = se2 ** 2 / (a ** 2 / (len(x) - 1) + b ** 2 / (len(y) - 1))
    crit = float(stats.t.ppf(1 - alpha / 2, df))
    return {"estimate": diff, "statistic": float(t), "df": float(df),
            "p_value": float(2 * stats.t.sf(abs(t), df)),
            "ci": {"level": 1 - alpha, "low": diff - crit * se, "high": diff + crit * se,
                   "method": "unadjusted Welch interval within Holm family"}}


def pairwise_welch_holm(groups: Sequence[np.ndarray], names: Sequence[str], alpha: float) -> list[dict]:
    out: list[dict] = []
    for i, j in itertools.combinations(range(len(groups)), 2):
        r = _welch_pair(groups[i], groups[j], alpha)
        out.append({"group_1": names[i], "group_2": names[j], "n_1": len(groups[i]), "n_2": len(groups[j]),
                    "test": "Welch pairwise t", "statistic_name": "t", "statistic": finite_number(r["statistic"]),
                    "df": finite_number(r["df"]), "estimate": r["estimate"], "ci": r["ci"],
                    "p_value_raw": finite_number(r["p_value"]), "p_value_adjusted": None,
                    "adjustment": "Holm",
                    "effect_size": _effect("Hedges' g", "g", hedge_g(groups[i], groups[j]), alpha=alpha,
                                           direction=f"{names[i]} minus {names[j]}", label_kind="g")})
    adj = holm_adjust([r["p_value_raw"] for r in out])
    for r, p in zip(out, adj):
        r["p_value_adjusted"] = p
    return out


def pairwise_dunn_holm(groups: Sequence[np.ndarray], names: Sequence[str], alpha: float) -> list[dict]:
    """Dunn's rank-sum post-hoc test with tie correction and Holm adjustment."""
    allv = np.concatenate(groups)
    ranks = stats.rankdata(allv, method="average")
    sizes = [len(g) for g in groups]
    offsets = np.cumsum([0] + sizes)
    rbar = [float(np.mean(ranks[offsets[i]:offsets[i + 1]])) for i in range(len(groups))]
    _, counts = np.unique(allv, return_counts=True)
    N = len(allv)
    tie_term = float(np.sum(counts.astype(float) ** 3 - counts))
    base = N * (N + 1) / 12.0 - tie_term / (12.0 * (N - 1)) if N > 1 else 0
    out: list[dict] = []
    for i, j in itertools.combinations(range(len(groups)), 2):
        delta = rbar[i] - rbar[j]
        var = base * (1.0 / sizes[i] + 1.0 / sizes[j])
        z = delta / math.sqrt(var) if var > 0 else None
        p = float(2 * stats.norm.sf(abs(z))) if z is not None else None
        x, y = groups[i], groups[j]
        u = float(stats.mannwhitneyu(x, y, alternative="two-sided").statistic)
        rb = 2 * u / (len(x) * len(y)) - 1
        out.append({"group_1": names[i], "group_2": names[j], "n_1": len(x), "n_2": len(y),
                    "test": "Dunn rank-sum (tie corrected)", "statistic_name": "z", "statistic": finite_number(z),
                    "estimate": finite_number(delta), "estimate_definition": "difference in mean ranks (group 1 minus group 2)",
                    "ci": None, "p_value_raw": finite_number(p), "p_value_adjusted": None,
                    "adjustment": "Holm within post-hoc family",
                    "effect_size": _effect("Rank-biserial correlation", "r_rb", rb, alpha=alpha,
                                           direction=f"positive: {names[i]} tends larger", label_kind="rank_biserial")})
    adj = holm_adjust([r["p_value_raw"] for r in out])
    for r, p in zip(out, adj):
        r["p_value_adjusted"] = p
    return out


def multi_group_inference(
    groups: Sequence[np.ndarray], names: Sequence[str], *, alpha: float = 0.05,
    seed: int = DEFAULT_SEED, B: int = DEFAULT_B, requested: str = "auto",
) -> dict:
    arrs = [np.asarray(g, dtype=float) for g in groups]
    k = len(arrs)
    if k < 2 or any(len(g) < 2 for g in arrs):
        return {"status": "insufficient_evidence", "reason": "At least two groups and at least two valid observations per group are required."}
    N = sum(len(g) for g in arrs)
    normals = {names[i]: normality_diagnostic(g, alpha) for i, g in enumerate(arrs)}
    var_diag = variance_diagnostics(arrs, alpha)
    max_skew = max(abs(d.get("skewness_sample") or 0) for d in normals.values())
    small_nonnormal = any(
        len(g) < 30 and normals[names[i]].get("p_value") is not None and normals[names[i]]["p_value"] < alpha
        for i, g in enumerate(arrs)
    )
    nonnormal_material = small_nonnormal or max_skew > 1.5
    all_constant = all(float(np.ptp(g)) == 0 for g in arrs)
    if requested != "auto":
        aliases = {"anova": "anova", "welch_anova": "welch_anova", "kruskal": "kruskal", "kruskal_wallis": "kruskal"}
        if requested not in aliases:
            return {"status": "insufficient_evidence", "reason": f"Unknown multi-group method: {requested}"}
        short = aliases[requested]
        reason = "Method explicitly requested in the analysis plan."
    elif all_constant:
        short = "zero_variance"
        reason = "All groups are constant; no non-degenerate omnibus sampling distribution is available."
    elif nonnormal_material:
        short = "kruskal"
        reason = "Normality was rejected in a small group or skewness exceeded 1.5; Kruskal-Wallis rank test selected before looking at p-values."
    elif var_diag.get("levene_median", {}).get("p_value") is not None and var_diag["levene_median"]["p_value"] < alpha:
        short = "welch_anova"
        reason = "Levene-Brown-Forsythe rejected equal variances; Welch ANOVA selected."
    else:
        short = "anova"
        reason = "No material non-normality was detected under the sample-size/skew rule and equal variances were not rejected; classical one-way ANOVA selected."
    tests: dict[str, dict] = {}
    parts = _classical_anova_parts(arrs)
    if parts is not None and parts["ss_total"] > 0:
        msw = parts["ms_within"]
        if msw > 0:
            F = parts["ms_between"] / msw
            boot = bootstrap_percentile(arrs, _eta_boot, B=B, alpha=alpha, seed=seed)
            eta_ci = None if boot is None else (float(boot["low"][0]), float(boot["high"][0]))
            omega_ci = None if boot is None else (float(boot["low"][1]), float(boot["high"][1]))
            tests["anova"] = {
                "method": "Classical one-way ANOVA", "statistic_name": "F",
                "statistic": finite_number(F), "df": [parts["df_between"], parts["df_within"]],
                "df_num": parts["df_between"], "df_den": parts["df_within"],
                "p_value": finite_number(stats.f.sf(F, parts["df_between"], parts["df_within"])),
                "sums_of_squares": {"between": finite_number(parts["ss_between"]), "within": finite_number(parts["ss_within"]),
                                    "total": finite_number(parts["ss_total"])},
                "mean_squares": {"between": finite_number(parts["ms_between"]), "within": finite_number(msw)},
                "effect_sizes": [
                    _effect("Eta squared", "eta^2", parts["eta_squared"], alpha=alpha,
                            ci_low=eta_ci[0] if eta_ci else None, ci_high=eta_ci[1] if eta_ci else None,
                            ci_method=boot["method"] if boot else None, label_kind="eta2"),
                    _effect("Omega squared (less biased)", "omega^2", parts["omega_squared"], alpha=alpha,
                            ci_low=omega_ci[0] if omega_ci else None, ci_high=omega_ci[1] if omega_ci else None,
                            ci_method=boot["method"] if boot else None, label_kind="omega2"),
                ],
                "estimates": [],
            }
        welch = _welch_anova(arrs)
        if welch is not None:
            # Eta/omega are classical descriptive decompositions; attach them without mislabeling them as Welch-adjusted CIs.
            if parts is not None and parts["ss_total"] > 0:
                welch["effect_sizes"] = tests.get("anova", {}).get("effect_sizes", [])
                welch["effect_note"] = "Eta squared and omega squared use the classical one-way sums of squares as descriptive variance-accounted-for indices; uncertainty intervals come from within-group bootstrap resampling."
            tests["welch_anova"] = welch
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                kw = stats.kruskal(*arrs)
            H = float(kw.statistic)
            rank_eps = H / (N - 1) if N > 1 else None
            eps_adj = (H - k + 1) / (N - k) if N > k else None
            boot_kw = bootstrap_percentile(arrs, lambda *ss: float(stats.kruskal(*ss).statistic) / (sum(len(z) for z in ss) - 1),
                                           B=B, alpha=alpha, seed=seed + 2)
            tests["kruskal"] = {
                "method": "Kruskal-Wallis rank-sum test (tie corrected)", "statistic_name": "H",
                "statistic": finite_number(H), "df": k - 1,
                "p_value": finite_number(kw.pvalue),
                "effect_sizes": [
                    _effect("Rank epsilon squared", "epsilon^2_R", rank_eps, alpha=alpha,
                            ci_low=boot_kw["low"][0] if boot_kw else None, ci_high=boot_kw["high"][0] if boot_kw else None,
                            ci_method=boot_kw["method"] if boot_kw else None, label_kind="epsilon2"),
                    _effect("Adjusted rank epsilon squared", "epsilon^2_adj", eps_adj, alpha=alpha, label_kind="epsilon2"),
                ],
                "estimates": [],
            }
        except Exception as exc:
            tests["kruskal"] = {"status": "undefined", "reason": type(exc).__name__ + ": " + str(exc)}
    primary = tests.get(short)
    if primary is None:
        reason = ("All groups are constant; sampling uncertainty is undefined." if short == "zero_variance"
                  else "Selected omnibus test was undefined for these data (for example zero within-group variance).")
        return {"status": "insufficient_evidence", "reason": reason,
                "assumptions": {"normality": normals, "variance_homogeneity": var_diag},
                "method_selection": {"requested": requested, "primary_short": short, "reason": reason},
                "sensitivity_all": tests}
    primary = dict(primary)
    primary["method_short"] = short
    # Post-hoc procedure is paired to the primary omnibus procedure, never chosen by significance.
    if short == "anova":
        posthoc = pairwise_tukey(arrs, names, parts, alpha)  # type: ignore[arg-type]
        posthoc_name = "Tukey HSD (controls family-wise error over all pairwise contrasts)"
    elif short == "welch_anova":
        posthoc = pairwise_games_howell(arrs, names, alpha)
        posthoc_name = "Games-Howell (unequal-variance simultaneous pairwise comparisons)"
    elif short == "kruskal":
        posthoc = pairwise_dunn_holm(arrs, names, alpha)
        posthoc_name = "Dunn tie-corrected rank contrasts with Holm adjustment"
    else:
        posthoc, posthoc_name = [], None
    wh = pairwise_welch_holm(arrs, names, alpha) if short != "welch_anova" else None
    return {
        "status": "ok", "primary": primary,
        "assumptions": {
            "normality": normals,
            "variance_homogeneity": var_diag,
            "independence": "Not testable from the table; requires the study design/provenance. Independent groups are assumed for this test, not established by it.",
            "policy": "Auto: any small group materially non-normal or max |skew|>1.5 -> Kruskal-Wallis; otherwise Levene median p<alpha -> Welch ANOVA, else classical ANOVA. Pairwise method is fixed by the omnibus choice and adjusted for multiplicity.",
        },
        "method_selection": {"requested": requested, "primary_short": short, "reason": reason},
        "posthoc": {"method": posthoc_name, "alpha": alpha, "comparisons": posthoc},
        "sensitivity": [
            dict(tests[s], method_short=s) for s in ["anova", "welch_anova", "kruskal"] if s in tests and s != short
        ] + ([{"method_short": "welch_pairwise_holm_exploratory", "comparisons": wh}] if wh else []),
    }


def paired_inference(
    x: np.ndarray, y: np.ndarray, *, alpha: float = 0.05, seed: int = DEFAULT_SEED,
    B: int = DEFAULT_B, requested: str = "auto",
) -> dict:
    """Paired comparison for two outcome columns measured on the same valid rows."""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    n = len(x)
    if n != len(y) or n < 2:
        return {"status": "insufficient_evidence", "reason": "At least two complete pairs are required."}
    diff = x - y
    norm = normality_diagnostic(diff, alpha)
    skew = abs(norm.get("skewness_sample") or 0)
    zero_diff = bool(np.all(diff == 0))
    if requested != "auto":
        if requested not in {"paired_t", "wilcoxon"}:
            return {"status": "insufficient_evidence", "reason": f"Unknown paired method: {requested}"}
        short = requested
        reason = "Method explicitly requested in the analysis plan."
    elif zero_diff:
        short = "zero_difference"
        reason = "All paired differences are zero; the sampling distribution under a non-degenerate continuous model is unavailable."
    elif norm.get("p_value") is not None and norm["p_value"] < alpha and (n < 30 or skew > 1.5):
        short = "wilcoxon"
        reason = "Paired differences were materially non-normal under the sample-size/skew rule; Wilcoxon signed-rank selected."
    elif skew > 1.5:
        short = "wilcoxon"
        reason = "Difference skewness exceeded 1.5; Wilcoxon signed-rank selected."
    else:
        short = "paired_t"
        reason = "Difference distribution was not materially non-normal under the sample-size/skew rule; paired t selected."
    tests: dict[str, dict] = {}
    mean_d, sd_d = float(np.mean(diff)), float(np.std(diff, ddof=1))
    if sd_d > 0:
        se = sd_d / math.sqrt(n)
        t = mean_d / se
        crit = float(stats.t.ppf(1 - alpha / 2, n - 1))
        dz = mean_d / sd_d
        ci = _nct_ci(t, n - 1, 1 / math.sqrt(n), alpha)
        tests["paired_t"] = {
            "method": "Paired t-test on within-row differences (column 1 minus column 2)",
            "statistic_name": "t", "statistic": finite_number(t), "df": n - 1,
            "p_value": finite_number(2 * stats.t.sf(abs(t), n - 1)),
            "estimates": [{"name": "mean_paired_difference", "symbol": "mean(x-y)", "estimate": mean_d,
                           "ci": {"level": 1 - alpha, "low": mean_d - crit * se, "high": mean_d + crit * se,
                                  "method": "paired-t interval"}}],
            "effect_sizes": [_effect("Cohen's dz (paired standardized difference)", "d_z", dz, alpha=alpha,
                                     ci_low=ci[0] if ci else None, ci_high=ci[1] if ci else None,
                                     ci_method="noncentral-t inversion", direction="positive: column 1 > column 2", label_kind="dz")],
        }
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            w = stats.wilcoxon(diff, zero_method="wilcox", alternative="two-sided", method="auto")
        nz = diff[diff != 0]
        rb = matched_rank_biserial(diff)
        # Walsh averages bootstrap is deterministic and needs no symmetry-based analytic shortcut.
        rng = np.random.default_rng(seed + 3)
        nz_all = diff
        boots: list[float] = []
        for _ in range(min(B, 1000)):
            d = rng.choice(nz_all, size=n, replace=True)
            z = d[d != 0]
            if len(z) == 0:
                continue
            ra = stats.rankdata(np.abs(z), method="average")
            tot = float(np.sum(ra))
            if tot > 0:
                boots.append(float(2.0 * np.sum(ra[z > 0]) / tot - 1.0))
        boot_rb = None
        if len(boots) >= max(20, int(0.8 * min(B, 1000))):
            qs = np.quantile(boots, [alpha / 2, 1 - alpha / 2])
            boot_rb = {"level": 1 - alpha, "low": [float(qs[0])], "high": [float(qs[1])],
                       "method": f"paired percentile bootstrap of rank-biserial ratio ({len(boots)} resamples, seed={seed + 3})"}
        tests["wilcoxon"] = {
            "method": "Wilcoxon signed-rank test (two-sided; zero differences discarded)",
            "statistic_name": "W", "statistic": finite_number(float(w.statistic)),
            "p_value": finite_number(w.pvalue),
            "n_nonzero_differences": int(len(nz)),
            "estimates": [{"name": "median_paired_difference", "symbol": "median(x-y)", "estimate": finite_number(np.median(diff)),
                           "ci": None}],
            "effect_sizes": [_effect("Matched-pairs rank-biserial correlation", "r_rb", rb, alpha=alpha,
                                     ci_low=boot_rb["low"][0] if boot_rb else None,
                                     ci_high=boot_rb["high"][0] if boot_rb else None,
                                     ci_method=boot_rb["method"] if boot_rb else None,
                                     direction="positive: column 1 tends to be larger", label_kind="rank_biserial")],
        }
    except Exception as exc:
        tests["wilcoxon"] = {"status": "undefined", "reason": type(exc).__name__ + ": " + str(exc)}
    primary = tests.get(short)
    if primary is None:
        return {"status": "insufficient_evidence",
                "reason": "All differences are zero or the selected paired test is undefined.",
                "assumptions": {"difference_normality": norm},
                "method_selection": {"requested": requested, "primary_short": short, "reason": reason},
                "sensitivity_all": tests}
    primary = dict(primary, method_short=short)
    return {
        "status": "ok", "primary": primary,
        "assumptions": {"difference_normality": norm,
                        "independence": "Rows are treated as matched pairs by position after requiring both columns to be valid. Confirm the pairing key from the data dictionary; row order alone cannot prove it.",
                        "policy": "Difference-level normality check; materially non-normal -> Wilcoxon, otherwise paired t. Zero differences are discarded only by the signed-rank test as configured."},
        "method_selection": {"requested": requested, "primary_short": short, "reason": reason},
        "sensitivity": [dict(tests[s], method_short=s) for s in ["paired_t", "wilcoxon"] if s in tests and s != short],
        "n_pairs": n,
    }


def _pearson_ci(r: float, n: int, alpha: float) -> Optional[tuple[float, float]]:
    if n <= 3 or not math.isfinite(r) or abs(r) >= 1:
        return (float(r), float(r)) if abs(r) == 1 and n >= 2 else None
    try:
        z = math.atanh(r)
        half = float(stats.norm.ppf(1 - alpha / 2)) / math.sqrt(n - 3)
        return float(math.tanh(z - half)), float(math.tanh(z + half))
    except Exception:
        return None


def _spearman_boot(x: np.ndarray, y: np.ndarray) -> float:
    return float(stats.spearmanr(x, y).statistic)


def correlation_inference(
    x: np.ndarray, y: np.ndarray, *, alpha: float = 0.05, seed: int = DEFAULT_SEED,
    B: int = DEFAULT_B, requested: str = "auto",
) -> dict:
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    n = len(x)
    if n != len(y) or n < 3:
        return {"status": "insufficient_evidence", "reason": "At least three complete pairs are required."}
    if float(np.ptp(x)) == 0 or float(np.ptp(y)) == 0:
        return {"status": "insufficient_evidence", "reason": "A constant variable has no defined correlation."}
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        pr = stats.pearsonr(x, y)
        sr = stats.spearmanr(x, y)
    r, rho = float(pr.statistic), float(sr.statistic)
    pci = _pearson_ci(r, n, alpha)
    n1, n2 = normality_diagnostic(x, alpha), normality_diagnostic(y, alpha)
    skew_max = max(abs(n1.get("skewness_sample") or 0), abs(n2.get("skewness_sample") or 0))
    material_nonnormal = (
        any(len(a) < 30 and d.get("p_value") is not None and d["p_value"] < alpha for a, d in ((x, n1), (y, n2)))
        or skew_max > 1.5
    )
    if requested != "auto":
        if requested not in {"pearson", "spearman"}:
            return {"status": "insufficient_evidence", "reason": f"Unknown correlation method: {requested}"}
        short, reason = requested, "Method explicitly requested in the analysis plan."
    elif material_nonnormal:
        short, reason = "spearman", "Material non-normality or skew >1.5 favors the rank correlation."
    else:
        short, reason = "pearson", "No material non-normality was detected under the sample-size/skew rule; Pearson linear correlation selected, with Spearman as sensitivity."
    if short == "spearman":
        # Pairs must move together under resampling, so bootstrap paired rows rather than independent groups.
        rng = np.random.default_rng(seed)
        vals = []
        for _ in range(min(B, 1200)):
            idx = rng.integers(0, n, n)
            if float(np.ptp(x[idx])) == 0 or float(np.ptp(y[idx])) == 0:
                continue
            vals.append(float(stats.spearmanr(x[idx], y[idx]).statistic))
            if not math.isfinite(vals[-1]):
                vals.pop()
        if len(vals) >= max(20, int(0.8 * min(B, 1200))):
            qs = np.quantile(vals, [alpha / 2, 1 - alpha / 2])
            ci = {"level": 1 - alpha, "low": float(qs[0]), "high": float(qs[1]),
                  "method": f"paired-row percentile bootstrap ({len(vals)} resamples, seed={seed})"}
        else:
            ci = None
        primary_eff = _effect("Spearman rank correlation", "rho", rho, alpha=alpha,
                              ci_low=ci["low"] if ci else None, ci_high=ci["high"] if ci else None,
                              ci_method=ci["method"] if ci else None, label_kind="rho")
        primary = {"method": "Spearman rank correlation (two-sided slope test)", "statistic_name": "rho",
                   "statistic": finite_number(rho), "p_value": finite_number(sr.pvalue),
                   "effect_sizes": [primary_eff]}
    else:
        primary = {"method": "Pearson product-moment correlation (two-sided)", "statistic_name": "r",
                   "statistic": finite_number(r), "df": n - 2, "p_value": finite_number(pr.pvalue),
                   "effect_sizes": [_effect("Pearson correlation", "r", r, alpha=alpha,
                                            ci_low=pci[0] if pci else None, ci_high=pci[1] if pci else None,
                                            ci_method="Fisher z asymptotic interval", label_kind="r")]}
    primary["method_short"] = short
    return {
        "status": "ok", "n_pairs": n, "primary": primary,
        "method_selection": {"requested": requested, "primary_short": short, "reason": reason},
        "both_coefficients": {
            "pearson": {"r": finite_number(r), "p_value": finite_number(pr.pvalue),
                        "ci": {"level": 1 - alpha, "low": pci[0], "high": pci[1],
                               "method": "Fisher z asymptotic"} if pci else None},
            "spearman": {"rho": finite_number(rho), "p_value": finite_number(sr.pvalue)},
        },
        "assumptions": {"normality_diagnostics": {"x": n1, "y": n2},
                        "linearity_and_monotonicity": "Not established by a correlation coefficient alone; inspect the paired scatterplot and influential points.",
                        "independence": "Pairwise complete observations are treated as independent rows only if the design supports it.",
                        "policy": "Auto selects Pearson when material non-normality is absent and otherwise Spearman; both coefficients are always disclosed."},
    }


def categorical_association(
    table: dict, col_x: str, col_y: str, *, alpha: float = 0.05, seed: int = DEFAULT_SEED,
    B: int = DEFAULT_B,
) -> dict:
    pairs: list[tuple[str, str]] = []
    excluded_missing_x = excluded_missing_y = 0
    for row in table["rows"]:
        vx, vy = row.get(col_x), row.get(col_y)
        if is_missing(vx):
            excluded_missing_x += 1
            continue
        if is_missing(vy):
            excluded_missing_y += 1
            continue
        pairs.append((as_text(vx), as_text(vy)))
    lx, ly = ordered_levels([a for a, _ in pairs]), ordered_levels([b for _, b in pairs])
    if len(pairs) < 2 or len(lx) < 2 or len(ly) < 2:
        return {"status": "insufficient_evidence", "reason": "At least two rows and two observed levels of each variable are required."}
    counts = Counter(pairs)
    mat = np.asarray([[counts.get((a, b), 0) for b in ly] for a in lx], dtype=int)
    n = int(mat.sum())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        chi2, pchi, dof, expected = stats.chi2_contingency(mat, correction=False)
    small = (expected < 1).any() or float(np.mean(expected < 5)) > 0.2
    phi2 = float(chi2 / n)
    v = math.sqrt(phi2 / max(1, min(mat.shape) - 1))
    # Deterministic nonparametric bootstrap of Cramer's V, resampling rows within the observed joint distribution.
    flat = np.repeat(np.arange(len(lx) * len(ly)), mat.reshape(-1))
    rng = np.random.default_rng(seed)
    vals: list[float] = []
    rows_, cols_ = mat.shape
    for _ in range(min(B, 1200)):
        samp = rng.choice(flat, size=n, replace=True)
        m = np.zeros(rows_ * cols_, dtype=int)
        np.add.at(m, samp, 1)
        m = m.reshape(rows_, cols_)
        if (m.sum(axis=0) == 0).any() or (m.sum(axis=1) == 0).any():
            continue
        try:
            c2 = stats.chi2_contingency(m, correction=False)[0]
            vals.append(float(math.sqrt((c2 / n) / max(1, min(m.shape) - 1))))
        except Exception:
            continue
    ci = None
    if len(vals) >= max(20, int(0.8 * min(B, 1200))):
        qs = np.quantile(vals, [alpha / 2, 1 - alpha / 2])
        ci = {"level": 1 - alpha, "low": float(qs[0]), "high": float(qs[1]),
              "method": f"nonparametric joint-row percentile bootstrap ({len(vals)} resamples, seed={seed})"}
    result: dict[str, Any] = {
        "status": "ok", "n_used": n, "levels_x": lx, "levels_y": ly,
        "contingency_counts": mat.tolist(), "expected_counts": expected.tolist(),
        "excluded": {"missing_x": excluded_missing_x, "missing_y": excluded_missing_y},
        "assumptions": {"expected_cell_counts": "At least 1 every cell and no more than 20% below 5 for chi-square.",
                        "small_cell_rule_triggered": bool(small),
                        "independence": "Each row must contribute one independent observation; repeated measures require a different model."},
    }
    effect = _effect("Cramér's V", "V", v, alpha=alpha, ci_low=ci["low"] if ci else None,
                     ci_high=ci["high"] if ci else None, ci_method=ci["method"] if ci else None)
    if mat.shape == (2, 2):
        try:
            odds, pf = stats.fisher_exact(mat, alternative="two-sided")
            result["odds_ratio_2x2"] = {"estimate": finite_number(odds), "ci": None,
                                        "orientation": f"odds ratio = ({lx[0]} vs {lx[1]}) odds of {ly[0]} vs {ly[1]}"}
        except Exception:
            pf = None
        if small:
            primary = {"method": "Fisher exact test (two-sided 2x2)", "statistic_name": "not applicable",
                       "statistic": None, "p_value": finite_number(pf), "effect_sizes": [effect]}
            reason = "Small expected cell counts triggered the exact test."
        else:
            primary = {"method": "Pearson chi-square test of independence (2x2, no continuity correction)",
                       "statistic_name": "chi-square", "statistic": finite_number(chi2), "df": int(dof),
                       "p_value": finite_number(pchi), "effect_sizes": [effect]}
            reason = "Expected-count rule satisfied; chi-square with Fisher exact sensitivity."
    else:
        primary = {"method": "Pearson chi-square test of independence" + (" (small-cell warning)" if small else ""),
                   "statistic_name": "chi-square", "statistic": finite_number(chi2), "df": int(dof),
                   "p_value": finite_number(pchi), "effect_sizes": [effect]}
        reason = "Standard contingency-table test; inspect expected counts and sparse-cell warning."
    primary["method_short"] = "categorical_association"
    return result | {"primary": primary, "method_selection": {"reason": reason},
                     "warnings": (["Small expected counts: chi-square approximation may be unreliable."] if small else [])}


def _ols_fit(y: np.ndarray, X: np.ndarray) -> Optional[dict]:
    n, p = X.shape  # includes intercept
    if n <= p or np.linalg.matrix_rank(X) < p:
        return None
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    rss = float(resid @ resid)
    df_resid = n - p
    sigma2 = rss / df_resid
    try:
        cov = sigma2 * np.linalg.pinv(X.T @ X)
    except Exception:
        return None
    se = np.sqrt(np.maximum(0, np.diag(cov)))
    tvals = np.divide(beta, se, out=np.full_like(beta, np.nan), where=se > 0)
    pvals = 2 * stats.t.sf(np.abs(tvals), df_resid)
    ybar = float(np.mean(y))
    tss = float(np.sum((y - ybar) ** 2))
    r2 = 1 - rss / tss if tss > 0 else None
    adj = 1 - (rss / df_resid) / (tss / (n - 1)) if tss > 0 and n > 1 else None
    F = ((tss - rss) / (p - 1)) / (rss / df_resid) if tss > rss and rss > 0 else None
    fp = float(stats.f.sf(F, p - 1, df_resid)) if F is not None else None
    return {"beta": beta, "resid": resid, "rss": rss, "df_resid": df_resid, "se": se,
            "t": tvals, "p": pvals, "r2": r2, "adj_r2": adj, "F": F, "F_p": fp,
            "tss": tss, "cov": cov, "sigma2": sigma2}


def ols_regression(
    table: dict, target: str, predictors: Sequence[str], *, alpha: float = 0.05,
    seed: int = DEFAULT_SEED,
) -> dict:
    predictors = list(dict.fromkeys(predictors))
    needed = [target] + predictors
    if target in predictors:
        return {"status": "insufficient_evidence", "reason": "Target cannot also be a predictor."}
    if not predictors:
        return {"status": "insufficient_evidence", "reason": "At least one numeric predictor is required."}
    arrays: dict[str, np.ndarray] = {}
    valid = np.ones(len(table["rows"]), dtype=bool)
    exclusion: dict[str, int] = {}
    for c in needed:
        a = np.asarray([parse_number(r.get(c)) if not is_missing(r.get(c)) else None for r in table["rows"]], dtype=object)
        mask = np.asarray([v is not None for v in a], dtype=bool)
        exclusion[c] = int(len(mask) - mask.sum())
        valid &= mask
        arrays[c] = np.asarray([float(v) if v is not None else np.nan for v in a], dtype=float)
    n = int(valid.sum())
    p_total = len(predictors) + 1
    if n <= p_total + 1:
        return {"status": "insufficient_evidence", "reason": f"Only {n} complete rows for {p_total} parameters including the intercept.",
                "excluded_rows_by_column": exclusion}
    y = arrays[target][valid]
    Xp = np.column_stack([arrays[c][valid] for c in predictors])
    if any(float(np.ptp(Xp[:, j])) == 0 for j in range(Xp.shape[1])):
        const = [predictors[j] for j in range(Xp.shape[1]) if float(np.ptp(Xp[:, j])) == 0]
        return {"status": "insufficient_evidence", "reason": "Constant predictors are not estimable: " + ", ".join(const)}
    X = np.column_stack([np.ones(n), Xp])
    fit = _ols_fit(y, X)
    if fit is None:
        return {"status": "insufficient_evidence", "reason": "Design matrix is rank deficient or residual degrees of freedom are nonpositive."}
    names = ["intercept"] + predictors
    coefs: list[dict] = []
    for i, name in enumerate(names):
        ci = None
        if math.isfinite(float(fit["t"][i])) and fit["se"][i] > 0:
            crit = float(stats.t.ppf(1 - alpha / 2, fit["df_resid"]))
            ci = {"level": 1 - alpha, "low": float(fit["beta"][i] - crit * fit["se"][i]),
                  "high": float(fit["beta"][i] + crit * fit["se"][i]), "method": "OLS t interval"}
        coefs.append({"term": name, "estimate": finite_number(fit["beta"][i]), "std_error": finite_number(fit["se"][i]),
                      "t_statistic": finite_number(fit["t"][i]), "df": fit["df_resid"],
                      "p_value": finite_number(fit["p"][i]), "ci": ci})
    slope_adj = bh_adjust([c["p_value"] for c in coefs[1:]])
    for c, q in zip(coefs[1:], slope_adj):
        c["q_value_bh_slopes"] = q
    # Residual diagnostics.
    resid = np.asarray(fit["resid"], dtype=float)
    res_norm = normality_diagnostic(resid, alpha)
    # Breusch-Pagan auxiliary regression of squared residuals on original design.
    bp = _ols_fit(resid ** 2, X)
    bp_lm = float(n * bp["r2"]) if bp is not None and bp["r2"] is not None else None
    bp_p = float(stats.chi2.sf(bp_lm, len(predictors))) if bp_lm is not None and bp_lm >= 0 else None
    # VIF from regressing each predictor on the others (intercept included, no target).
    vif: dict[str, Any] = {}
    for j, name in enumerate(predictors):
        if len(predictors) == 1:
            vif[name] = 1.0
            continue
        others = [k for k in range(len(predictors)) if k != j]
        Xj = np.column_stack([np.ones(n)] + [Xp[:, k] for k in others])
        fj = _ols_fit(Xp[:, j], Xj)
        vif[name] = finite_number(1 / (1 - fj["r2"])) if fj is not None and fj["r2"] is not None and fj["r2"] < 1 else None
    cond = float(np.linalg.cond(Xp / np.maximum(np.std(Xp, axis=0, ddof=0), 1e-300)))
    warnings_out: list[str] = []
    if any(x is not None and x > 10 for x in vif.values()):
        warnings_out.append("At least one VIF exceeds 10: coefficient estimates and their individual p-values may be unstable due to multicollinearity.")
    if cond > 30:
        warnings_out.append(f"Condition number of standardized predictors is {cond:.2f} (>30).")
    if bp_p is not None and bp_p < alpha:
        warnings_out.append("Breusch-Pagan test suggests heteroscedasticity; conventional OLS standard errors may be misleading.")
    if res_norm.get("p_value") is not None and res_norm["p_value"] < alpha:
        warnings_out.append("Residual normality was rejected; interval coverage and small-sample tests may be inaccurate.")
    residual_se = math.sqrt(float(fit["sigma2"])) if fit["sigma2"] >= 0 else None
    return {
        "status": "ok", "target": target, "predictors": predictors, "n_complete": n,
        "excluded_rows_by_column": exclusion, "coefficients": coefs,
        "model": {"r_squared": finite_number(fit["r2"]), "adjusted_r_squared": finite_number(fit["adj_r2"]),
                  "overall_F": finite_number(fit["F"]), "df_model": len(predictors), "df_residual": fit["df_resid"],
                  "overall_F_p": finite_number(fit["F_p"]), "residual_standard_error": finite_number(residual_se),
                  "AIC_not_reported": "Not used for model selection in this confirmatory workflow."},
        "diagnostics": {"residual_normality": res_norm,
                        "breusch_pagan": {"LM": finite_number(bp_lm), "df": len(predictors), "p_value": finite_number(bp_p)},
                        "vif": vif, "condition_number_standardized_predictors": finite_number(cond)},
        "warnings": warnings_out,
        "interpretation_caution": "Observational linear association, not a causal effect. Coefficients are adjusted for the other listed predictors. Measurement units are the original column units; an intercept may be outside the observed predictor range and need not be meaningful. Do not drop predictors solely to improve R-squared.",
    }
