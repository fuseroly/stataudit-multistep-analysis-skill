"""Compatibility helpers for Harbor-style ``case.json`` manifests.

This module is deliberately dependency-free (standard library only) so it can
be vendored as ``scripts/case_adapter.py`` next to StatAudit's main script.
It does two things:

* translate an explicit, researcher-supplied analysis plan / derive block into
  StatAudit's plan schema;
* build a conservative first-pass mapping from common output-contract names to
  values that already exist in the computed evidence.

It never invents a statistic.  Unrecognised contract fields are returned in a
separate ``unresolved`` list for the invoking Agent to fill after reading the
actual task.
"""
from __future__ import annotations

import ast
import bisect
import copy
import json
import math
import operator
import re
from pathlib import Path
from typing import Any, Iterable, Optional


def _key(text: Any) -> str:
    """Normalise a schema key: camelCase, kebab, spaces -> lower snake."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(text or "")).strip()
    s = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", "_", s).strip("_").lower()
    return s


def _compact(text: Any) -> str:
    """Case/spacing/punctuation-insensitive column-name fingerprint."""
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", str(text or "").lower())


def resolve_column_name(columns: Iterable[str], requested: Any) -> Any:
    """Resolve CamelCase / snake_case / spaces to an actual dataset column.

    Exact matches always win.  Otherwise accept a unique compact-name match
    (``CompressiveStrength`` ~ ``Compressive Strength`` ~
    ``compressive_strength``).  Ambiguous or absent names are returned
    unchanged so the normal explicit failure path remains visible.
    """
    if not isinstance(requested, str):
        return requested
    cols = [str(c) for c in columns]
    if requested in cols:
        return requested
    key = _compact(requested)
    if not key:
        return requested
    matches = [c for c in cols if _compact(c) == key]
    return matches[0] if len(matches) == 1 else requested


def resolve_op_columns(op: dict, columns: Iterable[str]) -> dict:
    """Copy an operation with its column references resolved to real columns."""
    out = dict(op)
    cols = list(columns)
    for k in ("outcome", "group", "x", "y", "target"):
        if isinstance(out.get(k), str):
            out[k] = resolve_column_name(cols, out[k])
    for k in ("columns", "predictors"):
        if isinstance(out.get(k), list):
            out[k] = [resolve_column_name(cols, x) if isinstance(x, str) else x for x in out[k]]
    return out


def _first(d: dict, *names: str) -> Any:
    lower = {str(k).lower(): v for k, v in d.items()}
    for n in names:
        if n in d and d[n] is not None:
            return d[n]
        if n.lower() in lower and lower[n.lower()] is not None:
            return lower[n.lower()]
    return None


def _as_float(v: Any) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(float(v)) else None
    s = str(v).strip().replace(",", "")
    if not s or s.lower() in {"na", "n/a", "nan", "null", "none", "missing", "nd", "-", "—"}:
        return None
    try:
        out = float(s)
        return out if math.isfinite(out) else None
    except Exception:
        return None


def _clean_number(v: Any) -> Any:
    """JSON-safe finite number or None."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    return v


# ---------------------------------------------------------------------------
# Explicit analysis plan in case.json
# ---------------------------------------------------------------------------

_PLAN_KEYS = ("analysis_plan", "analysisPlan", "planned_analyses", "planned_analyses",
              "analyses", "analysis_tasks", "requested_analyses")


def _list_candidates(m: dict) -> list[tuple[str, Any]]:
    out: list[tuple[str, Any]] = []
    for k in _PLAN_KEYS:
        if k in m and m[k] is not None:
            out.append((k, m[k]))
    # Some manifests use a nested plan object.
    for k in ("plan", "analysis", "protocol"):
        v = m.get(k)
        if isinstance(v, dict) and any(x in v for x in ("analyses", "analysis_plan", "questions", "items", "operations", "tasks")):
            out.append((k, v))
        elif k == "plan" and isinstance(v, list) and v and all(isinstance(x, dict) for x in v):
            out.append((k, v))
    for k in ("analyses", "questions"):
        v = m.get(k)
        if isinstance(v, list) and v and all(isinstance(x, dict) and any(y in x for y in ("type", "outcome", "x", "group")) for x in v):
            out.append((k, v))
    return out


def _unwrap_plan(value: Any) -> tuple[list[dict], dict]:
    """Return (raw operation list, container config dict)."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            return [], {}
    if isinstance(value, list):
        return [x for x in value if isinstance(x, dict)], {}
    if not isinstance(value, dict):
        return [], {}
    if isinstance(value.get("analysis_plan"), (list, dict)):
        inner, cfg = _unwrap_plan(value["analysis_plan"])
        merged = {k: v for k, v in value.items() if k != "analysis_plan"}
        merged.update(cfg)
        return inner, merged
    for k in ("analyses", "questions", "items", "operations", "tasks", "plan"):
        v = value.get(k)
        if isinstance(v, list):
            return [x for x in v if isinstance(x, dict)], value
        if isinstance(v, dict) and isinstance(v.get("analyses"), list):
            return [x for x in v["analyses"] if isinstance(x, dict)], value
    if isinstance(value.get("type"), str):
        return [value], {}
    return [], value


_PAIR_TESTS = {
    "student_t": "student_t", "pooled_t": "student_t", "students_t": "student_t",
    "students_t_test": "student_t", "student_t_test": "student_t", "pooled_t_test": "student_t",
    "welch_t": "welch_t", "welchs_t": "welch_t",
    "welch_t_test": "welch_t", "welchs_t_test": "welch_t",
    "mann_whitney": "mann_whitney", "mannwhitney": "mann_whitney", "mann_whitney_u": "mann_whitney",
    "mwu": "mann_whitney",
}
_MULTI_TESTS = {
    "anova": "anova", "one_way_anova": "anova", "oneway_anova": "anova", "f_test": "anova",
    "welch_anova": "welch_anova", "welchs_anova": "welch_anova",
    "welch_anova_test": "welch_anova", "welchs_anova_test": "welch_anova",
    "kruskal": "kruskal", "kruskal_wallis": "kruskal", "kruskalwallis": "kruskal",
}
_GROUP_ALIASES = {
    "group_compare", "group_comparison", "compare_groups", "group_difference", "group_differences",
    "group_test", "two_group", "two_groups", "multi_group", "multiple_groups", "compare", "comparison",
    "mean_comparison", "means_comparison", "difference_in_means", "difference", "inference",
    "t_test", "ttest", "anova", "welch_anova", "kruskal", "kruskal_wallis", "mann_whitney",
    "student_t", "welch_t", "one_way_anova", "welch_anova", "rank_comparison",
    "independent_t_test", "independent_samples_t_test", "two_sample_t_test",
    "two_sample", "two_sample_test", "welch_t_test", "students_t_test",
    "pairwise_group_comparison", "group_comparison_test",
}
_CORR_ALIASES = {
    "correlation", "correlate", "correlation_test", "association", "linear_association",
    "monotonic_association", "pearson", "spearman", "pearson_correlation", "spearman_correlation",
    "rank_correlation", "relationship", "pearson_r", "spearman_rho",
    "linear_correlation", "rank_correlation_test", "correlation_coefficient",
}
_PAIRED_ALIASES = {
    "paired", "paired_comparison", "paired_test", "paired_t", "paired_t_test", "paired_ttest",
    "paired_wilcoxon", "wilcoxon", "wilcoxon_signed_rank", "within_subject", "before_after",
    "wilcoxon_signed_rank_test", "paired_samples_t_test", "dependent_t_test",
    "matched_pairs", "paired_difference",
}
_OLS_ALIASES = {"ols", "regression", "linear_regression", "multiple_regression", "ols_regression", "lm", "model",
                "multiple_linear_regression", "ordinary_least_squares", "linear_model"}
_CAT_ALIASES = {"categorical_association", "chi_square", "chisquare", "chi_squared", "contingency", "contingency_table",
                "fisher", "fisher_exact", "chi_square_test", "test_of_independence", "independence_test"}
_DESC_ALIASES = {"describe", "descriptive", "descriptives", "descriptive_statistics", "summary", "summarize"}


def normalize_plan_item(item: dict, index: int = 0) -> tuple[Optional[dict], list[str]]:
    """Translate one manifest plan item into StatAudit's operation format."""
    notes: list[str] = []
    if not isinstance(item, dict):
        return None, [f"plan item {index + 1} is not an object and was skipped"]
    raw_type = _first(item, "type", "analysis_type", "kind", "method_type", "analysis", "test")
    typ = _key(raw_type) if raw_type is not None else ""
    # A few manifests use "method" as the operation type; avoid treating a
    # separate explicit method as ambiguous.
    if not typ and isinstance(item.get("method"), str):
        typ = _key(item["method"])
    rid = _first(item, "id", "analysis_id", "task_id", "qid", "key", "name")
    if rid is None:
        rid = f"P{index + 1}"
    rid = str(rid)
    question = _first(item, "question", "research_question", "description", "prompt", "title", "text")
    out: dict[str, Any] = {"id": rid, "question": question}
    group_candidates = ("outcome", "dependent", "dependent_variable", "response", "response_variable", "target", "value", "value_column", "outcome_column", "y")
    group_factor_candidates = ("group", "by", "factor", "grouping", "grouping_variable", "group_column", "group_var", "factor_column", "x", "predictor")
    # Decide the operation family.  Missing type is inferred only from the
    # contract-like fields explicitly present in the manifest.
    if not typ:
        if _first(item, "outcome", "dependent", "dependent_variable", "response", "response_variable", "target", "value", "value_column", "outcome_column") is not None and _first(item, "group", "by", "factor", "grouping", "grouping_variable", "group_column", "group_var", "factor_column") is not None:
            typ = "group_compare"
            notes.append(f"{rid}: missing type inferred as group_compare from outcome+group")
        elif _first(item, "x", "variable_x", "var1", "column_x") is not None and _first(item, "y", "variable_y", "var2", "column_y") is not None:
            typ = "correlation"
            notes.append(f"{rid}: missing type inferred as correlation from x+y")
        else:
            return {"id": rid, "type": "unknown", "question": question, "reason": "Plan item lacks type and cannot be inferred from outcome+group or x+y."}, notes
    explicit_method = None
    if typ in _PAIR_TESTS:
        explicit_method = _PAIR_TESTS[typ]
        typ = "group_compare"
    elif typ in _MULTI_TESTS:
        explicit_method = _MULTI_TESTS[typ]
        typ = "group_compare"
    elif typ in {"paired_t", "paired_t_test", "paired_ttest"}:
        explicit_method = "paired_t"
        typ = "paired"
    elif typ in {"paired_wilcoxon", "wilcoxon", "wilcoxon_signed_rank"}:
        explicit_method = "wilcoxon"
        typ = "paired"
    elif typ in {"pearson", "pearson_correlation"}:
        explicit_method = "pearson"
        typ = "correlation"
    elif typ in {"spearman", "spearman_correlation", "rank_correlation"}:
        explicit_method = "spearman"
        typ = "correlation"

    if typ in _GROUP_ALIASES or typ == "group_compare":
        outcome = _first(item, *group_candidates)
        group = _first(item, *group_factor_candidates)
        if outcome is None or group is None:
            return {"id": rid, "type": "group_compare", "question": question, "reason": "group comparison needs both outcome and group fields."}, notes
        out.update({"type": "group_comparison", "outcome": str(outcome), "group": str(group)})
        method = explicit_method or _first(item, "method", "test", "method_name")
        if method is not None:
            m = _key(method)
            m = _MULTI_TESTS.get(m, _PAIR_TESTS.get(m, m))
            if m in {"auto", "auto_select", "default"}:
                m = "auto"
            elif m in {"t_test", "ttest"}:
                m = "auto"
            elif m in {"tukey", "games_howell", "dunn"}:
                # Those are post-hoc procedures, not an omnibus primary method.
                m = "auto"
            out["method"] = m
        for k in ("groups", "levels", "group_levels", "group_values", "include_groups"):
            if isinstance(item.get(k), list):
                out["include_levels"] = [str(x) for x in item[k]]
                break
    elif typ in _CORR_ALIASES:
        x = _first(item, "x", "variable_x", "var1", "column_x", "first", "left")
        y = _first(item, "y", "variable_y", "var2", "column_y", "second", "right")
        if (x is None or y is None) and isinstance(item.get("columns"), list) and len(item["columns"]) >= 2:
            x, y = item["columns"][0], item["columns"][1]
        if x is None or y is None:
            return {"id": rid, "type": "correlation", "question": question, "reason": "correlation needs both x and y fields."}, notes
        out.update({"type": "correlation", "x": str(x), "y": str(y)})
        method = explicit_method or _first(item, "method", "correlation_method", "coefficient")
        if method is not None:
            m = _key(method)
            if m in {"auto", "auto_select", "default"}:
                m = "auto"
            out["method"] = m
    elif typ in _PAIRED_ALIASES or typ == "paired":
        cols = item.get("columns")
        if isinstance(cols, list) and len(cols) == 2:
            x, y = cols[0], cols[1]
        else:
            x = _first(item, "x", "col1", "column_1", "before", "variable_1", "outcome_1", "first")
            y = _first(item, "y", "col2", "column_2", "after", "variable_2", "outcome_2", "second")
        if x is None or y is None:
            return {"id": rid, "type": "paired_comparison", "question": question, "reason": "paired comparison needs x and y (or columns:[x,y])."}, notes
        out.update({"type": "paired_comparison", "columns": [str(x), str(y)]})
        method = explicit_method or _first(item, "method", "test")
        if method is not None:
            m = _key(method)
            if m in {"auto", "auto_select", "default"}:
                m = "auto"
            out["method"] = m
    elif typ in _OLS_ALIASES:
        target = _first(item, "target", "outcome", "dependent", "response", "y")
        preds = _first(item, "predictors", "features", "covariates", "x", "independent_variables",
                       "independent_vars", "independent", "explanatory_variables")
        if isinstance(preds, str):
            preds = [p.strip() for p in re.split(r"[,;]+", preds) if p.strip()]
        if target is None or not isinstance(preds, list) or not preds:
            return {"id": rid, "type": "ols", "question": question, "reason": "OLS needs target and predictors."}, notes
        out.update({"type": "ols", "target": str(target), "predictors": [str(p) for p in preds]})
    elif typ in _CAT_ALIASES:
        x = _first(item, "x", "variable_x", "var1", "column_x", "row", "first")
        y = _first(item, "y", "variable_y", "var2", "column_y", "column", "second")
        if x is None or y is None:
            return {"id": rid, "type": "categorical_association", "question": question, "reason": "categorical association needs x and y."}, notes
        out.update({"type": "categorical_association", "x": str(x), "y": str(y)})
    elif typ in _DESC_ALIASES:
        out["type"] = "descriptive"
        cols = _first(item, "columns", "variables", "fields")
        if cols is not None:
            out["columns"] = cols if isinstance(cols, list) else [cols]
    else:
        out.update({"type": typ or "unknown", "reason": f"Unsupported analysis type {typ!r} in case manifest."})
    # Carry explicit dataset selector and per-analysis settings through.
    for k in ("dataset", "dataset_id", "table", "alpha", "seed", "bootstrap"):
        if k in item and item[k] is not None:
            out[k] = item[k]
            if k in {"dataset", "dataset_id", "table"} and "dataset" not in out:
                out["dataset"] = item[k]
    return out, notes


def extract_case_plan(manifest: Any) -> Optional[dict]:
    """Return a StatAudit plan object for an explicit manifest plan, else None."""
    if not isinstance(manifest, dict):
        return None
    candidates = _list_candidates(manifest)
    if not candidates:
        return None
    source, raw = candidates[0]
    items, cfg = _unwrap_plan(raw)
    if not items:
        return None
    notes: list[str] = []
    ops: list[dict] = []
    for i, it in enumerate(items):
        op, nt = normalize_plan_item(it, i)
        notes.extend(nt)
        if op is not None:
            ops.append(op)
    if not ops:
        return None
    plan: dict[str, Any] = {"analyses": ops, "plan_source": f"case.json:{source}", "plan_adapter_notes": notes}
    for k in ("alpha", "seed", "bootstrap", "derive", "group_order", "dataset"):
        v = _first(cfg, k)
        if v is None:
            v = _first(manifest, k)
        if v is not None:
            plan[k] = copy.deepcopy(v)
    # Cleaning directives may live under cleaning/cleaning_policy or as flat keys.
    cleaning: dict[str, Any] = {}
    for src in (manifest.get("cleaning"), cfg.get("cleaning")):
        if isinstance(src, dict):
            cleaning.update(src)
    for k in ("deduplicate", "drop_duplicates", "remove_duplicates"):
        if k in cleaning and "duplicate_policy" not in cleaning:
            v = cleaning[k]
            cleaning["duplicate_policy"] = "drop_exact" if v is True else "retain" if v is False else str(v)
    for k in ("duplicate_policy", "deduplicate", "drop_duplicates", "remove_duplicates"):
        for src in (manifest, cfg):
            if k in src:
                v = src[k]
                if isinstance(v, bool):
                    cleaning["duplicate_policy"] = "drop_exact" if v else "retain"
                else:
                    cleaning["duplicate_policy"] = str(v)
                break
    if "duplicate_policy" in cleaning:
        pol = _key(cleaning["duplicate_policy"])
        if pol in {"drop", "drop_exact", "drop_duplicates", "deduplicate", "remove", "remove_exact", "exclude_exact"}:
            cleaning["duplicate_policy"] = "drop_exact"
        elif pol in {"retain", "keep", "keep_all", "none", "flag"}:
            cleaning["duplicate_policy"] = "retain"
    for k in ("outlier_policy",):
        v = _first(manifest, k) or _first(cfg, k)
        if v is not None:
            cleaning[k] = v
    if cleaning:
        plan["cleaning"] = cleaning
    return plan


# ---------------------------------------------------------------------------
# Derived columns (binning / ratios / safe arithmetic expressions)
# ---------------------------------------------------------------------------

def _derive_rules(value: Any) -> list[dict]:
    if value is None:
        return []
    rules: list[dict] = []
    if isinstance(value, dict):
        if any(k in value for k in ("name", "column", "output", "new_column")) and any(k in value for k in ("bins", "bin_edges", "kind", "numerator", "expression", "formula", "source")):
            return [value]
        for name, spec in value.items():
            if isinstance(spec, dict):
                d = dict(spec)
                d.setdefault("name", name)
                rules.append(d)
            elif isinstance(spec, str):
                rules.append({"name": name, "expression": spec})
        return rules
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                rules.append(item)
            elif isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[0], str) and isinstance(item[1], dict):
                d = dict(item[1]); d.setdefault("name", item[0]); rules.append(d)
    return rules


_BIN_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def _safe_expr(expr: str, env: dict[str, float]) -> Optional[float]:
    try:
        node = ast.parse(expr, mode="eval")
    except Exception:
        return None

    def ev(n: ast.AST) -> float:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return float(n.value)
        if isinstance(n, ast.Name) and n.id in env:
            return env[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN_OPS:
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, ast.Div) and b == 0:
                raise ZeroDivisionError
            return float(_BIN_OPS[type(n.op)](a, b))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _BIN_OPS:
            return float(_BIN_OPS[type(n.op)](ev(n.operand)))
        raise ValueError("unsupported expression")

    try:
        val = ev(node)
        return val if math.isfinite(val) else None
    except Exception:
        return None


def apply_derive(table: dict, rules_value: Any) -> list[dict]:
    """Append derived columns to ``table`` in place; return an audit ledger."""
    rules = _derive_rules(rules_value)
    ledger: list[dict] = []
    if not rules:
        return ledger
    cols = list(table.get("columns") or [])
    rows = table.get("rows") or []
    units = table.setdefault("_units", {})
    for ri, rule in enumerate(rules, 1):
        if not isinstance(rule, dict):
            continue
        name = _first(rule, "name", "column", "output", "new_column", "target")
        if not name:
            continue
        name = str(name)
        kind = _key(_first(rule, "kind", "type", "op", "operation", "method") or "")
        bins = _first(rule, "bins", "bin_edges", "edges", "cuts", "thresholds", "boundaries")
        source = _first(rule, "source", "column", "source_column", "input", "from", "var")
        labels = _first(rule, "labels", "bin_labels", "names")
        rec: dict[str, Any] = {"seq": ri, "name": name, "kind": kind or None, "source": source, "rows_defined": 0, "rows_missing_or_out_of_range": 0}
        try:
            if name in cols:
                raise ValueError("derived column name already exists; preserve the original by choosing a new name")
            if bins is not None or kind in {"bin", "bins", "bucket", "bucketize", "categorize", "discretize", "cut", "group"}:
                if source:
                    source = resolve_column_name(cols, source)
                if not source or not isinstance(bins, list) or len(bins) < 2:
                    raise ValueError("bin derivation requires source and at least two bin edges")
                raw_edges = [float(x) for x in bins]
                if len(raw_edges) < 2 or any(not math.isfinite(x) for x in raw_edges):
                    raise ValueError("bin edges must contain at least two finite numbers")
                if any(b <= a for a, b in zip(raw_edges, raw_edges[1:])):
                    raise ValueError("bin edges must be strictly increasing")
                right = rule.get("right", True)
                if not isinstance(right, bool):
                    right = True
                # Two common interfaces:
                #  * len(labels) == len(edges)-1: finite adjacent intervals;
                #  * len(labels) == len(edges)+1: edges are interior cut points,
                #    with the first and last bins extending to +/- infinity.
                # With no labels, retain the simpler finite-adjacent convention.
                if isinstance(labels, list) and len(labels) == len(raw_edges) + 1:
                    edges = [-math.inf] + raw_edges + [math.inf]
                    labs = [str(x) for x in labels]
                else:
                    edges = raw_edges
                    n_adjacent = len(raw_edges) - 1
                    if labels is None:
                        if right:
                            labs = [f"({raw_edges[i]:g}, {raw_edges[i+1]:g}]" for i in range(n_adjacent)]
                        else:
                            labs = [f"[{raw_edges[i]:g}, {raw_edges[i+1]:g})" for i in range(n_adjacent)]
                    elif isinstance(labels, list) and len(labels) == n_adjacent:
                        labs = [str(x) for x in labels]
                    else:
                        raise ValueError("labels must have len(edges)-1 finite-interval names or len(edges)+1 cut-point names")
                n_intervals = len(edges) - 1
                vals: list[Any] = []
                for row in rows:
                    v = _as_float(row.get(str(source)))
                    if v is None:
                        vals.append(None)
                        continue
                    if right:
                        # Right-closed intervals, with the lowest edge included.
                        idx = bisect.bisect_left(edges[1:], v)
                        if idx >= n_intervals:
                            idx = n_intervals - 1 if v == edges[-1] else -1
                        if v < edges[0] or v > edges[-1]:
                            idx = -1
                    else:
                        # Left-closed, right-open intervals [a, b).
                        idx = bisect.bisect_right(edges, v) - 1
                        if idx < 0 or idx >= n_intervals or v == edges[-1]:
                            idx = -1
                    if 0 <= idx < len(labs):
                        vals.append(labs[idx])
                        rec["rows_defined"] += 1
                    else:
                        vals.append(None)
                        rec["rows_missing_or_out_of_range"] += 1
                rec.update({"labels": labs, "edges": [None if not math.isfinite(float(x)) else float(x) for x in edges], "right_closed": right})
            elif kind in {"ratio", "quotient", "divide"} or _first(rule, "numerator") is not None:
                num = _first(rule, "numerator", "num", "source", "numerator_column")
                den = _first(rule, "denominator", "den", "by", "denominator_column")
                if num:
                    num = resolve_column_name(cols, num)
                if den:
                    den = resolve_column_name(cols, den)
                if not num or not den:
                    raise ValueError("ratio derivation requires numerator and denominator")
                vals = []
                for row in rows:
                    a, b = _as_float(row.get(str(num))), _as_float(row.get(str(den)))
                    if a is None or b is None or b == 0:
                        vals.append(None)
                        rec["rows_missing_or_out_of_range"] += 1
                    else:
                        vals.append(a / b)
                        rec["rows_defined"] += 1
                rec.update({"numerator": str(num), "denominator": str(den)})
            elif _first(rule, "expression", "formula", "expr") is not None:
                expr = str(_first(rule, "expression", "formula", "expr"))
                allowed = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expr))
                name_map = {tok: resolve_column_name(cols, tok) for tok in allowed}
                vals = []
                for row in rows:
                    env = {tok: _as_float(row.get(col)) for tok, col in name_map.items() if col in cols}
                    if any(v is None for v in env.values()):
                        vals.append(None); rec["rows_missing_or_out_of_range"] += 1
                    else:
                        y = _safe_expr(expr, env)
                        vals.append(y)
                        if y is None:
                            rec["rows_missing_or_out_of_range"] += 1
                        else:
                            rec["rows_defined"] += 1
                rec["expression"] = expr
            else:
                raise ValueError("unsupported derive rule; supported kinds are bin/ratio/expression")
            cols.append(name)
            for row, val in zip(rows, vals):
                row[name] = val
            table["columns"] = cols
            u = _first(rule, "unit", "units")
            if isinstance(u, str) and u.strip():
                units[name] = u.strip()
            rec["status"] = "applied"
        except Exception as exc:
            rec.update({"status": "failed", "error": type(exc).__name__ + ": " + str(exc)})
        ledger.append(rec)
    return ledger


# ---------------------------------------------------------------------------
# Conservative automatic output-contract mapping
# ---------------------------------------------------------------------------

def _contract_properties(contract: Any) -> dict[str, Any]:
    if not isinstance(contract, dict):
        return {}
    for k in ("properties", "fields"):
        v = contract.get(k)
        if isinstance(v, dict):
            return v
    return {str(k): v for k, v in contract.items() if not str(k).startswith("_")}


def _prop_type(prop: Any) -> Optional[str]:
    if isinstance(prop, dict):
        t = prop.get("type")
        if isinstance(t, list):
            t = next((x for x in t if x != "null"), None)
        return str(t) if isinstance(t, str) else None
    return None


def _infer_type_from_value(v: Any) -> str:
    if isinstance(v, bool): return "boolean"
    if isinstance(v, (int, float)): return "number"
    if isinstance(v, str): return "string"
    if isinstance(v, list): return "array"
    if isinstance(v, dict): return "object"
    return "null"


def _primary_result(result: dict) -> Optional[dict]:
    for r in result.get("results", []) or []:
        if isinstance(r, dict) and r.get("status") == "ok" and r.get("type") != "descriptive_request":
            return r
    for r in result.get("results", []) or []:
        if isinstance(r, dict) and r.get("status") == "ok":
            return r
    return None


def _ci_from_result(r: Optional[dict]) -> Optional[dict]:
    if not r:
        return None
    p = r.get("primary") or {}
    for est in p.get("estimates", []) or []:
        if isinstance(est, dict) and isinstance(est.get("ci"), dict):
            return dict(est["ci"], estimate=est.get("estimate"), estimand=est.get("name"))
    for eff in p.get("effect_sizes", []) or []:
        if isinstance(eff, dict) and isinstance(eff.get("ci"), dict):
            return dict(eff["ci"], estimate=eff.get("estimate"), estimand=eff.get("name"))
    return None


def _clean_result_effect(r: Optional[dict]) -> Optional[dict]:
    if not r:
        return None
    eff = (r.get("primary") or {}).get("effect_sizes") or []
    return eff[0] if eff else None


def _clean_result_estimate(r: Optional[dict]) -> Optional[dict]:
    if not r:
        return None
    ests = (r.get("primary") or {}).get("estimates") or []
    return ests[0] if ests else None


def _artifact_map(result: dict) -> dict[str, Any]:
    outputs: dict[str, Any] = {}
    for name in ("result", "report", "cleaned_data", "analysis_evidence", "run_log"):
        pass
    outputs["result"] = "result.json"
    outputs["report"] = "report.md"
    outputs["analysis_evidence"] = "analysis_evidence.json"
    outputs["run_log"] = "run.log"
    ds = (result.get("datasets") or [{}])[0]
    art = ds.get("artifacts") or {}
    if art.get("cleaned_table"):
        outputs["cleaned_data"] = art["cleaned_table"]
        outputs["cleaned_table"] = art["cleaned_table"]
    elif "cleaned.csv" in (result.get("artifacts") or []):
        outputs["cleaned_data"] = "cleaned.csv"
    if art.get("raw_snapshot"):
        outputs["raw_snapshot"] = art["raw_snapshot"]
    if art.get("row_quality"):
        outputs["row_quality"] = art["row_quality"]
    if art.get("figures"):
        outputs["figures"] = art["figures"]
    if isinstance(result.get("dataset_audit"), dict):
        outputs.update(result["dataset_audit"])
    return outputs


def _key_findings(result: dict) -> list[dict]:
    out = []
    for r in result.get("results", []) or []:
        if not isinstance(r, dict) or r.get("type") == "descriptive_request":
            continue
        p = r.get("primary") or {}
        eff = _clean_result_effect(r)
        est = _clean_result_estimate(r)
        item = {
            "id": r.get("id"), "dataset_id": r.get("dataset_id"), "type": r.get("type"),
            "status": r.get("status"), "method": p.get("method") or r.get("method"),
            "statistic_name": p.get("statistic_name"), "statistic": p.get("statistic"),
            "df": p.get("df"), "p_value": p.get("p_value"),
            "effect_size": eff, "estimate": est,
            "n": (r.get("n_used") if "n_used" in r else r.get("n_pairs") if "n_pairs" in r else r.get("n_complete")),
            "interpretation": r.get("interpretation") or r.get("reason"),
        }
        if r.get("type") == "group_comparison":
            item.update({"outcome": r.get("outcome"), "group": r.get("group"), "unit": r.get("unit")})
        elif r.get("type") == "correlation":
            item.update({"x": r.get("variable_x"), "y": r.get("variable_y")})
        elif r.get("type") == "paired_comparison":
            item.update({"x": r.get("outcome_1"), "y": r.get("outcome_2")})
        out.append(item)
    return out


def _assumptions_bundle(result: dict) -> list[dict]:
    out = []
    for r in result.get("results", []) or []:
        if not isinstance(r, dict) or r.get("type") == "descriptive_request":
            continue
        out.append({"id": r.get("id"), "dataset_id": r.get("dataset_id"), "type": r.get("type"),
                    "status": r.get("status"), "checks": r.get("assumptions") or {},
                    "method_selection": r.get("method_selection") or {},
                    "warnings": r.get("warnings") or []})
    return out


_ALIASES: dict[str, tuple[str, ...]] = {
    "summary": ("summary", "answer", "answer_summary", "main_result", "result_summary", "main_result_summary", "conclusion", "conclusions", "executive_summary", "overview", "结论", "摘要", "总结", "结果摘要"),
    "report": ("report", "report_path", "report_file", "report_markdown", "report_md", "报告", "报告路径"),
    "cleaned_data": ("cleaned_data", "cleaned_table", "cleaned_dataset", "cleaned_data_path", "cleaned_dataset_path", "cleaned_file", "cleaned_csv", "清洗数据", "清洗表"),
    "descriptive_statistics": ("descriptive", "descriptives", "descriptive_statistics", "descriptive_stats", "descriptive_table", "descriptive_summary", "summary_statistics", "描述统计", "统计描述"),
    "inferential_results": ("inferential", "inferential_statistics", "inferential_results", "test_results", "statistical_results", "statistical_analysis", "statistical_tests", "hypothesis_tests", "hypothesis_test", "hypothesis_test_results", "results", "tests", "推断统计", "假设检验", "检验结果"),
    "key_findings": ("key_findings", "findings", "main_findings", "main_results", "principal_results", "主要结果", "主要发现", "关键发现"),
    "assumptions": ("assumptions", "assumption_checks", "diagnostics", "assumption_diagnostics", "statistical_assumptions", "假设", "统计假设", "假设检验结果"),
    "outputs": ("outputs", "output_files", "output_artifacts", "deliverables", "files", "artifacts", "产物", "输出文件"),
    "n_rows": ("n_rows", "nrow", "row_count", "rows", "sample_rows", "n_records", "n_observations", "n_samples", "样本量", "样本数", "行数"),
    "cleaned_rows": ("cleaned_rows", "rows_in_primary_view", "n_clean_rows", "n_analyzed_rows", "analytic_n_rows", "清洗后行数", "有效行数"),
    "variables": ("variables", "columns", "fields", "variable_list", "field_list", "schema", "data_dictionary", "变量", "字段", "字段列表", "变量列表"),
    "data_quality": ("data_quality", "data_quality_report", "quality_report", "quality", "audit", "cleaning_report", "数据质量", "质量检查"),
    "missing_values": ("missing_values", "missingness", "missing_summary", "missing_values_report", "missing", "缺失值", "缺失情况"),
    "outliers": ("outliers", "outlier_candidates", "outlier_summary", "outlier_analysis", "异常值"),
    "duplicates": ("duplicates", "duplicate_records", "duplicate_summary", "duplicate_analysis", "重复记录", "重复值"),
    "uncertainty": ("uncertainty", "uncertainties", "limitations", "limitation", "caveats", "warnings", "局限性", "不确定性", "限制"),
    "sources": ("sources", "provenance", "input_sources", "data_sources", "来源", "数据来源"),
    "change_record": ("change_record", "change_records", "change_log", "cleaning_log", "changes", "变更记录", "清洗记录"),
    "artifacts": ("artifacts", "artifact_paths", "output_paths", "产物路径"),
    "figures": ("figures", "charts", "plots", "figure_paths", "chart_paths", "图表", "图"),
    "method": ("test", "test_name", "test_method", "method", "statistical_method", "analysis_method", "检验方法", "方法", "检验名称"),
    "statistic": ("statistic", "test_statistic", "stat", "stat_value", "检验统计量", "统计量"),
    "df": ("df", "degrees_of_freedom", "dof", "自由度"),
    "p_value": ("p_value", "p", "pvalue", "p_val", "primary_p", "primary_p_value", "p值"),
    "effect_size": ("effect_size", "effect", "effect_value", "standardized_effect", "效应量"),
    "effect_sizes": ("effect_sizes", "standardized_effects", "all_effect_sizes", "效应量列表"),
    "confidence_interval": ("confidence_interval", "ci", "interval", "mean_difference_ci", "effect_ci", "置信区间", "可信区间"),
    "confidence_intervals": ("confidence_intervals", "intervals", "all_confidence_intervals", "置信区间列表"),
    "interpretation": ("interpretation", "result_interpretation", "interpretation_text", "结论解释", "结果解读", "解释"),
    "posthoc": ("posthoc", "post_hoc", "pairwise", "pairwise_comparisons", "multiple_comparisons", "事后比较", "多重比较"),
    "group_statistics": ("group_statistics", "group_stats", "group_summaries", "groups", "per_group", "group_descriptive", "分组统计", "组间统计"),
    "correlation": ("correlation", "correlation_result", "correlation_results", "相关分析", "相关"),
    "regression": ("regression", "regression_result", "ols", "ols_result", "linear_model", "回归分析", "回归"),
    "reproducibility": ("reproducibility", "reproducibility_info", "run_metadata", "run_manifest", "environment", "environment_info", "software_versions", "settings", "可复现性", "运行环境"),
    "analysis_plan": ("analysis_plan", "plan", "analyses", "分析计划"),
    "primary_result": ("primary_result", "primary_analysis", "main_test_result", "主要结果对象"),
    "sample_size": ("sample_size", "analytic_n", "n_used", "n_analyzed", "分析样本量"),
    "units": ("units", "unit_information", "unit_map", "column_units", "单位"),
    "status": ("status", "analysis_status", "状态"),
}


def _resolve_alias(norm: str, description: str = "") -> Optional[str]:
    for canonical, names in _ALIASES.items():
        if norm in names:
            return canonical
    text = f"{norm} {_key(description)}"
    # Description-based matching only when the key itself was not an exact hit.
    if any(x in text for x in ("p_value", "pvalue", "p_val", "p值")) and "adjust" not in text:
        return "p_value"
    if any(x in text for x in ("effect_size", "effect size", "效应量")):
        return "effect_size"
    if any(x in text for x in ("confidence_interval", "confidence interval", "置信区间")):
        return "confidence_interval"
    if any(x in text for x in ("statistic", "统计量")) and "test" not in text.replace("statistic", ""):
        return "statistic"
    if any(x in text for x in ("degrees_of_freedom", "degrees of freedom", "自由度")):
        return "df"
    if any(x in text for x in ("clean", "清洗")) and any(x in text for x in ("data", "table", "dataset", "表", "数据")):
        return "cleaned_data"
    if any(x in text for x in ("descript", "描述统计", "summary statistic")):
        return "descriptive_statistics"
    if any(x in text for x in ("assumption", "假设")):
        return "assumptions"
    if any(x in text for x in ("missing", "缺失")):
        return "missing_values"
    if any(x in text for x in ("outlier", "异常")):
        return "outliers"
    if any(x in text for x in ("duplicate", "重复")):
        return "duplicates"
    if any(x in text for x in ("finding", "发现", "main result")):
        return "key_findings"
    if any(x in text for x in ("report", "报告")):
        return "report"
    if any(x in text for x in ("interpret", "conclusion", "解读", "结论")):
        return "interpretation"
    if any(x in text for x in ("variable", "column", "field", "变量", "字段")):
        return "variables"
    if any(x in text for x in ("artifact", "deliverable", "output", "产物")):
        return "outputs"
    if any(x in text for x in ("row", "sample size", "样本量", "行数")) and "clean" not in text:
        return "n_rows"
    if any(x in text for x in ("source", "provenance", "来源")):
        return "sources"
    if any(x in text for x in ("limitation", "uncertain", "局限", "不确定")):
        return "uncertainty"
    if any(x in text for x in ("figure", "chart", "plot", "图")):
        return "figures"
    return None


def suggest_contract_values(result: dict, contract: Any) -> tuple[dict[str, Any], list[str], dict[str,str]]:
    """Return (field->value, unresolved_fields, mapping_basis)."""
    values: dict[str, Any] = {}
    unresolved: list[str] = []
    basis: dict[str, str] = {}
    if not contract:
        return values, unresolved, basis
    props = _contract_properties(contract)
    names: list[str] = []
    if isinstance(contract, dict):
        if isinstance(contract.get("required"), list):
            names = [str(x) for x in contract["required"]]
        elif isinstance(contract.get("fields"), list):
            names = [str(x) if isinstance(x, str) else str(x.get("name") or x.get("field") or x.get("key"))
                     for x in contract["fields"] if isinstance(x, (str, dict))]
        elif isinstance(contract.get("required_fields"), list):
            names = [str(x) if isinstance(x, str) else str(x.get("name") or x.get("field") or x.get("key"))
                     for x in contract["required_fields"] if isinstance(x, (str, dict))]
        else:
            for n in props:
                names.append(str(n))
    elif isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                for k in ("name", "field", "key"):
                    if isinstance(item.get(k), str):
                        names.append(item[k]); break
    elif isinstance(contract, str):
        names = re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", contract)
    names = list(dict.fromkeys(n for n in names if n))
    ds = (result.get("datasets") or [{}])[0]
    audit = ds.get("audit") or {}
    schema = ds.get("schema") or []
    prim = _primary_result(result)
    p = (prim or {}).get("primary") or {}
    eff = _clean_result_effect(prim)
    est = _clean_result_estimate(prim)
    ci = _ci_from_result(prim)
    findings = _key_findings(result)
    summary_text = " ".join(str(f.get("interpretation") or "") for f in findings if f.get("status") == "ok").strip()
    if not summary_text:
        summary_text = str(result.get("status_reasons") or "No inferential result was produced; see data-quality audit and limitations.")[:2000]
    outputs = _artifact_map(result)
    # A useful stable top-level synthesis even when no contract asks for it.
    for field in names:
        if field in result and result[field] is not None:
            continue
        norm = _key(field)
        prop = props.get(field) or next((v for k, v in props.items() if _key(k) == norm), None)
        desc = ""
        if isinstance(prop, dict):
            desc = str(prop.get("description") or prop.get("title") or "")
        elif isinstance(prop, str):
            desc = prop
        alias = _resolve_alias(norm, desc)
        want = _prop_type(prop)
        value: Any = None
        found = False
        if alias == "summary":
            value = summary_text; found = True
        elif alias == "report":
            value = "report.md"; found = True
        elif alias == "cleaned_data":
            value = outputs.get("cleaned_data") or "cleaned.csv"; found = True
        elif alias == "descriptive_statistics":
            value = result.get("descriptive_statistics", {})
            found = True
        elif alias == "inferential_results":
            value = result.get("inferential_results", result.get("results", [])); found = True
        elif alias == "key_findings":
            value = findings; found = True
        elif alias == "assumptions":
            value = _assumptions_bundle(result); found = True
        elif alias == "outputs":
            value = outputs; found = True
        elif alias == "n_rows":
            # For a group/paired/correlation primary, report the raw dataset
            # row count.  Analysis-specific n remains available in evidence.
            value = audit.get("n_rows", len(ds.get("rows_in_primary_view", []) if isinstance(ds.get("rows_in_primary_view"), list) else [])); found = True
        elif alias == "cleaned_rows":
            value = ds.get("rows_in_primary_view"); found = value is not None
        elif alias == "variables":
            value = schema; found = True
        elif alias == "data_quality":
            value = audit; found = True
        elif alias == "missing_values":
            value = {"rows_with_any_missing": audit.get("rows_with_any_missing"), "row_missing_pct": audit.get("row_missing_pct"),
                     "per_column": [{"column": s.get("name"), "n_missing": s.get("n_missing"), "missing_pct": s.get("missing_pct")} for s in schema]}
            found = True
        elif alias == "outliers":
            value = audit.get("outlier_candidates", []); found = True
        elif alias == "duplicates":
            value = audit.get("duplicates", {}); found = True
        elif alias == "uncertainty":
            value = result.get("uncertainty", []); found = True
        elif alias == "sources":
            value = result.get("sources", []); found = True
        elif alias == "change_record":
            value = result.get("change_record", []); found = True
        elif alias == "artifacts":
            value = result.get("artifacts", []); found = True
        elif alias == "figures":
            value = [x for x in (ds.get("figures") or []) if str(x).lower().endswith((".png", ".svg", ".pdf"))]; found = True
        elif alias == "method":
            value = p.get("method") or (prim or {}).get("method"); found = bool(value)
        elif alias == "statistic":
            value = p.get("statistic"); found = value is not None
        elif alias == "df":
            value = p.get("df"); found = value is not None
        elif alias == "p_value":
            value = p.get("p_value"); found = value is not None
        elif alias == "effect_size":
            if want in {"string", "integer"}: value = (eff or {}).get("estimate") if want == "integer" else (eff or {}).get("name")
            else: value = eff
            found = eff is not None
        elif alias == "effect_sizes":
            value = []
            for r in result.get("results", []) or []:
                if not isinstance(r, dict) or r.get("status") != "ok":
                    continue
                p0 = r.get("primary") or {}
                for e in p0.get("effect_sizes", []) or []:
                    if isinstance(e, dict):
                        value.append({"id": r.get("id"), "dataset_id": r.get("dataset_id"), **e})
            found = bool(value)
        elif alias == "confidence_interval":
            value = ci; found = ci is not None
        elif alias == "confidence_intervals":
            value = []
            for r in result.get("results", []) or []:
                if not isinstance(r, dict) or r.get("status") != "ok":
                    continue
                p0 = r.get("primary") or {}
                for e in (p0.get("estimates", []) or []) + (p0.get("effect_sizes", []) or []):
                    if isinstance(e, dict) and isinstance(e.get("ci"), dict):
                        value.append({"id": r.get("id"), "dataset_id": r.get("dataset_id"),
                                      "estimand": e.get("name"), "estimate": e.get("estimate"), **e["ci"]})
            found = bool(value)
        elif alias == "interpretation":
            value = summary_text; found = True
        elif alias == "posthoc":
            value = (prim or {}).get("posthoc", {}); found = bool(value)
        elif alias == "group_statistics":
            value = (prim or {}).get("groups", []); found = bool(value)
        elif alias == "correlation":
            value = next((r for r in result.get("results", []) if r.get("type") == "correlation" and r.get("status") == "ok"), None)
            if value is None:
                value = next((r for r in ds.get("correlations", []) if r.get("status") == "ok"), None)
            found = value is not None
        elif alias == "regression":
            value = next((r for r in result.get("results", []) if r.get("type") == "ols_regression" and r.get("status") == "ok"), None)
            found = value is not None
        elif alias == "reproducibility":
            value = {"settings": result.get("settings"), "environment": result.get("environment"), "sources": result.get("sources")}
            found = True
        elif alias == "analysis_plan":
            value = result.get("applied_plan") or result.get("analysis_mode"); found = value is not None
        elif alias == "primary_result":
            value = (findings[0] if findings else None); found = value is not None
        elif alias == "sample_size":
            if prim is not None:
                value = prim.get("n_used") if "n_used" in prim else prim.get("n_pairs") if "n_pairs" in prim else prim.get("n_complete")
            if value is None:
                value = audit.get("n_rows")
            found = value is not None
        elif alias == "units":
            value = {s.get("name"): s.get("unit") for s in schema if s.get("name")}; found = bool(value)
        elif alias == "status":
            value = result.get("status"); found = True
        if found and value is not None:
            # If schema explicitly wants an array/object but our rich value is
            # another shape, preserve the computed object and record the type
            # mismatch instead of throwing away evidence.
            values[field] = value
            basis[field] = f"auto:{alias}"
        else:
            unresolved.append(field)
    return values, unresolved, basis


def status_for_contract(result: dict, contract: Any) -> Optional[str]:
    """Return a contract-enum-compatible status when the manifest demands one."""
    if not isinstance(contract, dict):
        return None
    props = _contract_properties(contract)
    prop = props.get("status") if isinstance(props, dict) else None
    enum = prop.get("enum") if isinstance(prop, dict) else None
    status = str(result.get("status") or "")
    if not isinstance(enum, list) or not enum or status in enum:
        return None
    mapping = {"ok": ["success", "completed", "complete", "passed", "pass"], "insufficient_evidence": ["partial", "incomplete", "blocked", "failed"]}
    for cand in mapping.get(status, [status]):
        if cand in enum:
            return cand
    return enum[0] if status == "ok" else None
