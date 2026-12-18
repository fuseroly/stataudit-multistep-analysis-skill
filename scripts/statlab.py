#!/usr/bin/env python3
"""StatAudit command line: discover real inputs, analyze, report, and validate.

Examples
--------
python statlab.py analyze --input /input --out /app/output --work /app/work
python statlab.py analyze --input /input --plan /app/work/plan.json --out /app/output
python statlab.py finalize --input /input/case.json --canonical result.json \
    --values contract_values.json --out result.json
python statlab.py validate-output --input /input/case.json --result result.json
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import math
import os
import platform
import re
import shutil
import sqlite3
import sys
import traceback
import warnings
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import numpy as np  # noqa: E402

try:
    import scipy  # noqa: E402
    from scipy import stats  # noqa: E402
except Exception as exc:  # pragma: no cover - exercised only in broken environments
    raise SystemExit("StatAudit requires NumPy and SciPy. Install requirements.txt; import error: " + repr(exc))

import statcore as core  # noqa: E402
try:
    import case_adapter as adapter  # noqa: E402
except Exception:  # the core engine remains usable without the manifest adapter
    adapter = None

TOOL = {"name": "StatAudit", "version": core.VERSION, "schema": "stataudit.result/v1"}
SUPPORTED_TABLE_EXT = {".csv", ".tsv", ".tab", ".jsonl", ".ndjson", ".data", ".dat", ".txt"}
DB_EXT = {".db", ".sqlite", ".sqlite3"}
INKNOWN_BINARY = {".xlsx", ".xls", ".parquet", ".feather", ".sav", ".dta"}


def json_safe(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [json_safe(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return json_safe(obj.tolist())
    if isinstance(obj, np.generic):
        obj = obj.item()
    if isinstance(obj, float) and not math.isfinite(obj):
        return None
    if isinstance(obj, Path):
        return str(obj)
    return obj


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(json_safe(obj), ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json_if_possible(path: Optional[Path]) -> Any:
    if path and path.exists() and path.is_file():
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            return None
    return None


def normalize_columns(raw_columns: Iterable[Any]) -> tuple[list[str], list[dict]]:
    used: Counter = Counter()
    out: list[str] = []
    ledger: list[dict] = []
    for i, raw in enumerate(raw_columns):
        original = "" if raw is None else str(raw)
        name = original.strip().lstrip("\ufeff")
        if not name:
            name = f"unnamed_col_{i + 1}"
        used[name] += 1
        final = name if used[name] == 1 else f"{name}__{used[name]}"
        out.append(final)
        if final != original:
            ledger.append({"position": i + 1, "original": original, "normalized": final})
    return out, ledger


def make_table(columns: list[Any], raw_rows: Iterable[Sequence[Any]], *, prefix: str = "") -> dict:
    cols, ledger = normalize_columns(columns)
    rows: list[dict] = []
    ragged = 0
    for i, vals in enumerate(raw_rows, start=1):
        vals = list(vals)
        if len(vals) != len(cols):
            ragged += 1
        if len(vals) < len(cols):
            vals += [None] * (len(cols) - len(vals))
        row = {"_row_id": f"{prefix}r{i:05d}"}
        for j, c in enumerate(cols):
            row[c] = vals[j]
        rows.append(row)
    return {"columns": cols, "rows": rows, "_parse_warnings": ({"column_name_ledger": ledger} if ledger else {}) |
            ({"ragged_rows_padded_or_truncated": ragged} if ragged else {})}


def decode_bytes(raw: bytes) -> tuple[str, str]:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise RuntimeError("Cannot decode text input")


def read_delimited(path: Path) -> dict:
    raw = path.read_bytes()
    text, enc = decode_bytes(raw)
    lines = text.splitlines()
    nonempty = [(i, line) for i, line in enumerate(lines) if line.strip()]
    if not nonempty:
        raise ValueError("empty tabular file")
    first = nonempty[0][1]
    ext = path.suffix.lower()
    if ext == ".tsv" or ext == ".tab":
        delim = "\t"
    elif ext in {".csv", ".data", ".dat", ".txt"}:
        try:
            delim = csv.Sniffer().sniff("\n".join(line for _, line in nonempty[:20]), delimiters=",\t;|").delimiter
        except csv.Error:
            delim = "\t" if "\t" in first else (";" if ";" in first else ",")
    else:
        delim = ","
    parsed = list(csv.reader(io.StringIO("\n".join(line for _, line in nonempty)), delimiter=delim))
    if len(parsed) < 1 or len(parsed[0]) < 2:
        raise ValueError("no multi-column header detected")
    if all(core.parse_number(v) is not None for v in parsed[0]):
        # Headerless numeric records (common for UCI .data files). Never execute a record as a header.
        table = make_table([f"var_{i + 1}" for i in range(len(parsed[0]))], parsed)
        table["_header_synthetic"] = True
    else:
        table = make_table(parsed[0], parsed[1:])
    table["_encoding"] = enc
    table["_delimiter"] = delim
    return table


def table_from_json_object(obj: Any, *, expect_table: bool = False) -> Optional[tuple[list[Any], list[Any]]]:
    """Return (columns, raw rows) only when the object has strong tabular shape."""
    if isinstance(obj, list):
        if obj and all(isinstance(r, dict) for r in obj):
            if len(obj) >= 1 and sum(bool(r) for r in obj) == len(obj):
                cols: list[str] = []
                for r in obj:
                    for k in r:
                        if str(k) not in cols:
                            cols.append(str(k))
                # A list of tiny {name,path} resource descriptors is not a table.
                keyset = {str(k).lower() for k in cols}
                if keyset <= {"name", "path", "type", "kind", "url", "description"} and not expect_table:
                    return None
                if len(cols) >= 2 or expect_table:
                    return cols, [[r.get(c) for c in cols] for r in obj]
        return None
    if not isinstance(obj, dict):
        return None
    cols = obj.get("columns") or obj.get("fields")
    rows = obj.get("rows") if "rows" in obj else obj.get("data") if "data" in obj else obj.get("records")
    if isinstance(cols, list) and isinstance(rows, list) and cols:
        if all(isinstance(r, dict) for r in rows):
            return cols, [[r.get(c) for c in cols] for r in rows]
        if all(isinstance(r, (list, tuple)) for r in rows):
            return cols, rows
    for key in ("data", "rows", "records"):
        candidate = obj.get(key)
        if isinstance(candidate, list) and candidate and all(isinstance(r, dict) for r in candidate):
            keys = {str(k) for r in candidate for k in r}
            if len(keys) >= 2:
                columns = list(candidate[0].keys())
                for r in candidate[1:]:
                    for k in r:
                        if k not in columns:
                            columns.append(k)
                return columns, [[r.get(c) for c in columns] for r in candidate]
    if expect_table and obj and all(isinstance(v, list) for v in obj.values()):
        lengths = {len(v) for v in obj.values()}
        if len(lengths) == 1 and next(iter(lengths)) >= 1 and len(obj) >= 2:
            n = next(iter(lengths))
            return list(obj.keys()), [[obj[c][i] for c in obj] for i in range(n)]
    return None


def read_jsonl(path: Path) -> dict:
    text, enc = decode_bytes(path.read_bytes())
    objs = []
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        val = json.loads(line)
        if not isinstance(val, dict):
            raise ValueError(f"JSONL record {i} is not an object")
        objs.append(val)
    shaped = table_from_json_object(objs, expect_table=True)
    if shaped is None:
        raise ValueError("no JSONL objects")
    table = make_table(shaped[0], shaped[1])
    table["_encoding"] = enc
    return table


def try_xlsx(path: Path) -> Optional[list[tuple[str, dict]]]:
    try:
        import pandas as pd
        sheets = pd.read_excel(path, sheet_name=None, dtype=object)
        out = []
        for name, df in sheets.items():
            out.append((f"sheet:{name}", make_table(list(df.columns), df.where(df.notna(), None).itertuples(index=False, name=None))))
        return out
    except Exception:
        return None


def extract_inline_tables(manifest: Any, *, filename: str = "case.json") -> list[tuple[str, dict]]:
    found: list[tuple[str, dict]] = []
    if not isinstance(manifest, dict):
        shaped = table_from_json_object(manifest)
        return [(f"root:{filename}", make_table(shaped[0], shaped[1]))] if shaped else []
    path: list[str] = []

    def walk(obj: Any, key: str = "") -> None:
        nonlocal path
        kl = key.lower()
        if isinstance(obj, dict):
            # A data-bearing record or column specification.
            shaped = None
            if any(k in obj for k in ("rows", "records")) and isinstance(obj.get("columns") or obj.get("fields"), list):
                shaped = table_from_json_object(obj, expect_table=True)
            elif kl in {"data", "dataset", "table"} and isinstance(obj.get("data"), list):
                shaped = table_from_json_object(obj, expect_table=True)
            if shaped is not None:
                label = ".".join(path + ([key] if key else [])) or "root"
                found.append((label, make_table(shaped[0], shaped[1], prefix=f"i{len(found) + 1}_")))
                return
            if any(x in kl for x in ("output_contract", "rubric", "grader", "answer_key")):
                return
            for k, v in obj.items():
                path.append(str(k))
                recognized = False
                vl = str(k).lower()
                dataish = any(tok in vl for tok in ("data", "rows", "records", "table", "observations", "samples", "dataset"))
                if isinstance(v, list) and v and all(isinstance(r, dict) for r in v):
                    shaped_inner = table_from_json_object(v, expect_table=True)
                    if shaped_inner is not None and (dataish or vl in {"records", "observations"}):
                        found.append((".".join(path), make_table(shaped_inner[0], shaped_inner[1], prefix=f"i{len(found) + 1}_")))
                        recognized = True
                elif isinstance(v, str) and dataish and "\n" in v and any(d in v.splitlines()[0] for d in (",", "\t", ";")):
                    try:
                        lines = [ln for ln in v.splitlines() if ln.strip()]
                        delim = "\t" if "\t" in lines[0] else (";" if ";" in lines[0] else ",")
                        parsed = list(csv.reader(lines, delimiter=delim))
                        if len(parsed) >= 2 and len(parsed[0]) >= 2:
                            found.append((".".join(path), make_table(parsed[0], parsed[1:], prefix=f"i{len(found) + 1}_") | {"_delimiter": delim}))
                            recognized = True
                    except Exception:
                        pass
                if not recognized and isinstance(v, dict):
                    walk(v, str(k))
                path.pop()
        # lists are handled by their parent keys; recursion into list containers is unnecessary

    for k, v in manifest.items():
        path.append(str(k))
        if isinstance(v, list) and v and all(isinstance(r, dict) for r in v):
            vl = str(k).lower()
            if any(tok in vl for tok in ("data", "rows", "records", "table", "observations", "samples")):
                shaped = table_from_json_object(v, expect_table=True)
                if shaped is not None:
                    found.append((str(k), make_table(shaped[0], shaped[1], prefix="i1_")))
        elif isinstance(v, dict):
            walk(v, str(k))
        path.pop()
    return found


def extract_units(manifest: Any) -> dict[str, str]:
    units: dict[str, str] = {}
    seen: set[int] = set()

    def put(col: Any, unit: Any) -> None:
        if isinstance(col, str) and isinstance(unit, str) and unit.strip() and col.strip():
            units.setdefault(col.strip(), unit.strip())

    def walk(obj: Any, depth: int = 0) -> None:
        if depth > 12 or obj is None:
            return
        if isinstance(obj, dict):
            oid = id(obj)
            if oid in seen:
                return
            seen.add(oid)
            for key in ("units", "unit_map", "column_units"):
                val = obj.get(key)
                if isinstance(val, dict):
                    for c, u in val.items():
                        put(c, u)
            # A mapping variable -> {unit: ...}.
            for c, val in obj.items():
                if isinstance(val, dict) and isinstance(val.get("unit"), str):
                    put(c, val["unit"])
            name = obj.get("name") or obj.get("column") or obj.get("variable")
            if isinstance(name, str) and isinstance(obj.get("unit"), str):
                put(name, obj["unit"])
            # Walk metadata containers but skip giant data arrays for speed.
            for k, v in obj.items():
                if k.lower() in {"rows", "records"} and isinstance(v, list):
                    continue
                if isinstance(v, (dict, list)):
                    walk(v, depth + 1)
        elif isinstance(obj, list):
            for v in obj[:5000]:
                if isinstance(v, (dict, list)):
                    walk(v, depth + 1)

    walk(manifest)
    return units


def extract_sql_queries(manifest: Any) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()

    def walk(obj: Any, context: str = "", depth: int = 0) -> None:
        if depth > 14:
            return
        if isinstance(obj, dict):
            for k, v in obj.items():
                kl = str(k).lower()
                if isinstance(v, str) and any(tok in kl for tok in ("sql", "query")) and re.match(r"^\s*(?:--[^\n]*\n\s*)*(select|with)\b", v, re.I):
                    if v not in seen:
                        seen.add(v)
                        out.append({"sql": v, "origin": (context + "." + str(k)).lstrip(".")})
                elif isinstance(v, (dict, list)) and kl not in {"output_contract", "rubric"}:
                    walk(v, (context + "." + str(k)).lstrip("."), depth + 1)
        elif isinstance(obj, list):
            for i, v in enumerate(obj[:500]):
                if isinstance(v, (dict, list)):
                    walk(v, f"{context}[{i}]", depth + 1)

    walk(manifest)
    return out


def is_readonly_sql(sql: str) -> bool:
    s = re.sub(r"--[^\n]*", "", sql)
    s = re.sub(r"/\*.*?\*/", "", s, flags=re.S).strip()
    if not re.match(r"^(select|with)\b", s, re.I):
        return False
    # Reject multiple statements and mutating keywords outside quoted literals (conservative).
    body = s.rstrip().rstrip(";")
    if ";" in body:
        return False
    if re.search(r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|pragma|vacuum|reindex)\b", body, re.I):
        return False
    return True


def discover_inputs(input_path: Path, manifest_path: Optional[Path], manifest: Any) -> tuple[list[dict], list[str], list[dict]]:
    tables: list[dict] = []
    notes: list[dict] = []
    seen_paths: set[Path] = set()
    root = input_path if input_path.is_dir() else input_path.parent
    files: list[Path] = []
    if input_path.is_file():
        files.append(input_path)
    # A single-file input means exactly that file; never recurse through its parent directory.
    if input_path.is_dir():
        for p in sorted(root.rglob("*")):
            if p.is_file() and not any(part.startswith(".") for part in p.relative_to(root).parts):
                rp = p.resolve()
                if rp not in {x.resolve() for x in files}:
                    files.append(p)
    manifest_resolved = manifest_path.resolve() if manifest_path and manifest_path.exists() else None
    units = extract_units(manifest)
    inline = extract_inline_tables(manifest, filename=manifest_path.name if manifest_path else "case.json")
    for label, tab in inline:
        digest = sha256_bytes(json.dumps(tab["rows"], sort_keys=True, ensure_ascii=False, default=str).encode("utf-8"))
        tables.append({"dataset_id": f"ds_inline_{core.slug(label.split('.')[-1])}_{digest[:8]}", "label": label,
                       "source": {"path": str(manifest_path or input_path), "relative_path": (manifest_path.name if manifest_path else input_path.name),
                                  "format": "inline_json", "sha256": digest, "member": label},
                       "columns": tab["columns"], "rows": tab["rows"], "_parse_warnings": tab.get("_parse_warnings", {}),
                       "_encoding": "json", "_units": units})
    # Regular files (including manifest itself if it contains a table list).
    for p in files:
        if not p.exists() or not p.is_file():
            continue
        ext = p.suffix.lower()
        rp = p.resolve()
        if rp in seen_paths:
            continue
        seen_paths.add(rp)
        raw_hash = sha256_file(p)
        rel = str(p.relative_to(root)) if p.is_relative_to(root) else p.name
        try:
            if ext in {".csv", ".tsv", ".tab", ".jsonl", ".ndjson", ".data", ".dat"} or (ext == ".txt" and p != manifest_resolved):
                if ext == ".jsonl" or ext == ".ndjson":
                    tab = read_jsonl(p)
                else:
                    if ext == ".txt":
                        first = next((ln for ln in p.read_text(encoding="utf-8-sig", errors="ignore").splitlines() if ln.strip()), "")
                        if not any(d in first for d in (",", "\t", ";")):
                            continue
                    tab = read_delimited(p)
                stem = core.slug(p.stem)
                tables.append({"dataset_id": f"ds_{stem}_{raw_hash[:8]}", "label": p.name,
                               "source": {"path": str(p), "relative_path": rel, "format": ext.lstrip("."), "sha256": raw_hash,
                                          "encoding": tab.pop("_encoding", None), "delimiter": tab.pop("_delimiter", None),
                                          "header_inferred": False if tab.get("_header_synthetic") else True,
                                          "synthetic_column_names": bool(tab.get("_header_synthetic"))},
                               "columns": tab["columns"], "rows": tab["rows"], "_parse_warnings": tab.get("_parse_warnings", {}), "_units": units})
            elif ext == ".json":
                obj = json.loads(p.read_text(encoding="utf-8-sig"))
                if rp == manifest_resolved:
                    # Already handled as manifest; only use it if it itself is a pure tabular list.
                    if not inline:
                        shaped = table_from_json_object(obj)
                        if shaped is not None and not isinstance(obj, dict) or (isinstance(obj, dict) and ("columns" in obj and "rows" in obj)):
                            if shaped:
                                tab = make_table(shaped[0], shaped[1])
                                tables.append({"dataset_id": f"ds_{core.slug(p.stem)}_{raw_hash[:8]}", "label": p.name,
                                               "source": {"path": str(p), "relative_path": rel, "format": "json", "sha256": raw_hash},
                                               "columns": tab["columns"], "rows": tab["rows"], "_units": units})
                    continue
                shaped = table_from_json_object(obj, expect_table=True)
                if shaped is not None:
                    tab = make_table(shaped[0], shaped[1])
                    tables.append({"dataset_id": f"ds_{core.slug(p.stem)}_{raw_hash[:8]}", "label": p.name,
                                   "source": {"path": str(p), "relative_path": rel, "format": "json", "sha256": raw_hash},
                                   "columns": tab["columns"], "rows": tab["rows"], "_units": units})
                elif isinstance(obj, dict):
                    # Additional material manifests may hold CSV text or inline rows.
                    for label, tab in extract_inline_tables(obj, filename=p.name):
                        dhash = sha256_bytes(json.dumps(tab["rows"], ensure_ascii=False, default=str).encode())
                        tables.append({"dataset_id": f"ds_{core.slug(p.stem)}_{dhash[:8]}", "label": label,
                                       "source": {"path": str(p), "relative_path": rel, "format": "json", "sha256": raw_hash, "member": label},
                                       "columns": tab["columns"], "rows": tab["rows"], "_parse_warnings": tab.get("_parse_warnings", {}), "_units": units})
            elif ext in DB_EXT:
                db_tables, db_notes = read_sqlite(p, raw_hash, rel)
                tables.extend(db_tables)
                notes.extend(db_notes)
            elif ext in INKNOWN_BINARY:
                notes.append({"path": rel, "kind": "unsupported_or_optional_binary", "message": f"{ext} file was not parsed by the dependency-light reader. Convert to CSV/JSON or install/read it explicitly with the official task resources."})
            elif ext in {".md", ".yaml", ".yml", ".py", ".r", ".toml", ".ini", ".cfg", ".rst"}:
                continue
            else:
                notes.append({"path": rel, "kind": "unrecognized_file", "message": f"File extension {ext or '(none)'} was left unmodified and not treated as data."})
        except Exception as exc:
            notes.append({"path": rel, "kind": "read_error", "message": type(exc).__name__ + ": " + str(exc)})
    # .sql files: execute in read-only mode on every SQLite database.
    sql_files = [p for p in files if p.suffix.lower() == ".sql"]
    queries = extract_sql_queries(manifest)
    for p in sql_files:
        try:
            text = p.read_text(encoding="utf-8-sig").strip()
            if text:
                queries.append({"sql": text, "origin": p.name})
        except Exception as exc:
            notes.append({"path": p.name, "kind": "sql_read_error", "message": str(exc)})
    db_infos = [(p, next((t["source"] for t in tables if t["source"].get("path") == str(p) and t["source"].get("format") == "sqlite"), None)) for p in files if p.suffix.lower() in DB_EXT]
    for p, src in db_infos:
        if not src:
            continue
        for qi, q in enumerate(queries, 1):
            if not is_readonly_sql(q["sql"]):
                notes.append({"path": p.name, "kind": "sql_rejected", "message": f"Only one read-only SELECT/WITH statement is executed. Query {qi} from {q.get('origin')} was not executed."})
                continue
            try:
                con = sqlite3.connect(str(p))
                con.execute("PRAGMA query_only = ON")
                cur = con.execute(q["sql"])
                cols = [d[0] for d in cur.description or []]
                raw_rows = cur.fetchall()
                con.close()
                if not cols:
                    raise ValueError("query returned no columns")
                tab = make_table(cols, raw_rows, prefix="q")
                qhash = sha256_bytes(q["sql"].encode("utf-8"))[:8]
                tables.append({"dataset_id": f"ds_{core.slug(p.stem)}_query{qi}_{qhash}", "label": f"{p.name}: query {qi}",
                               "source": {"path": str(p), "relative_path": str(p.relative_to(root)) if p.is_relative_to(root) else p.name,
                                          "format": "sqlite_query", "sha256": src.get("sha256"), "query": q["sql"], "query_origin": q.get("origin")},
                               "columns": tab["columns"], "rows": tab["rows"], "_parse_warnings": tab.get("_parse_warnings", {}), "_units": units})
            except Exception as exc:
                notes.append({"path": p.name, "kind": "query_failed", "origin": q.get("origin"),
                              "sql": q["sql"], "error": type(exc).__name__ + ": " + str(exc),
                              "handling": "Recorded as a query failure; no result was invented. Other datasets remain usable."})
    # If only inline tables exist, keep input_path as proper root.
    return tables, [], notes


def read_sqlite(path: Path, raw_hash: str, rel: str) -> tuple[list[dict], list[dict]]:
    tables: list[dict] = []
    notes: list[dict] = []
    con = sqlite3.connect(str(path))
    con.execute("PRAGMA query_only = ON")
    try:
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall()]
        for name in names:
            qname = '"' + name.replace('"', '""') + '"'
            info = con.execute(f"PRAGMA table_info({qname})").fetchall()
            cols = [r[1] for r in info]
            raw_rows = con.execute(f"SELECT * FROM {qname}").fetchall()
            if not cols:
                notes.append({"path": rel, "table": name, "kind": "table_without_columns"})
                continue
            tab = make_table(cols, raw_rows, prefix="r")
            tables.append({"dataset_id": f"ds_{core.slug(path.stem)}_{core.slug(name)}_{raw_hash[:6]}",
                           "label": f"{path.name} / {name}",
                           "source": {"path": str(path), "relative_path": rel, "format": "sqlite", "sha256": raw_hash,
                                      "table": name, "sqlite_declared_types": [{"name": r[1], "type": r[2]} for r in info]},
                           "columns": tab["columns"], "rows": tab["rows"], "_parse_warnings": tab.get("_parse_warnings", {}), "_units": {}})
    finally:
        con.close()
    return tables, notes


def duplicate_key(row: dict, columns: list[str]) -> tuple:
    return tuple(core.as_text(row.get(c)) for c in columns)


def audit_table(table: dict) -> tuple[list[dict], dict, dict[str, dict]]:
    """Profile raw values and retain row-level evidence. No row is removed here."""
    rows, columns = table["rows"], table["columns"]
    schema = core.infer_schema(table, table.get("_units", {}))
    row_flags: dict[str, dict] = {r["_row_id"]: {"row_id": r["_row_id"], "any_missing": False, "numeric_invalid": [], "duplicates_exact": False} for r in rows}
    by_col: list[dict] = []
    # Missing and invalid flags.
    for s in schema:
        c = s["name"]
        miss_ids, invalid_ids = [], []
        for r in rows:
            rid = r["_row_id"]
            raw = r.get(c)
            if core.is_missing(raw):
                miss_ids.append(rid)
                row_flags[rid]["any_missing"] = True
            elif s["role"] == "numeric" and core.parse_number(raw) is None:
                invalid_ids.append(rid)
                row_flags[rid]["numeric_invalid"].append(c)
        by_col.append({"name": c, "role": s["role"], "n_missing": len(miss_ids), "missing_pct": s["missing_pct"],
                       "missing_row_ids_first50": miss_ids[:50], "invalid_numeric_count": len(invalid_ids),
                       "invalid_numeric_row_ids_first50": invalid_ids[:50]})
    # Exact full-row duplicates, with a transparent policy.
    groups: dict[tuple, list[str]] = {}
    for r in rows:
        groups.setdefault(duplicate_key(r, columns), []).append(r["_row_id"])
    dup_groups = [ids for ids in groups.values() if len(ids) > 1]
    for ids in dup_groups:
        for rid in ids:
            row_flags[rid]["duplicates_exact"] = True
    dup_extra = sum(len(g) - 1 for g in dup_groups)
    # Distribution-tail flags per numeric column. These are candidates, not automatic errors.
    outliers: list[dict] = []
    for s in schema:
        c = s["name"]
        if s["role"] != "numeric":
            continue
        vals, ids, _ = core.numeric_column(table, c)
        if len(vals) == 0:
            continue
        q = core.quantiles_tukey_1_5(vals)
        mad = float(np.median(np.abs(vals - np.median(vals))))
        mild_ids, extreme_ids, robust_ids = [], [], []
        for x, rid in zip(vals, ids):
            if x < q["lower_fence_1_5"] or x > q["upper_fence_1_5"]:
                mild_ids.append(rid)
                row_flags[rid].setdefault("outlier_tukey_columns", []).append(c)
                if x < q["lower_fence_3"] or x > q["upper_fence_3"]:
                    extreme_ids.append(rid)
                    row_flags[rid].setdefault("outlier_extreme_columns", []).append(c)
            if mad > 0 and abs(0.6744897501960817 * (x - np.median(vals)) / mad) > 3.5:
                robust_ids.append(rid)
                row_flags[rid].setdefault("outlier_modified_z_columns", []).append(c)
        outliers.append({
            "column": c, "n_valid_numeric": len(vals), "method": "Tukey 1.5*IQR and 3*IQR fences plus modified z > 3.5 (MAD)",
            "q1": q["q1"], "q3": q["q3"], "iqr": q["iqr"], "lower_fence_1_5": q["lower_fence_1_5"],
            "upper_fence_1_5": q["upper_fence_1_5"], "lower_fence_3": q["lower_fence_3"], "upper_fence_3": q["upper_fence_3"],
            "mad_raw": mad, "n_outside_1_5_iqr": len(mild_ids), "n_outside_3_iqr": len(extreme_ids),
            "n_modified_z_gt_3_5": len(robust_ids),
            "outside_1_5_iqr_row_ids_first50": mild_ids[:50], "modified_z_row_ids_first50": robust_ids[:50],
            "handling": "Flag and retain; tail observations are not presumed to be measurement errors. Statistical sensitivity is reported through alternative methods.",
        })
    rows_any_missing = sum(f["any_missing"] for f in row_flags.values())
    audit = {
        "n_rows": len(rows), "n_columns": len(columns),
        "rows_complete_for_raw_missing_tokens": len(rows) - rows_any_missing,
        "rows_with_any_missing": rows_any_missing, "row_missing_pct": round(100 * rows_any_missing / len(rows), 6) if rows else 0.0,
        "complete_row_analysis_note": "Analyses use available valid values per stated variable(s); n_used is reported for every result. No global zero-fill or silent row deletion is performed.",
        "missing_mechanism": "Cannot be identified from observed values alone; MCAR/MAR/MNAR is not assumed. Consult provenance or collect missingness context.",
        "duplicates": {"definition": "Exact equality of normalized text representations across every input column.",
                       "policy": "Retain all records and flag exact duplicates by default. Identical measurements can be genuine distinct observations; only a validated key or explicit plan policy can justify deletion.",
                       "n_duplicate_groups": len(dup_groups), "n_extra_duplicate_rows": dup_extra,
                       "groups_row_ids_first200": dup_groups[:200]},
        "per_column": by_col, "outlier_candidates": outliers,
        "unit_warning": "Units come only from supplied metadata; 'not specified' is unresolved and must not be guessed from magnitude.",
    }
    return schema, audit, row_flags


def write_row_quality(path: Path, table: dict, row_flags: dict[str, dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = ["row_id", "any_missing", "numeric_invalid_columns", "exact_duplicate_member",
              "outlier_tukey_columns", "outlier_extreme_columns", "outlier_modified_z_columns"]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for r in table["rows"]:
            flag = row_flags[r["_row_id"]]
            w.writerow({"row_id": flag["row_id"], "any_missing": str(flag["any_missing"]).lower(),
                        "numeric_invalid_columns": "|".join(flag["numeric_invalid"]),
                        "exact_duplicate_member": str(flag["duplicates_exact"]).lower(),
                        "outlier_tukey_columns": "|".join(flag.get("outlier_tukey_columns", [])),
                        "outlier_extreme_columns": "|".join(flag.get("outlier_extreme_columns", [])),
                        "outlier_modified_z_columns": "|".join(flag.get("outlier_modified_z_columns", []))})


def raw_snapshot_csv(path: Path, table: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(table["columns"])
        for r in table["rows"]:
            w.writerow([core.as_text(r.get(c)) if not core.is_missing(r.get(c)) else "" for c in table["columns"]])


def apply_duplicate_policy(table: dict, policy: str) -> tuple[dict, list[dict]]:
    aliases = {"retain": "retain", "flag_only": "retain", "drop_exact": "drop_exact",
               "drop_exact_duplicates": "drop_exact", "deduplicate_exact": "drop_exact"}
    norm = aliases.get(str(policy).lower())
    if norm is None:
        raise ValueError("Unsupported duplicate_policy; use 'retain' (default) or 'drop_exact'.")
    ledger: list[dict] = []
    if norm == "retain":
        return table, ledger
    seen: set[tuple] = set()
    kept = []
    removed = []
    for r in table["rows"]:
        key = duplicate_key(r, table["columns"])
        if key in seen:
            removed.append(r["_row_id"])
        else:
            seen.add(key)
            kept.append(r)
    ledger.append({"action": "drop_exact_duplicate_rows", "rule": "Keep first occurrence; equality over all original columns.",
                   "rows_before": len(table["rows"]), "rows_after": len(kept), "rows_removed": len(removed),
                   "removed_row_ids": removed})
    return dict(table, rows=kept), ledger


def write_cleaned_csv(path: Path, table: dict, schema: list[dict]) -> None:
    roles = {s["name"]: s["role"] for s in schema}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(table["columns"])
        for r in table["rows"]:
            out = []
            for c in table["columns"]:
                raw = r.get(c)
                if core.is_missing(raw):
                    out.append("")
                elif roles.get(c) == "numeric" and core.parse_number(raw) is not None:
                    out.append(format(core.parse_number(raw), ".17g"))
                else:
                    out.append(core.as_text(raw))
            w.writerow(out)


def write_categorical_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def fmt_num(x: Any, digits: int = 4) -> str:
    v = core.finite_number(x)
    if v is None:
        return "NA"
    if v == 0:
        return "0"
    if abs(v) >= 1e5 or abs(v) < 1e-3:
        return f"{v:.{digits - 1}e}"
    return f"{v:.{digits}g}"


def fmt_p(p: Any) -> str:
    v = core.finite_number(p)
    if v is None:
        return "undefined"
    if v == 0:
        return "<1e-300 (underflow at reported precision)"
    if v < 1e-4:
        return f"{v:.3e}"
    return f"{v:.6g}"


def ci_text(ci: Optional[dict], digits: int = 4) -> str:
    if not ci:
        return "CI unavailable"
    return f"{100 * ci.get('level', 0.95):g}% CI [{fmt_num(ci.get('low'), digits)}, {fmt_num(ci.get('high'), digits)}]"


def effect_text(e: dict) -> str:
    t = f"{e.get('name', e.get('symbol'))} = {fmt_num(e.get('estimate'))}"
    if e.get("ci"):
        t += f", {ci_text(e['ci'])}"
    if e.get("magnitude_heuristic"):
        t += f" ({e['magnitude_heuristic']} by conventional heuristic only)"
    return t


def _meaningful_nonfinite(o: Any) -> list[str]:
    bad: list[str] = []
    def walk(x: Any, path: str) -> None:
        if isinstance(x, float) and not math.isfinite(x):
            bad.append(path)
        elif isinstance(x, dict):
            for k, v in x.items():
                walk(v, path + "." + str(k))
        elif isinstance(x, list):
            for i, v in enumerate(x):
                walk(v, f"{path}[{i}]")
    walk(o, "$")
    return bad


def interpretation_group(res: dict, outcome: str, group: str, alpha: float, unit: str) -> str:
    if res.get("status") != "ok" or not res.get("primary"):
        return "No inferential conclusion: " + str(res.get("reason", "analysis unavailable")) + " Descriptive evidence remains reportable."
    p = res["primary"]
    short = p.get("method_short")
    sig = p.get("p_value") is not None and p["p_value"] < alpha
    verdict = (f"At the prespecified two-sided alpha={alpha:g}, reject the null hypothesis." if sig else
               f"At the prespecified two-sided alpha={alpha:g}, do not reject the null hypothesis; this is not evidence that groups are equivalent.")
    u = "" if unit == "not specified" else f" {unit}"
    if short in {"student_t", "welch_t"}:
        md = next((x for x in p.get("estimates", []) if x.get("name") == "mean_difference"), None)
        g = next((x for x in p.get("effect_sizes", []) if x.get("symbol") == "g"), None)
        groups = res.get("groups", [])
        g1 = groups[0]["group"] if groups else "group 1"
        g2 = groups[1]["group"] if len(groups) > 1 else "group 2"
        txt = (f"{p['method']} gave t({fmt_num(p.get('df'), 6)})={fmt_num(p.get('statistic'))}, p={fmt_p(p.get('p_value'))}. "
               f"Estimated mean difference ({g1} minus {g2}) = {fmt_num(md.get('estimate') if md else None)}{u}, {ci_text(md.get('ci') if md else None)}.")
        if g:
            txt += f" Standardized effect: {effect_text(g)}; direction is {g.get('direction')}."
        txt += f" {verdict} The mean-difference interval concerns the average effect, not individual values. Practical importance requires a domain threshold."
        return txt
    if short == "mann_whitney":
        rb = next((x for x in p.get("effect_sizes", []) if x.get("symbol") == "r_rb"), None)
        hl = next((x for x in p.get("estimates", []) if x.get("name") == "hodges_lehmann_location_shift"), None)
        groups = res.get("groups", [])
        g1 = groups[0]["group"] if groups else "group 1"
        g2 = groups[1]["group"] if len(groups) > 1 else "group 2"
        txt = (f"{p['method']} gave U={fmt_num(p.get('statistic'))}, p={fmt_p(p.get('p_value'))}. "
               f"The rank-biserial correlation is {fmt_num(rb.get('estimate') if rb else None)} ({ci_text(rb.get('ci') if rb else None)}); "
               f"positive values mean {g1} tends to exceed {g2} more often. ")
        if hl:
            txt += f"Hodges-Lehmann pairwise-difference shift = {fmt_num(hl.get('estimate'))}{u} ({ci_text(hl.get('ci'))}). "
        txt += f"{verdict} This rank test concerns stochastic ordering/distribution shift, not a pure median test unless shape assumptions also hold."
        return txt
    # Multi-group omnibus.
    effects = p.get("effect_sizes", [])
    txt = f"{p['method']} gave {p.get('statistic_name')}={fmt_num(p.get('statistic'))}, df={p.get('df')}, p={fmt_p(p.get('p_value'))}."
    if effects:
        txt += " Effect sizes: " + "; ".join(effect_text(e) for e in effects[:2]) + "."
    txt += f" {verdict}"
    ph = res.get("posthoc", {})
    comps = ph.get("comparisons", [])
    if comps:
        sigadj = [c for c in comps if c.get("p_value_adjusted") is not None and c["p_value_adjusted"] < alpha]
        txt += f" Prespecified follow-up: {ph.get('method')}. "
        if sigadj:
            txt += f" {len(sigadj)} of {len(comps)} pairwise contrasts have adjusted p<{alpha:g}: " + "; ".join(
                f"{c['group_1']} vs {c['group_2']} (adjusted p={fmt_p(c['p_value_adjusted'])}, {c['test']})" for c in sigadj[:6]) + "."
        else:
            txt += f" None of the {len(comps)} pairwise contrasts reaches adjusted p<{alpha:g}; do not promote unadjusted pairwise p-values."
        txt += " Omnibus significance (if present) means at least one group differs in the tested location/distribution; it does not identify every pair or prove practical importance."
    return txt


def result_skeleton(rid: str, rtype: str, dataset_id: str, **kwargs: Any) -> dict:
    return {"id": rid, "type": rtype, "dataset_id": dataset_id, **kwargs}


def analyze_group(
    table: dict, schema: list[dict], dataset_id: str, outcome: str, group: str, *,
    alpha: float = 0.05, seed: int = core.DEFAULT_SEED, B: int = core.DEFAULT_B,
    requested: str = "auto", question: Optional[str] = None, rid: Optional[str] = None,
    include_levels: Optional[list[str]] = None, level_order: Optional[list[str]] = None,
) -> dict:
    smap = {s["name"]: s for s in schema}
    rid = rid or f"group__{core.slug(outcome)}__by__{core.slug(group)}"
    base = result_skeleton(rid, "group_comparison", dataset_id, outcome=outcome, group=group,
                           question=question or f"Is {outcome} distributed differently across levels of {group}?",
                           unit=smap.get(outcome, {}).get("unit", "not specified"), alpha=alpha)
    if outcome not in smap or group not in smap:
        return base | {"status": "insufficient_evidence", "reason": "Outcome or grouping column does not exist."}
    if smap[outcome]["role"] != "numeric":
        return base | {"status": "insufficient_evidence", "reason": f"Outcome {outcome!r} was not inferred as numeric (role={smap[outcome]['role']}). A different analysis type may be required."}
    levels = core.ordered_levels([r.get(group) for r in table["rows"]])
    if include_levels:
        wanted = [str(x) for x in include_levels]
        present = set(levels)
        levels = [x for x in wanted if x in present]
    if level_order:
        order = {str(x): i for i, x in enumerate(level_order)}
        levels = sorted(levels, key=lambda x: (order.get(str(x), len(order)), str(x)))
    if len(levels) < 2:
        return base | {"status": "insufficient_evidence", "reason": "Fewer than two observed groups."}
    if len(levels) > 30:
        return base | {"status": "insufficient_evidence", "reason": f"{len(levels)} groups exceeds the supported small-group comparison limit (30). Model a categorical predictor differently or collapse pre-specified groups."}
    arrays: list[np.ndarray] = []
    summaries, group_rows, excluded = [], [], {"group_missing_rows": 0, "outcome_missing_rows": 0,
                                                "outcome_invalid_numeric_rows": 0, "outcome_missing_within_valid_groups": 0}
    for lev in levels:
        vals: list[float] = []
        n_group_missing = n_missing = n_invalid = 0
        for r in table["rows"]:
            if core.is_missing(r.get(group)):
                if core.as_text(r.get(group)) == "":
                    # Count every row whose group is missing once below.
                    pass
                continue
            if core.as_text(r.get(group)) != lev:
                continue
            raw = r.get(outcome)
            if core.is_missing(raw):
                n_missing += 1
            else:
                v = core.parse_number(raw)
                if v is None:
                    n_invalid += 1
                else:
                    vals.append(v)
        arr = np.asarray(vals, dtype=float)
        arrays.append(arr)
        d = core.describe_values(arr, alpha)
        summaries.append({"group": lev, "unit": base["unit"], **d, "n_excluded_outcome_missing": n_missing,
                          "n_excluded_outcome_invalid": n_invalid})
        excluded["outcome_missing_within_valid_groups"] += n_missing
        excluded["outcome_invalid_numeric_rows"] += n_invalid
    excluded["group_missing_rows"] = sum(core.is_missing(r.get(group)) for r in table["rows"])
    base["groups"] = summaries
    base["n_rows_in_view"] = len(table["rows"])
    base["n_used"] = sum(len(a) for a in arrays)
    base["n_excluded"] = excluded
    if include_levels:
        base["requested_levels"] = [str(x) for x in include_levels]
    base["exclusions_note"] = "Available-case analysis for this outcome and grouping only; excluded counts are explicit. Missing outcomes are not zero-filled or imputed."
    if len(arrays) == 2:
        inf = core.two_group_inference(arrays[0], arrays[1], alpha=alpha, seed=seed, B=B, requested=requested)
    else:
        inf = core.multi_group_inference(arrays, levels, alpha=alpha, seed=seed, B=B, requested=requested)
    base.update(inf)
    base["interpretation"] = interpretation_group(base, outcome, group, alpha, base["unit"])
    base["plot_suggestion"] = "Boxplots with jittered individual observations for a small number of independent groups; show n per group and do not imply a causal ordering."
    return base


def analyze_paired(
    table: dict, schema: list[dict], dataset_id: str, col1: str, col2: str, *,
    alpha: float = 0.05, seed: int = core.DEFAULT_SEED, B: int = core.DEFAULT_B,
    requested: str = "auto", question: Optional[str] = None, rid: Optional[str] = None,
) -> dict:
    smap = {s["name"]: s for s in schema}
    rid = rid or f"paired__{core.slug(col1)}__vs__{core.slug(col2)}"
    base = result_skeleton(rid, "paired_comparison", dataset_id, outcome_1=col1, outcome_2=col2,
                           question=question or f"Do paired measurements {col1} and {col2} differ?",
                           unit_1=smap.get(col1, {}).get("unit", "not specified"),
                           unit_2=smap.get(col2, {}).get("unit", "not specified"), alpha=alpha)
    if col1 not in smap or col2 not in smap:
        return base | {"status": "insufficient_evidence", "reason": "A requested column does not exist."}
    if smap[col1]["role"] != "numeric" or smap[col2]["role"] != "numeric":
        return base | {"status": "insufficient_evidence", "reason": "Both paired outcomes must be numeric."}
    xs, ys = [], []
    ex = Counter()
    for r in table["rows"]:
        raw1, raw2 = r.get(col1), r.get(col2)
        m1, m2 = core.is_missing(raw1), core.is_missing(raw2)
        if m1 or m2:
            ex["excluded_missing_x_or_y"] += 1
            continue
        v1, v2 = core.parse_number(raw1), core.parse_number(raw2)
        if v1 is None or v2 is None:
            ex["excluded_invalid_numeric_x_or_y"] += 1
            continue
        xs.append(v1)
        ys.append(v2)
    x, y = np.asarray(xs), np.asarray(ys)
    base.update({"n_pairs_requested_rows": len(table["rows"]), "n_pairs": len(x), "n_excluded": dict(ex),
                 "summaries": {"x": core.describe_values(x, alpha), "y": core.describe_values(y, alpha),
                               "paired_difference_x_minus_y": core.describe_values(x - y, alpha) if len(x) else {"n": 0}},
                 "exclusions_note": "Only rows valid on both measurements enter this complete-pair analysis. Pairing by row position must be confirmed against the data dictionary; unequal units make raw differences uninterpretable without conversion."})
    if base["unit_1"] != base["unit_2"] or base["unit_1"] == "not specified":
        base["warnings"] = ["The two columns have different or unresolved units; raw differences/standardization may not be meaningful without a documented conversion."]
    inf = core.paired_inference(x, y, alpha=alpha, seed=seed, B=B, requested=requested)
    base.update(inf)
    if base.get("status") == "ok":
        p = base["primary"]
        sig = p.get("p_value") is not None and p["p_value"] < alpha
        verdict = "reject the null of zero paired difference" if sig else "do not reject the null; this is not proof of equivalence"
        est = p.get("estimates", [{}])[0]
        base["interpretation"] = (f"{p['method']} gave {p.get('statistic_name')}={fmt_num(p.get('statistic'))}, p={fmt_p(p.get('p_value'))}. "
                                  f"Key estimate = {fmt_num(est.get('estimate'))} ({ci_text(est.get('ci'))}); "
                                  + "; ".join(effect_text(e) for e in p.get("effect_sizes", [])) + f". At alpha={alpha:g}, {verdict}. "
                                  "Positive direction is column 1 minus column 2. The paired analysis addresses within-row changes only if the row pairing and temporal ordering are valid.")
    else:
        base["interpretation"] = "No paired-test conclusion: " + str(base.get("reason"))
    base["plot_suggestion"] = "Paired slope/line plot when pairing identity is known; otherwise do not visually imply paired trajectories."
    return base


def analyze_correlation(
    table: dict, schema: list[dict], dataset_id: str, x_col: str, y_col: str, *,
    alpha: float = 0.05, seed: int = core.DEFAULT_SEED, B: int = core.DEFAULT_B,
    requested: str = "auto", question: Optional[str] = None, rid: Optional[str] = None,
) -> dict:
    smap = {s["name"]: s for s in schema}
    rid = rid or f"correlation__{core.slug(x_col)}__{core.slug(y_col)}"
    base = result_skeleton(rid, "correlation", dataset_id, variable_x=x_col, variable_y=y_col,
                           question=question or f"Are {x_col} and {y_col} associated across observations?", alpha=alpha)
    if x_col not in smap or y_col not in smap or x_col == y_col:
        return base | {"status": "insufficient_evidence", "reason": "Two distinct existing numeric columns are required."}
    if smap[x_col]["role"] != "numeric" or smap[y_col]["role"] != "numeric":
        return base | {"status": "insufficient_evidence", "reason": "Both correlation variables must be numeric."}
    xs, ys = [], []
    ex = Counter()
    for r in table["rows"]:
        a, b = r.get(x_col), r.get(y_col)
        if core.is_missing(a) or core.is_missing(b):
            ex["excluded_missing_either"] += 1
            continue
        va, vb = core.parse_number(a), core.parse_number(b)
        if va is None or vb is None:
            ex["excluded_invalid_numeric_either"] += 1
            continue
        xs.append(va); ys.append(vb)
    x, y = np.asarray(xs, dtype=float), np.asarray(ys, dtype=float)
    inf = core.correlation_inference(x, y, alpha=alpha, seed=seed, B=B, requested=requested)
    base.update(inf)
    base["n_rows_in_view"] = len(table["rows"])
    base["n_excluded"] = dict(ex)
    base["exclusions_note"] = "Pairwise complete observations for these two variables only; no value imputed."
    if base.get("status") == "ok":
        p = base["primary"]
        e = p["effect_sizes"][0]
        sig = p["p_value"] < alpha
        base["interpretation"] = (f"{p['method']} on n={len(x)} complete pairs: {p.get('statistic_name')}={fmt_num(p.get('statistic'))}, p={fmt_p(p.get('p_value'))}; "
                                  f"{effect_text(e)}. " + ("The two-sided association test rejects zero association at alpha=" if sig else "The test does not reject zero association at alpha=") + f"{alpha:g}. "
                                  "The coefficient quantifies linear (Pearson) or monotone rank (Spearman) association, not causality or agreement; inspect the scatterplot and outliers. Correlation does not imply that one variable causes the other.")
    else:
        base["interpretation"] = "No correlation conclusion: " + str(base.get("reason"))
    base["plot_suggestion"] = "Scatterplot of the paired observations with a smooth/linear trend shown only as description; label axes in original units."
    return base


def analyze_categorical(
    table: dict, schema: list[dict], dataset_id: str, x_col: str, y_col: str, *,
    alpha: float = 0.05, seed: int = core.DEFAULT_SEED, B: int = core.DEFAULT_B,
    question: Optional[str] = None, rid: Optional[str] = None,
) -> dict:
    rid = rid or f"association__{core.slug(x_col)}__{core.slug(y_col)}"
    names = {s["name"] for s in schema}
    base = result_skeleton(rid, "categorical_association", dataset_id, variable_x=x_col, variable_y=y_col,
                           question=question or f"Is there an association between {x_col} and {y_col}?", alpha=alpha)
    if x_col not in names or y_col not in names or x_col == y_col:
        return base | {"status": "insufficient_evidence", "reason": "Two distinct existing columns are required."}
    inf = core.categorical_association(table, x_col, y_col, alpha=alpha, seed=seed, B=B)
    base.update(inf)
    if base.get("status") == "ok":
        p = base["primary"]
        e = p["effect_sizes"][0]
        sig = p.get("p_value") is not None and p["p_value"] < alpha
        base["interpretation"] = (f"{p['method']} on n={base['n_used']} complete rows gave p={fmt_p(p.get('p_value'))}; {effect_text(e)}. "
                                  + ("The test rejects independence at alpha=" if sig else "The test does not reject independence at alpha=") + f"{alpha:g}. "
                                  "Association is not causation; sparse cells and the sampling design limit interpretation.")
    else:
        base["interpretation"] = "No association conclusion: " + str(base.get("reason"))
    base["plot_suggestion"] = "Grouped or stacked bar chart of counts/proportions with counts displayed; do not use a pie chart for many categories."
    return base


def analyze_ols(table: dict, schema: list[dict], dataset_id: str, target: str, predictors: list[str], *,
                alpha: float = 0.05, question: Optional[str] = None, rid: Optional[str] = None) -> dict:
    rid = rid or f"ols__{core.slug(target)}"
    smap = {s["name"]: s for s in schema}
    base = result_skeleton(rid, "ols_regression", dataset_id, target=target, predictors=predictors,
                           question=question or f"Which listed predictors are linearly associated with {target}, conditional on the others?", alpha=alpha)
    if target not in smap or any(p not in smap for p in predictors):
        return base | {"status": "insufficient_evidence", "reason": "Target or at least one predictor does not exist."}
    nonnum = [c for c in [target] + predictors if smap[c]["role"] != "numeric"]
    if nonnum:
        return base | {"status": "insufficient_evidence", "reason": "OLS path accepts numeric predictors/target only; encode categorical predictors explicitly or use a between-group analysis. Non-numeric: " + ", ".join(nonnum)}
    inf = core.ols_regression(table, target, predictors, alpha=alpha)
    base.update(inf)
    base["interpretation"] = ("No regression conclusion: " + str(base.get("reason")) if base.get("status") != "ok" else
                              f"OLS on {base['n_complete']} complete rows explains R^2={fmt_num(base['model'].get('r_squared'))} "
                              f"(adjusted R^2={fmt_num(base['model'].get('adjusted_r_squared'))}); overall F p={fmt_p(base['model'].get('overall_F_p'))}. "
                              "Each slope is the adjusted mean difference in the target per one-unit increase in that predictor, holding the other listed predictors fixed, with a conventional OLS confidence interval. "
                              "This is observational conditional association, not a causal effect. Review VIF, residual plots, influence diagnostics and missingness before substantive interpretation.")
    return base


def _plt():
    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    return plt


def render_group_plot(table: dict, res: dict, figdir: Path, name: str, seed: int) -> list[str]:
    plt = _plt()
    figdir.mkdir(parents=True, exist_ok=True)
    outcome, group = res["outcome"], res["group"]
    levels = [g["group"] for g in res.get("groups", [])]
    data = []
    for lev in levels:
        vals = []
        for r in table["rows"]:
            if not core.is_missing(r.get(group)) and core.as_text(r.get(group)) == lev:
                raw = r.get(outcome)
                if not core.is_missing(raw) and core.parse_number(raw) is not None:
                    vals.append(core.parse_number(raw))
        data.append(vals)
    if not data or any(len(v) == 0 for v in data):
        return []
    fig, ax = plt.subplots(figsize=(max(6.4, 1.1 * len(levels) + 3.0), 4.8))
    colors = ["#4477AA", "#CC6677", "#117733", "#CCBB44", "#66CCEE", "#AA4499", "#999933", "#882255"]
    box_kwargs = dict(patch_artist=True, widths=0.52, showfliers=False,
                      medianprops={"color": "#111111", "linewidth": 1.8},
                      whiskerprops={"color": "#555555"}, capprops={"color": "#555555"})
    try:
        bp = ax.boxplot(data, tick_labels=levels, **box_kwargs)
    except TypeError:  # matplotlib < 3.9
        bp = ax.boxplot(data, labels=levels, **box_kwargs)
    rng = np.random.default_rng(core.stable_seed("plot", name, outcome, group, base=seed))
    for i, (vals, patch) in enumerate(zip(data, bp["boxes"]), start=1):
        patch.set_facecolor(colors[(i - 1) % len(colors)] + "55")
        patch.set_edgecolor(colors[(i - 1) % len(colors)])
        jitter = rng.uniform(-0.15, 0.15, size=len(vals))
        ax.scatter(np.full(len(vals), i) + jitter, vals, s=20, alpha=0.72, color=colors[(i - 1) % len(colors)], edgecolors="none", zorder=3)
        ax.scatter([i], [float(np.mean(vals))], marker="D", s=34, facecolor="white", edgecolor="#111111", linewidth=1.1, zorder=4)
    ax.set_title(f"{outcome} by {group}\nBox: median/IQR/whiskers; diamond: mean; points: observations", fontsize=10)
    ax.set_xlabel(group)
    ax.set_ylabel(outcome + ("" if res.get("unit") == "not specified" else f" ({res['unit']})"))
    ax.grid(axis="y", alpha=0.2)
    ax.set_axisbelow(True)
    for label in ax.get_xticklabels():
        label.set_rotation(20 if len(levels) > 3 else 0)
        label.set_ha("right" if len(levels) > 3 else "center")
    fig.tight_layout()
    paths = []
    for ext in ("png", "svg"):
        rel = f"figures/{name}.{ext}"
        (figdir.parent).mkdir(parents=True, exist_ok=True)
        fig.savefig(figdir.parent / rel, dpi=170, bbox_inches="tight", facecolor="white")
        paths.append(rel)
    plt.close(fig)
    return paths


def render_histogram(table: dict, col: str, unit: str, figdir: Path, name: str) -> list[str]:
    plt = _plt()
    figdir.mkdir(parents=True, exist_ok=True)
    vals, _, _ = core.numeric_column(table, col)
    if len(vals) < 2 or float(np.ptp(vals)) == 0:
        return []
    fig, ax = plt.subplots(figsize=(7.0, 4.3))
    bins = int(min(40, max(8, math.ceil(math.log2(len(vals)) + 1))))
    ax.hist(vals, bins=bins, color="#4477AA", alpha=0.82, edgecolor="white")
    mean, med = float(np.mean(vals)), float(np.median(vals))
    ax.axvline(mean, color="#CC6677", lw=1.8, label=f"mean = {mean:.4g}")
    ax.axvline(med, color="#117733", lw=1.8, ls="--", label=f"median = {med:.4g}")
    ax.set_title(f"Distribution of {col} (n={len(vals)})")
    ax.set_xlabel(col + ("" if unit == "not specified" else f" ({unit})"))
    ax.set_ylabel("Record count")
    ax.legend(frameon=False)
    ax.grid(axis="y", alpha=0.2)
    ax.set_axisbelow(True)
    fig.tight_layout()
    paths = []
    for ext in ("png", "svg"):
        rel = f"figures/{name}.{ext}"
        fig.savefig(figdir.parent / rel, dpi=170, bbox_inches="tight", facecolor="white")
        paths.append(rel)
    plt.close(fig)
    return paths


def render_corr_heatmap(table: dict, schema: list[dict], figdir: Path, name: str) -> list[str]:
    numerics = [s["name"] for s in schema if s["role"] == "numeric"]
    if len(numerics) < 2:
        return []
    figdir.mkdir(parents=True, exist_ok=True)
    cols = numerics[:20]
    k = len(cols)
    mat = np.full((k, k), np.nan)
    for i in range(k):
        for j in range(k):
            xs, ys = [], []
            for r in table["rows"]:
                a, b = r.get(cols[i]), r.get(cols[j])
                if core.is_missing(a) or core.is_missing(b):
                    continue
                va, vb = core.parse_number(a), core.parse_number(b)
                if va is not None and vb is not None:
                    xs.append(va); ys.append(vb)
            if len(xs) >= 3 and len(set(xs)) > 1 and len(set(ys)) > 1:
                mat[i, j] = float(stats.pearsonr(xs, ys).statistic)
    if np.all(np.isnan(mat)):
        return []
    plt = _plt()
    fig, ax = plt.subplots(figsize=(max(6.0, 0.62 * k + 2.4), max(5.0, 0.58 * k + 2.0)))
    cmap = matplotlib_colormap()
    im = ax.imshow(mat, cmap=cmap, vmin=-1, vmax=1)
    ax.set_xticks(range(k)); ax.set_yticks(range(k))
    labels = [c if len(c) <= 22 else c[:20] + "…" for c in cols]
    ax.set_xticklabels(labels, rotation=55, ha="right", fontsize=8)
    ax.set_yticklabels(labels, fontsize=8)
    ax.set_title("Pairwise Pearson correlation (available pairs; descriptive)")
    for i in range(k):
        for j in range(k):
            if not np.isnan(mat[i, j]):
                ax.text(j, i, f"{mat[i, j]:.2f}", ha="center", va="center", fontsize=max(6, 10 - k // 5),
                        color="white" if abs(mat[i, j]) > 0.55 else "black")
    fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04, label="Pearson r")
    fig.tight_layout()
    paths = []
    for ext in ("png", "svg"):
        rel = f"figures/{name}.{ext}"
        fig.savefig(figdir.parent / rel, dpi=170, bbox_inches="tight", facecolor="white")
        paths.append(rel)
    plt.close(fig)
    return paths


def matplotlib_colormap():
    from matplotlib import colormaps
    return colormaps.get_cmap("RdBu_r")


def extract_output_contract(manifest: Any) -> Any:
    found: list[Any] = []
    def walk(o: Any, depth: int = 0) -> None:
        if depth > 10 or len(found) > 3:
            return
        if isinstance(o, dict):
            for k, v in o.items():
                if str(k).lower() == "output_contract":
                    if isinstance(v, str):
                        try:
                            v = json.loads(v)
                        except Exception:
                            pass
                    found.append(v)
                elif isinstance(v, (dict, list)):
                    walk(v, depth + 1)
        elif isinstance(o, list):
            for v in o[:100]:
                if isinstance(v, (dict, list)):
                    walk(v, depth + 1)
    walk(manifest)
    return found[0] if found else None


def contract_field_names(contract: Any) -> list[str]:
    names: list[str] = []
    if isinstance(contract, dict):
        # JSON Schema distinguishes required fields from optional properties.
        # Honour `required` when present; treating every property as mandatory
        # produced false "missing contract" alarms.
        req = contract.get("required")
        props = contract.get("properties")
        inner = contract.get("fields") or contract.get("required_fields")
        if isinstance(req, list) and req:
            inner = req
        elif inner is None and isinstance(props, (dict, list)):
            inner = props
        if isinstance(inner, (dict, list)):
            if isinstance(inner, dict):
                names.extend(str(k) for k in inner)
            else:
                for item in inner:
                    if isinstance(item, str):
                        names.append(item)
                    elif isinstance(item, dict):
                        for k in ("name", "field", "key"):
                            if isinstance(item.get(k), str):
                                names.append(item[k]); break
        if not names:
            metadata = {"type", "title", "description", "version", "$schema", "additionalProperties", "properties", "required"}
            names.extend(str(k) for k in contract if not str(k).startswith("_") and str(k) not in metadata)
    elif isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict):
                for k in ("name", "field", "key"):
                    if isinstance(item.get(k), str):
                        names.append(item[k]); break
    elif isinstance(contract, str):
        names.extend(re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", contract))
    return list(dict.fromkeys(names))


def dataset_descriptive(table: dict, schema: list[dict], alpha: float) -> dict:
    numeric, categorical = [], []
    for s in schema:
        c = s["name"]
        if s["role"] == "numeric":
            vals, _, _ = core.numeric_column(table, c)
            numeric.append({"column": c, "unit": s["unit"], "n_invalid_numeric_excluded": s["n_numeric_invalid"], **core.describe_values(vals, alpha)})
        elif s["role"] in {"categorical", "text"}:
            nonmissing = [core.as_text(r.get(c)) for r in table["rows"] if not core.is_missing(r.get(c))]
            counts = Counter(nonmissing)
            total = len(nonmissing)
            rows = []
            for lev in core.ordered_levels(nonmissing):
                rows.append({"level": lev, "count": counts[lev], "percent_nonmissing": round(100 * counts[lev] / total, 6) if total else None})
            categorical.append({"column": c, "n_nonmissing": total, "n_missing": s["n_missing"],
                                "unique_observed": len(counts), "frequencies": rows})
    return {"numeric": numeric, "categorical": categorical}


def auto_target(schema: list[dict]) -> Optional[str]:
    pattern = re.compile(r"(?:^|_)(?:target|outcome|response|dependent|strength|compressive|price|mpg|salary|sales|profit|yield)(?:$|_)")
    cands = []
    for s in schema:
        if s["role"] != "numeric":
            continue
        norm = re.sub(r"[^a-z0-9]+", "_", s["name"].lower()).strip("_")
        if pattern.search(norm) and not re.search(r"(?:class|cultivar|species|group|label)", norm):
            cands.append(s["name"])
    return cands[-1] if cands else None


def auto_analyze_dataset(table: dict, schema: list[dict], audit: dict, dataset_id: str, *,
                         outdir: Path, alpha: float, seed: int, B: int, figures: bool) -> dict:
    numeric = [s["name"] for s in schema if s["role"] == "numeric"]
    groups = [s["name"] for s in schema if s["role"] == "categorical" and 2 <= s["unique_nonmissing"] <= 12]
    descriptive = dataset_descriptive(table, schema, alpha)
    results: list[dict] = []
    errors: list[dict] = []
    fig_paths: list[str] = []
    figdir = outdir / "figures"
    for gi, group in enumerate(groups):
        fam_start = len(results)
        for oi, outcome in enumerate(numeric):
            try:
                res = analyze_group(table, schema, dataset_id, outcome, group, alpha=alpha, seed=seed + 71 * oi + 101 * gi, B=B)
                results.append(res)
            except Exception as exc:
                errors.append({"stage": "group_comparison", "outcome": outcome, "group": group,
                               "error": type(exc).__name__ + ": " + str(exc)})
        fam = [r for r in results[fam_start:] if r.get("status") == "ok" and r.get("primary")]
        ps = [r["primary"].get("p_value") for r in fam]
        holm, bh = core.holm_adjust(ps), core.bh_adjust(ps)
        for r, hp, bq in zip(fam, holm, bh):
            r["multiple_testing"] = {"family": f"same dataset/grouping={group}: all {len(fam)} outcomes screened",
                                     "n_tests_in_family": len(fam), "p_holm": hp, "q_bh": bq,
                                     "note": "Exploratory auto-screening family. Confirmatory planned analyses should pre-specify outcomes; report both raw and multiplicity-adjusted values without selecting a method by significance."}
    # Numeric associations: all pairs, with a single disclosed multiplicity family per dataset.
    corrs: list[dict] = []
    for xi, x in enumerate(numeric):
        for yi in range(xi + 1, len(numeric)):
            y = numeric[yi]
            try:
                res = analyze_correlation(table, schema, dataset_id, x, y, alpha=alpha,
                                          seed=core.stable_seed("corr", dataset_id, x, y, base=seed), B=min(B, 400))
                corrs.append(res)
            except Exception as exc:
                errors.append({"stage": "correlation", "x": x, "y": y, "error": type(exc).__name__ + ": " + str(exc)})
    good_corr = [r for r in corrs if r.get("status") == "ok" and r.get("primary")]
    ps = [r["primary"].get("p_value") for r in good_corr]
    holms, bhs = core.holm_adjust(ps), core.bh_adjust(ps)
    for r, hp, bq, prv in zip(good_corr, holms, bhs, ps):
        r["multiple_testing"] = {"family": f"all numeric pairs in {dataset_id}", "n_tests_in_family": len(good_corr),
                                 "p_holm": hp, "q_bh": bq}
        # Also annotate both disclosed coefficient tests under the same pair family.
        r["both_coefficients"]["pearson"]["q_bh"] = None
        r["both_coefficients"]["spearman"]["q_bh"] = None
    for key in ("pearson", "spearman"):
        ps2 = [r["both_coefficients"][key]["p_value"] for r in good_corr]
        qs2 = core.bh_adjust(ps2)
        for r, qv in zip(good_corr, qs2):
            r["both_coefficients"][key]["q_bh"] = qv
    regression = None
    target = auto_target(schema)
    if target is not None:
        preds = [c for c in numeric if c != target]
        try:
            rr = analyze_ols(table, schema, dataset_id, target, preds, alpha=alpha, rid=f"auto_ols__{core.slug(target)}")
            if rr.get("status") == "ok":
                regression = rr
                results.append(rr)
            else:
                errors.append({"stage": "exploratory_ols", "target": target, "status": rr.get("status"), "reason": rr.get("reason")})
        except Exception as exc:
            errors.append({"stage": "exploratory_ols", "target": target, "error": type(exc).__name__ + ": " + str(exc)})
    if figures:
        try:
            shown = 0
            for r in results:
                if r.get("type") == "group_comparison" and r.get("status") == "ok" and shown < 6:
                    shown += 1
                    nm = "group__" + core.slug(r["outcome"]) + "__by__" + core.slug(r["group"])
                    fig_paths.extend(render_group_plot(table, r, figdir, nm, seed))
            if target is None and numeric:
                target_for_plot = numeric[-1]
            else:
                target_for_plot = target
            if target_for_plot and (not groups or shown < 6):
                # A single univariate distribution figure complements boxplots.
                fig_paths.extend(render_histogram(table, target_for_plot, next((s["unit"] for s in schema if s["name"] == target_for_plot), "not specified"),
                                                  figdir, "distribution__" + core.slug(target_for_plot)))
            if not groups and len(numeric) >= 2:
                fig_paths.extend(render_corr_heatmap(table, schema, figdir, "correlation_heatmap"))
        except Exception as exc:
            errors.append({"stage": "figures", "error": type(exc).__name__ + ": " + str(exc)})
    return {"mode": "auto_exploratory", "descriptive": descriptive, "results": results, "correlations": corrs,
            "regression": regression, "analysis_errors": errors, "figures": fig_paths}


def _resolve_dataset(tables: list[dict], selector: Any) -> Optional[dict]:
    if selector is None:
        return tables[0] if len(tables) == 1 else None
    if isinstance(selector, int) and 0 <= selector < len(tables):
        return tables[selector]
    s = str(selector)
    for t in tables:
        src = t["source"]
        candidates = {t["dataset_id"], t.get("label", ""), src.get("relative_path", ""), src.get("path", ""), src.get("table", ""), src.get("member", "")}
        if s in candidates or s == Path(str(src.get("path", ""))).name:
            return t
    return None


def planned_analyze_dataset(table: dict, schema: list[dict], dataset_id: str, ops: list[dict], *,
                            outdir: Path, alpha: float, seed: int, B: int, figures: bool) -> dict:
    results: list[dict] = []
    errors: list[dict] = []
    fig_paths: list[str] = []
    figdir = outdir / "figures"
    for i, op in enumerate(ops):
        if adapter is not None:
            op = adapter.resolve_op_columns(op, table.get("columns", []))
        typ = str(op.get("type", "")).lower()
        rid = op.get("id") or f"plan_{i + 1}__{core.slug(typ)}"
        a = float(op.get("alpha", alpha))
        s = int(op.get("seed", core.stable_seed("plan", dataset_id, rid, base=seed)))
        b = int(op.get("bootstrap", B))
        question = op.get("question")
        try:
            if typ in {"describe", "descriptive"}:
                # Descriptive statistics are already computed for every column; record the plan operation as fulfilled.
                results.append(result_skeleton(rid, "descriptive_request", dataset_id, status="ok",
                                               requested_columns=op.get("columns", "all"), question=question,
                                               note="See dataset.descriptive for full numeric and categorical summaries; grouped summaries appear in group_comparison.groups."))
                continue
            if typ in {"group_comparison", "compare_groups", "groups", "two_sample", "anova", "welch_anova", "kruskal", "student_t", "welch_t", "mann_whitney"}:
                method = op.get("method", "auto")
                if typ in {"anova", "welch_anova", "kruskal", "student_t", "welch_t", "mann_whitney"} and method == "auto":
                    method = typ
                r = analyze_group(table, schema, dataset_id, op.get("outcome") or op.get("variable") or op.get("y"), op.get("group") or op.get("by") or op.get("x"),
                                  alpha=a, seed=s, B=b, requested=method, question=question, rid=rid,
                                  include_levels=op.get("include_levels"), level_order=op.get("group_order"))
            elif typ in {"paired_comparison", "paired", "paired_t"}:
                cols = op.get("columns") or [op.get("col1") or op.get("x") or op.get("outcome_1"), op.get("col2") or op.get("y") or op.get("outcome_2")]
                if len(cols) != 2:
                    raise ValueError("paired_comparison needs exactly two columns")
                method = op.get("method", "paired_t" if typ == "paired_t" else "auto")
                r = analyze_paired(table, schema, dataset_id, cols[0], cols[1], alpha=a, seed=s, B=b, requested=method, question=question, rid=rid)
            elif typ in {"correlation", "correlate"}:
                r = analyze_correlation(table, schema, dataset_id, op.get("x") or op.get("variable_x"), op.get("y") or op.get("variable_y"),
                                        alpha=a, seed=s, B=b, requested=op.get("method", "auto"), question=question, rid=rid)
            elif typ in {"categorical_association", "chi_square", "contingency"}:
                r = analyze_categorical(table, schema, dataset_id, op.get("x") or op.get("variable_x"), op.get("y") or op.get("variable_y"),
                                        alpha=a, seed=s, B=b, question=question, rid=rid)
            elif typ in {"ols", "regression", "linear_regression"}:
                r = analyze_ols(table, schema, dataset_id, op.get("target") or op.get("outcome") or op.get("y"), op.get("predictors") or op.get("x"),
                                alpha=a, question=question, rid=rid)
            else:
                raise ValueError(f"Unsupported analysis type {typ!r}")
            results.append(r)
            if figures and r.get("type") == "group_comparison" and r.get("status") == "ok":
                nm = "group__" + core.slug(r["outcome"]) + "__by__" + core.slug(r["group"])
                fig_paths.extend(render_group_plot(table, r, figdir, nm, s))
            if figures and r.get("type") == "correlation" and r.get("status") == "ok":
                # No automatic scatter is forced here: the report suggests it and an Agent can render it for the exact requested pair.
                pass
        except Exception as exc:
            err = {"id": rid, "type": typ, "status": "failed", "error": type(exc).__name__ + ": " + str(exc)}
            errors.append(err)
            results.append(result_skeleton(rid, typ or "unknown", dataset_id, status="failed", reason=err["error"]))
    return {"mode": "explicit_plan", "descriptive": dataset_descriptive(table, schema, alpha), "results": results,
            "correlations": [r for r in results if r.get("type") == "correlation"], "regression": next((r for r in results if r.get("type") == "ols_regression"), None),
            "analysis_errors": errors, "figures": fig_paths}


def build_report(result: dict) -> str:
    lines: list[str] = []
    lines.append(f"# StatAudit evidence report — {result.get('case_id')}\n")
    lines.append(f"**Tool:** {TOOL['name']} {TOOL['version']}")
    lines.append(f"**Status:** `{result.get('status')}`")
    lines.append(f"**Analysis mode:** `{result.get('analysis_mode')}`")
    lines.append(f"**Alpha:** {result.get('settings', {}).get('alpha')} | **Bootstrap resamples:** {result.get('settings', {}).get('bootstrap')} | **Seed:** {result.get('settings', {}).get('seed')}\n")
    if result.get("question"):
        lines.append("## Research prompt (from input)\n\n" + str(result["question"])[:2500] + "\n")
    lines.append("## Executive evidence summary\n")
    prs = result.get("primary_results", [])
    if not prs:
        lines.append("No inferential result was produced. Read the status reasons and data-quality audit; do not invent a test or p-value.\n")
    for pr in prs[:20]:
        if pr.get("type") == "ols_regression":
            lines.append(f"- **{pr['dataset_id']} / {pr['id']} (OLS):** {pr.get('interpretation', pr.get('reason'))}")
        else:
            lines.append(f"- **{pr['dataset_id']} / {pr['id']}:** {pr.get('interpretation', pr.get('reason'))}")
    lines.append("")
    lines.append("Numeric values below are computed from the actual input. Heuristic magnitude labels (small/moderate/large) are conventional aids, not domain-specific practical-significance thresholds. Exploratory screening is labelled as such and is not confirmation.\n")
    for ds in result.get("datasets", []):
        src = ds["source"]
        lines.append(f"## Dataset `{ds['dataset_id']}`\n")
        lines.append(f"Source: `{src.get('relative_path') or src.get('path')}` | format: `{src.get('format')}` | SHA-256: `{src.get('sha256')}` | rows: {ds['audit']['n_rows']} | columns: {ds['audit']['n_columns']}.")
        if src.get("table"):
            lines.append(f"SQLite table/view: `{src['table']}`.")
        if src.get("query"):
            lines.append("Executed read-only SQL:\n\n```sql\n" + src["query"].strip() + "\n```\n")
        lines.append("\n### Data-quality audit and cleaning ledger\n")
        a = ds["audit"]
        lines.append(f"- Missing tokens in {a['rows_with_any_missing']} of {a['n_rows']} rows ({a['row_missing_pct']}%). Available-case n is reported per analysis; no missing value was replaced with zero.")
        d = a["duplicates"]
        lines.append(f"- Exact duplicate scan: {d['n_duplicate_groups']} duplicate groups and {d['n_extra_duplicate_rows']} extra rows. {d['policy']}")
        lines.append(f"- Missing mechanism: {a['missing_mechanism']}")
        for ch in ds.get("cleaning_ledger", []):
            lines.append(f"- Ledger: `{ch.get('action')}` — {ch.get('rows_before')} → {ch.get('rows_after')} rows; removed {ch.get('rows_removed')} rows ({ch.get('rule')}). Raw input remains preserved.")
        lines.append("\n| Column | Role | Unit | Missing | Invalid numeric | Unique | Distribution-tail candidates (1.5×IQR) |")
        lines.append("|---|---|---:|---:|---:|---:|---:|")
        outmap = {o["column"]: o for o in a["outlier_candidates"]}
        for s in ds["schema"]:
            o = outmap.get(s["name"], {})
            lines.append(f"| {s['name']} | {s['role']} | {s['unit']} | {s['n_missing']} | {s['n_numeric_invalid']} | {s['unique_nonmissing']} | {o.get('n_outside_1_5_iqr', '—')} |")
        lines.append("\nTail flags are not errors and were not silently removed. Full row IDs and robust modified-z flags are in `audit/row_quality_<dataset>.csv` and `result.json`.\n")
        lines.append("### Descriptive statistics\n")
        lines.append("| Variable | Unit | n | Mean | SD (sample) | 95% CI for mean | Median | Q1 | Q3 | Min | Max | Skewness |")
        lines.append("|---|---|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|")
        for x in ds["descriptive"]["numeric"]:
            ci = ci_text(x.get("mean_ci"))
            lines.append(f"| {x['column']} | {x['unit']} | {x.get('n')} | {fmt_num(x.get('mean'))} | {fmt_num(x.get('sd_sample'))} | {ci} | {fmt_num(x.get('median'))} | {fmt_num(x.get('q1'))} | {fmt_num(x.get('q3'))} | {fmt_num(x.get('min'))} | {fmt_num(x.get('max'))} | {fmt_num(x.get('skewness_sample'), 3)} |")
        lines.append("\nQuantiles use linear interpolation (Hyndman–Fan type 7). SD uses denominator n−1. Mean CIs use the Student-t distribution on the valid sample; they describe uncertainty in the mean, not a 95% range for individuals.\n")
        if ds["descriptive"]["categorical"]:
            for cat in ds["descriptive"]["categorical"]:
                freq = ", ".join(f"{r['level']}={r['count']}" for r in cat["frequencies"][:30])
                lines.append(f"- **{cat['column']}** (categorical frequency, missing excluded from denominator n={cat['n_nonmissing']}): {freq}" + (" …" if len(cat["frequencies"]) > 30 else ""))
            lines.append("")
        lines.append("### Inferential results\n")
        infer = [r for r in ds.get("results", []) if r.get("type") not in {"descriptive_request"}]
        if not infer:
            lines.append("No inferential analysis was requested/completed for this table. Descriptive summaries are not hypothesis tests.\n")
        for r in infer:
            if r.get("type") == "group_comparison":
                lines.append(f"#### `{r['id']}` — {r['outcome']} by {r['group']}\n")
                lines.append(f"Unit: **{r.get('unit')}**. Rows in analysis view: {r.get('n_rows_in_view')}; valid n used: **{r.get('n_used')}**. Exclusions: {r.get('n_excluded')}.\n")
                lines.append("| Group | n | Mean | SD | Median | Q1 | Q3 | Mean 95% CI |")
                lines.append("|---|---:|---:|---:|---:|---:|---:|---|")
                for g in r.get("groups", []):
                    lines.append(f"| {g['group']} | {g.get('n')} | {fmt_num(g.get('mean'))} | {fmt_num(g.get('sd_sample'))} | {fmt_num(g.get('median'))} | {fmt_num(g.get('q1'))} | {fmt_num(g.get('q3'))} | {ci_text(g.get('mean_ci'))} |")
                lines.append(f"\n**Interpretation:** {r.get('interpretation')}\n")
                sel = r.get("method_selection", {})
                lines.append(f"**Method-selection rule:** {sel.get('reason')}")
                if r.get("status") != "ok":
                    lines.append(f"\nStatus `{r.get('status')}`: {r.get('reason')}\n")
                    continue
                p = r["primary"]
                lines.append(f"\n**Primary result:** {p['method']}; statistic {p.get('statistic_name')} = {fmt_num(p.get('statistic'))}; df = {p.get('df')}; two-sided p = **{fmt_p(p.get('p_value'))}**.")
                for est in p.get("estimates", []):
                    lines.append(f"- {est.get('name')}: {fmt_num(est.get('estimate'))} {r.get('unit') if r.get('unit') != 'not specified' else ''}; {ci_text(est.get('ci'))}.")
                for e in p.get("effect_sizes", []):
                    lines.append(f"- Effect size: {effect_text(e)}. CI method: {e.get('ci', {}).get('method') if e.get('ci') else 'unavailable'}.")
                if r.get("multiple_testing"):
                    mt = r["multiple_testing"]
                    lines.append(f"- Multiplicity across {mt.get('n_tests_in_family')} auto-screened outcomes: Holm p = {fmt_p(mt.get('p_holm'))}; BH q = {fmt_p(mt.get('q_bh'))}.")
                ass = r.get("assumptions", {})
                lines.append("\n**Assumption diagnostics:**")
                for key, d in ass.get("normality", {}).items():
                    if isinstance(d, dict):
                        lines.append(f"- Normality {key}: {d.get('test') or 'not tested'} statistic={fmt_num(d.get('statistic'))}, p={fmt_p(d.get('p_value'))} ({d.get('status')}); skew={fmt_num(d.get('skewness_sample'))}.")
                for key, d in ass.items():
                    if key in {"normality", "independence", "policy"}:
                        continue
                    if isinstance(d, dict):
                        if "n_groups_tested" in d:
                            lv = d.get("levene_median", {})
                            lines.append(f"- {lv.get('name','Variance test')}: statistic={fmt_num(lv.get('statistic'))}, p={fmt_p(lv.get('p_value'))} ({d.get('decision')}). Fligner-Killeen p={fmt_p(d.get('fligner_killeen',{}).get('p_value'))}.")
                        elif "p_value" in d:
                            lines.append(f"- {key}: p={fmt_p(d.get('p_value'))} ({d.get('status')}).")
                lines.append(f"- Independence: {ass.get('independence')}")
                if r.get("warnings"):
                    for w in r["warnings"]:
                        lines.append(f"- Warning: {w}")
                post = r.get("posthoc", {})
                if post.get("comparisons"):
                    lines.append(f"\n**Follow-up contrasts — {post.get('method')}:**")
                    lines.append("\n| Group 1 | Group 2 | Test | Estimate | Interval | Raw p | Adjusted p | Standardized effect |")
                    lines.append("|---|---|---|---:|---|---:|---:|---|")
                    for c in post["comparisons"]:
                        es = c.get("effect_size", {})
                        lines.append(f"| {c['group_1']} | {c['group_2']} | {c['test']} | {fmt_num(c.get('estimate'))} | {ci_text(c.get('ci'))} | {fmt_p(c.get('p_value_raw'))} | {fmt_p(c.get('p_value_adjusted'))} | {es.get('symbol','')}={fmt_num(es.get('estimate'))} |")
                    lines.append("\nPairwise adjusted p-values control the stated post-hoc family. They do not turn an observational difference into a causal effect.\n")
                sens = [s for s in r.get("sensitivity", []) if s.get("p_value") is not None or s.get("method") or s.get("statistic") is not None]
                if sens:
                    lines.append("**Sensitivity analyses (not selected by p-value):**")
                    for s in sens:
                        if s.get("method"):
                            lines.append(f"- {s['method']}: statistic={fmt_num(s.get('statistic'))}, df={s.get('df')}, p={fmt_p(s.get('p_value'))}.")
                        elif s.get("comparisons"):
                            pass
                    lines.append("")
                lines.append(f"**Figure guidance:** {r.get('plot_suggestion')}\n")
            elif r.get("type") == "paired_comparison":
                lines.append(f"#### `{r['id']}` — paired {r['outcome_1']} vs {r['outcome_2']}\n")
                lines.append(f"Complete pairs: {r.get('n_pairs')} of {r.get('n_pairs_requested_rows')} rows; exclusions {r.get('n_excluded')}.\n")
                if r.get("status") == "ok":
                    p = r["primary"]
                    lines.append(f"- {p['method']}: statistic {p.get('statistic_name')}={fmt_num(p.get('statistic'))}, df={p.get('df')}, p={fmt_p(p.get('p_value'))}.")
                    for e in p.get("effect_sizes", []):
                        lines.append(f"- {effect_text(e)}.")
                    for s in r.get("sensitivity", []):
                        if s.get("method"):
                            lines.append(f"- Sensitivity {s['method']}: p={fmt_p(s.get('p_value'))}.")
                lines.append(f"\n**Interpretation:** {r.get('interpretation')}\n")
            elif r.get("type") == "correlation":
                if r.get("status") == "ok":
                    p = r["primary"]
                    lines.append(f"#### `{r['id']}` — {r['variable_x']} vs {r['variable_y']}\n")
                    lines.append(f"n complete pairs={r.get('n_pairs')}; {p['method']}: {p.get('statistic_name')}={fmt_num(p.get('statistic'))}, p={fmt_p(p.get('p_value'))}; {effect_text(p['effect_sizes'][0])}. BH q across auto correlation family={fmt_p(r.get('multiple_testing', {}).get('q_bh'))}. Both Pearson r={fmt_num(r['both_coefficients']['pearson']['r'])} and Spearman rho={fmt_num(r['both_coefficients']['spearman']['rho'])} are saved in JSON.\n")
            elif r.get("type") == "ols_regression":
                lines.append(f"#### `{r['id']}` — adjusted linear model for {r.get('target')}\n")
                if r.get("status") == "ok":
                    m = r["model"]
                    lines.append(f"Complete n={r['n_complete']}; R²={fmt_num(m.get('r_squared'))}, adjusted R²={fmt_num(m.get('adjusted_r_squared'))}, overall F({m.get('df_model')},{m.get('df_residual')})={fmt_num(m.get('overall_F'))}, p={fmt_p(m.get('overall_F_p'))}; residual SE={fmt_num(m.get('residual_standard_error'))}.\n")
                    lines.append("| Term | Estimate (target units per predictor unit) | SE | t | p | 95% CI | BH q (slopes) |")
                    lines.append("|---|---:|---:|---:|---:|---|---:|")
                    for c in r.get("coefficients", []):
                        lines.append(f"| {c['term']} | {fmt_num(c.get('estimate'), 6)} | {fmt_num(c.get('std_error'))} | {fmt_num(c.get('t_statistic'))} | {fmt_p(c.get('p_value'))} | {ci_text(c.get('ci'), 6)} | {fmt_p(c.get('q_value_bh_slopes'))} |")
                    lines.append(f"\nResidual Shapiro-Wilk p={fmt_p(r['diagnostics']['residual_normality'].get('p_value'))}; Breusch-Pagan p={fmt_p(r['diagnostics']['breusch_pagan'].get('p_value'))}; max VIF={fmt_num(max([v for v in r['diagnostics']['vif'].values() if v is not None], default=None))}.\n")
                    for w in r.get("warnings", []):
                        lines.append(f"- {w}")
                lines.append(f"\n**Interpretation:** {r.get('interpretation')}\n")
            elif r.get("type") == "categorical_association":
                lines.append(f"#### `{r['id']}` — {r['variable_x']} × {r['variable_y']}\n")
                if r.get("status") == "ok":
                    p = r["primary"]
                    lines.append(f"- {p['method']}: statistic={fmt_num(p.get('statistic'))}, df={p.get('df')}, p={fmt_p(p.get('p_value'))}; {effect_text(p['effect_sizes'][0])}.")
                lines.append(f"\n**Interpretation:** {r.get('interpretation')}\n")
        if ds.get("correlations") and ds.get("mode") == "auto_exploratory":
            corrs = [c for c in ds["correlations"] if c.get("status") == "ok"]
            corrs_sorted = sorted(corrs, key=lambda c: (c.get("multiple_testing", {}).get("q_bh") if c.get("multiple_testing", {}).get("q_bh") is not None else 1.1, abs(c["primary"]["statistic"] or 0)), reverse=False)
            lines.append("### Exploratory correlation screen\n")
            lines.append("All pairs are in `result.json`; the table shows up to 15 with the smallest BH q-values. These are exploratory and unadjusted causal claims are never warranted.\n")
            lines.append("| Pair | n | Pearson r (95% CI), p | Spearman rho, p | BH q (primary) |")
            lines.append("|---|---:|---|---|---:|")
            for c in corrs_sorted[:15]:
                b = c["both_coefficients"]
                lines.append(f"| {c['variable_x']} × {c['variable_y']} | {c.get('n_pairs')} | {fmt_num(b['pearson']['r'])} ({ci_text(b['pearson'].get('ci'))}), p={fmt_p(b['pearson']['p_value'])} | {fmt_num(b['spearman']['rho'])}, p={fmt_p(b['spearman']['p_value'])} | {fmt_p(c.get('multiple_testing',{}).get('q_bh'))} |")
            lines.append("")
        if ds.get("figures"):
            lines.append("### Generated figures\n")
            for rel in ds["figures"]:
                if rel.endswith(".svg"):
                    continue
                lines.append(f"- `{rel}` — descriptive visualization; see figure guidance for the matching result.")
            lines.append("")
        if ds.get("analysis_errors"):
            lines.append("### Recorded analysis errors\n")
            for er in ds["analysis_errors"]:
                lines.append(f"- {er}")
            lines.append("")
    lines.append("## Limitations and items requiring human confirmation\n")
    for u in result.get("uncertainty", []):
        lines.append(f"- {u}")
    lines.append("- Independence, pairing validity, data provenance, variable definitions and units cannot be established by the numbers alone. Confirm them against the input task and data dictionary.\n- A non-significant test is not evidence of equivalence; a significant test is not proof of a material or causal effect. Confidence intervals describe uncertainty of the stated estimand under assumptions.\n- Outliers were flagged, not automatically classified as errors. Tail observations may be genuine and can carry scientific information.\n")
    lines.append("## Reproducibility\n")
    lines.append(f"- Re-run the same command with `--seed {result.get('settings', {}).get('seed')} --bootstrap {result.get('settings', {}).get('bootstrap')}` on the same unmodified input. Exact tests are deterministic; bootstrap intervals use fixed seeds and stratified resampling. Environment and package versions are recorded in `result.json` under `environment`.\n- Evidence artifacts: `result.json` (machine-readable values), `cleaned*.csv` (canonicalized view; original rows in raw snapshots), `audit/row_quality_*.csv` (row flags), `run.log` (execution record).\n")
    return "\n".join(lines).rstrip() + "\n"


def package_versions() -> dict:
    from importlib import metadata
    out = {"python": sys.version.split()[0], "platform": platform.platform()}
    for dist in ("numpy", "scipy", "matplotlib", "pandas", "statsmodels"):
        try:
            out[dist] = metadata.version(dist)
        except metadata.PackageNotFoundError:
            out[dist] = "not installed"
    return out


def resolve_manifest(input_path: Path, case_arg: Optional[str]) -> Optional[Path]:
    candidates = []
    if case_arg:
        candidates.append(Path(case_arg))
    if input_path.is_file() and input_path.suffix.lower() == ".json":
        candidates.append(input_path)
    if input_path.is_dir():
        candidates.extend([input_path / "case.json", input_path / "task.json"])
    else:
        candidates.extend([input_path.parent / "case.json", input_path.parent / "task.json"])
    for p in candidates:
        if p.exists() and p.is_file():
            return p
    return None


def find_task_file(input_path: Path, manifest_path: Optional[Path]) -> Optional[Path]:
    roots = [input_path if input_path.is_dir() else input_path.parent]
    if manifest_path:
        roots.insert(0, manifest_path.parent)
    for root in roots:
        for name in ("task.md", "TASK.md"):
            p = root / name
            if p.exists() and p.is_file():
                return p
    return None


def case_identity(manifest: Any, input_path: Path) -> tuple[str, str]:
    case_id = None
    prompt = ""
    if isinstance(manifest, dict):
        for k in ("case_id", "caseId", "task_id", "example_id"):
            if isinstance(manifest.get(k), (str, int)) and str(manifest[k]).strip():
                case_id = str(manifest[k]).strip(); break
        if case_id is None and isinstance(manifest.get("case"), dict):
            for k in ("id", "case_id"):
                if isinstance(manifest["case"].get(k), (str, int)):
                    case_id = str(manifest["case"][k]); break
        if case_id is None and isinstance(manifest.get("id"), str):
            case_id = manifest["id"]
        for k in ("question", "research_question", "prompt", "title", "description"):
            if isinstance(manifest.get(k), str) and manifest[k].strip():
                prompt = manifest[k].strip(); break
        if not prompt and isinstance(manifest.get("task"), str):
            prompt = manifest["task"].strip()
    if not case_id:
        case_id = "unknown_case__" + hashlib.sha256(str(input_path).encode()).hexdigest()[:8]
    return case_id, prompt[:8000]


def analyze_pipeline(input_path: Path, outdir: Path, workdir: Path, *, case_arg: Optional[str] = None,
                     plan_path: Optional[str] = None, seed_arg: Optional[int] = None,
                     bootstrap_arg: Optional[int] = None, alpha_arg: Optional[float] = None,
                     figures: bool = True) -> dict:
    outdir.mkdir(parents=True, exist_ok=True)
    workdir.mkdir(parents=True, exist_ok=True)
    manifest_path = resolve_manifest(input_path, case_arg)
    manifest = read_json_if_possible(manifest_path)
    plan = read_json_if_possible(Path(plan_path)) if plan_path else None
    if plan_path and plan is None:
        raise ValueError(f"Could not read plan JSON: {plan_path}")
    auto_plan_source: Optional[str] = None
    if not plan_path and adapter is not None and isinstance(manifest, dict):
        # A runtime case may carry an explicit, researcher-supplied
        # analysis_plan. Treat that as a plan, not as an invitation to run a
        # broad exploratory screen over every column.
        try:
            candidate_plan = adapter.extract_case_plan(manifest)
        except Exception:
            candidate_plan = None
        if candidate_plan:
            plan = candidate_plan
            auto_plan_source = str(candidate_plan.get("plan_source") or "case.json")
    if isinstance(plan, list):
        plan_obj: dict[str, Any] = {"analyses": plan}
    elif isinstance(plan, dict):
        plan_obj = plan
    else:
        plan_obj = {}
    explicit = bool(plan_path) or auto_plan_source is not None
    if explicit and "analyses" not in plan_obj and "operations" not in plan_obj and "type" not in plan_obj:
        raise ValueError("Plan JSON must contain an 'analyses' list (or a single 'type').")
    ops = plan_obj.get("analyses") if "analyses" in plan_obj else plan_obj.get("operations")
    if isinstance(plan_obj.get("type"), str):
        ops = [plan_obj]
    if ops is None:
        ops = []
    if not isinstance(ops, list):
        raise ValueError("Plan 'analyses' must be a list of operation objects.")
    for i, op in enumerate(ops):
        if not isinstance(op, dict):
            raise ValueError(f"Plan operation {i + 1} is not an object.")
    seed = int(seed_arg if seed_arg is not None else plan_obj.get("seed", core.DEFAULT_SEED))
    B = int(bootstrap_arg if bootstrap_arg is not None else plan_obj.get("bootstrap", core.DEFAULT_B))
    alpha = float(alpha_arg if alpha_arg is not None else plan_obj.get("alpha", 0.05))
    if not (0 < alpha < 1) or B < 20 or seed < 0:
        raise ValueError("Require 0<alpha<1, bootstrap>=20, seed>=0.")
    case_id, prompt = case_identity(manifest, input_path)
    task_file = find_task_file(input_path, manifest_path)
    tables, _, notes = discover_inputs(input_path, manifest_path, manifest)
    # Guard against duplicate IDs (for example same SQL query listed twice).
    used_ids: Counter = Counter()
    for t in tables:
        used_ids[t["dataset_id"]] += 1
        if used_ids[t["dataset_id"]] > 1:
            t["dataset_id"] += f"_{used_ids[t['dataset_id']]}"
    derived_ledger: list[dict] = []
    derive_spec = plan_obj.get("derive")
    if derive_spec is None and isinstance(manifest, dict):
        for k in ("derive", "derived_columns", "derived_variables", "derivations"):
            if manifest.get(k) is not None:
                derive_spec = manifest[k]
                break
    if adapter is not None and derive_spec is not None:
        for table in tables:
            for entry in adapter.apply_derive(table, derive_spec):
                entry = dict(entry)
                entry["dataset_id"] = table["dataset_id"]
                derived_ledger.append(entry)
    # Resolve the table an operation refers to when a case bundles both a
    # snapshot CSV and an SQLite database. Explicit selectors always win;
    # otherwise use manifest hints, then exact column overlap (never p-values).
    if explicit and adapter is not None and tables and isinstance(manifest, dict):
        def _hint_values(obj: Any, key_hint: str = "") -> list[Any]:
            vals: list[Any] = []
            if isinstance(obj, str) and obj.strip():
                vals.append(obj.strip())
            elif isinstance(obj, dict):
                for k, v in obj.items():
                    if k in {"table", "name", "path", "file", "filename", "db", "database", "csv"}:
                        vals.extend(_hint_values(v, k))
            elif isinstance(obj, list):
                for v in obj[:20]:
                    vals.extend(_hint_values(v, key_hint))
            return vals

        manifest_hints: list[Any] = []
        for key in ("dataset", "dataset_id", "data_file", "data_path", "filename", "file", "csv", "db", "database", "sqlite", "table", "table_name"):
            if key in manifest:
                manifest_hints.extend(_hint_values(manifest[key], key))
        for op in ops:
            if op.get("dataset") is not None or plan_obj.get("dataset") is not None:
                continue
            selected = None
            for h in manifest_hints:
                selected = _resolve_dataset(tables, h)
                if selected is None and isinstance(h, str):
                    selected = _resolve_dataset(tables, Path(h).name)
                if selected is not None:
                    break
            if selected is None and len(tables) > 1:
                refs: set[str] = set()
                for k in ("outcome", "group", "x", "y", "target"):
                    if isinstance(op.get(k), str):
                        refs.add(op[k])
                for k in ("columns", "predictors"):
                    if isinstance(op.get(k), list):
                        refs.update(str(x) for x in op[k] if isinstance(x, str))
                scored = []
                for t in tables:
                    cols = set(str(c) for c in t.get("columns", []))
                    hit = len(refs & cols)
                    is_db = t.get("source", {}).get("format") in {"sqlite", "sqlite_query"}
                    scored.append((hit, 1 if is_db else 0, t))
                scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
                if scored and scored[0][0] > 0 and (len(scored) == 1 or scored[0][:2] > scored[1][:2]):
                    selected = scored[0][2]
            if selected is not None:
                op["dataset"] = selected["dataset_id"]
    if explicit and isinstance(plan_obj.get("group_order"), dict):
        for op in ops:
            go = plan_obj["group_order"]
            if op.get("group") in go and isinstance(go[op["group"]], list):
                op["group_order"] = go[op["group"]]
    contract = extract_output_contract(manifest)
    required_fields = contract_field_names(contract)
    cleaning = plan_obj.get("cleaning", {}) if isinstance(plan_obj.get("cleaning", {}), dict) else {}
    dup_policy = str(cleaning.get("duplicate_policy", plan_obj.get("duplicate_policy", "retain")))
    outlier_policy = str(cleaning.get("outlier_policy", "flag_and_retain"))
    log = [f"StatAudit {core.VERSION} | schema {TOOL['schema']}", f"Input: {input_path}", f"Output: {outdir}", f"Mode: {'explicit_plan' if explicit else 'auto_exploratory'}"]
    if auto_plan_source:
        log.append(f"Plan source: {auto_plan_source}")
    if plan_obj.get("plan_adapter_notes"):
        for note in plan_obj["plan_adapter_notes"]:
            log.append("Plan adapter note: " + str(note))
    for entry in derived_ledger:
        log.append("Derived column: " + json.dumps(json_safe(entry), ensure_ascii=False))
    if manifest_path:
        log.append(f"Manifest: {manifest_path} sha256={sha256_file(manifest_path)}")
    if task_file:
        log.append(f"Task narrative: {task_file} sha256={sha256_file(task_file)}")
    log.append(f"Settings: alpha={alpha} bootstrap={B} seed={seed} duplicate_policy={dup_policy} outlier_policy={outlier_policy}")
    log.append(f"Discovered datasets: {len(tables)}")
    for n in notes:
        log.append("Input note: " + json.dumps(json_safe(n), ensure_ascii=False))
    datasets_out: list[dict] = []
    views: dict[str, tuple[dict, list[dict], list[dict], dict[str, dict]]] = {}
    artifacts: list[str] = []
    environments = package_versions()
    settings = {"alpha": alpha, "bootstrap": B, "seed": seed, "ci_level": 1 - alpha,
                "duplicate_policy": dup_policy, "outlier_policy": "flag_and_retain"}
    # Prepare views and audits even for tables not selected by an explicit plan (descriptive evidence is retained).
    for table in tables:
        dsid = table["dataset_id"]
        schema, audit, flags = audit_table(table)
        view, ledger = apply_duplicate_policy(table, str(cleaning.get("duplicate_policy", dup_policy)))
        # If a plan specifies dataset-level duplicate_policy, honor it for that table.
        if explicit and isinstance(plan_obj.get("datasets"), dict):
            dcfg = plan_obj["datasets"].get(dsid) or plan_obj["datasets"].get(table.get("label", ""))
            if isinstance(dcfg, dict) and "duplicate_policy" in dcfg:
                view, ledger = apply_duplicate_policy(table, str(dcfg["duplicate_policy"]))
        views[dsid] = (table, schema, [view, ledger, audit, flags])  # type: ignore[assignment]
    if explicit:
        by_ds: dict[str, list[dict]] = {t["dataset_id"]: [] for t in tables}
        orphan_ops: list[dict] = []
        global_sel = plan_obj.get("dataset")
        for op in ops:
            sel = op.get("dataset", global_sel)
            target = _resolve_dataset(tables, sel)
            if target is None:
                if len(tables) == 1 and sel is None:
                    target = tables[0]
                else:
                    orphan_ops.append({"id": op.get("id") or "plan_operation", "type": op.get("type"),
                                       "status": "failed", "reason": "Dataset selector was missing, ambiguous, or not found. Use dataset_id, source filename, or SQLite table name."})
                    continue
            by_ds[target["dataset_id"]].append(op)
        for table in tables:
            dsid = table["dataset_id"]
            table0, schema, packed = views[dsid]
            view, ledger, audit, flags = packed  # type: ignore[misc]
            analysis = planned_analyze_dataset(view, schema, dsid, by_ds.get(dsid, []), outdir=outdir,
                                                alpha=alpha, seed=seed, B=B, figures=figures)
            if orphan_ops and not datasets_out:
                analysis["analysis_errors"].extend(orphan_ops)
            datasets_out.append({"dataset_id": dsid, "label": table.get("label"), "source": table.get("source"),
                                 "schema": schema, "audit": audit, "cleaning_ledger": ledger,
                                 "rows_in_primary_view": len(view["rows"]), **analysis})
    else:
        for table in tables:
            dsid = table["dataset_id"]
            table0, schema, packed = views[dsid]
            view, ledger, audit, flags = packed  # type: ignore[misc]
            analysis = auto_analyze_dataset(view, schema, audit, dsid, outdir=outdir, alpha=alpha, seed=seed, B=B, figures=figures)
            datasets_out.append({"dataset_id": dsid, "label": table.get("label"), "source": table.get("source"),
                                 "schema": schema, "audit": audit, "cleaning_ledger": ledger,
                                 "rows_in_primary_view": len(view["rows"]), **analysis})
    # Write primary-view cleaned tables, untouched-value snapshots, and row-level flags.
    for ds in datasets_out:
        dsid = ds["dataset_id"]
        _, schema, packed = views[dsid]
        view, ledger, audit, flags = packed  # type: ignore[misc]
        rel_clean = f"cleaned_{dsid}.csv"
        write_cleaned_csv(outdir / rel_clean, view, schema)
        rel_raw = f"evidence/raw_snapshot_{dsid}.csv"
        raw_snapshot_csv(outdir / rel_raw, views[dsid][0])
        rel_rows = f"audit/row_quality_{dsid}.csv"
        write_row_quality(outdir / rel_rows, views[dsid][0], flags)
        ds["artifacts"] = {"cleaned_table": rel_clean, "raw_snapshot": rel_raw, "row_quality": rel_rows,
                           "figures": ds.get("figures", [])}
        artifacts.extend([rel_clean, rel_raw, rel_rows] + ds.get("figures", []))
    if datasets_out:
        shutil.copyfile(outdir / datasets_out[0]["artifacts"]["cleaned_table"], outdir / "cleaned.csv")
        artifacts.append("cleaned.csv")
    all_results: list[dict] = []
    primary_results: list[dict] = []
    uncertainty: list[str] = []
    for ds in datasets_out:
        all_results.extend(ds.get("results", []))
        for r in ds.get("results", []):
            if r.get("type") == "descriptive_request" or r.get("status") != "ok":
                continue
            p = r.get("primary") or {}
            entry: dict[str, Any] = {"dataset_id": ds["dataset_id"], "id": r["id"], "type": r["type"],
                                     "status": r.get("status"), "method": p.get("method") or r.get("method"),
                                     "p_value": p.get("p_value"), "interpretation": r.get("interpretation"),
                                     "evidence_path": f"$.datasets[dataset_id={ds['dataset_id']}].results[id={r['id']}]"}
            if r.get("type") == "group_comparison":
                entry.update({"outcome": r.get("outcome"), "group": r.get("group")})
            elif r.get("type") == "ols_regression":
                entry.update({"method": "Ordinary least squares with conventional t/F inference",
                              "p_value": r.get("model", {}).get("overall_F_p"), "target": r.get("target")})
            elif r.get("type") == "correlation":
                entry.update({"x": r.get("variable_x"), "y": r.get("variable_y")})
            elif r.get("type") == "paired_comparison":
                entry.update({"x": r.get("outcome_1"), "y": r.get("outcome_2")})
            elif r.get("type") == "categorical_association":
                entry.update({"x": r.get("variable_x"), "y": r.get("variable_y")})
            if p.get("effect_sizes"):
                entry["effect_size"] = p["effect_sizes"][0]
            primary_results.append(entry)
        for r in ds.get("results", []):
            for w in r.get("warnings", []) if isinstance(r.get("warnings"), list) else []:
                uncertainty.append(f"{ds['dataset_id']} / {r.get('id')}: {w}")
        for er in ds.get("analysis_errors", []):
            uncertainty.append(f"{ds['dataset_id']} recorded analysis issue: {er}")
        led = ds.get("cleaning_ledger", [])
        if led:
            uncertainty.append(f"{ds['dataset_id']}: duplicate policy changed the primary analysis view ({led[0].get('rows_removed')} rows removed); raw evidence retained and this decision requires provenance confirmation.")
        else:
            if ds["audit"]["duplicates"]["n_duplicate_groups"]:
                uncertainty.append(f"{ds['dataset_id']}: {ds['audit']['duplicates']['n_extra_duplicate_rows']} extra exact duplicate rows were flagged but retained because identical measurement vectors can be genuine distinct observations. Confirm whether they are data-entry duplicates before any deletion.")
        if ds["audit"]["rows_with_any_missing"]:
            uncertainty.append(f"{ds['dataset_id']}: missing rows exist ({ds['audit']['rows_with_any_missing']}); available-case sample sizes differ by analysis and missingness mechanism is unknown.")
        n_out = sum(o["n_outside_1_5_iqr"] for o in ds["audit"]["outlier_candidates"])
        if n_out:
            uncertainty.append(f"{ds['dataset_id']}: {n_out} distribution-tail flags (counted by variable) are candidates only; they were retained and are not assumed errors.")
        if any(s["unit"] == "not specified" for s in ds["schema"] if s["role"] == "numeric"):
            uncertainty.append(f"{ds['dataset_id']}: one or more numeric column units are not specified in supplied metadata; no unit was guessed.")
    uncertainty.extend([
        "Independence of observations and validity of any pairing cannot be proven from the table; confirm the study design and data provenance.",
        "Conventional effect-size magnitude labels are heuristics, not thresholds for real-world importance.",
        "Exploratory auto screens are not confirmatory hypotheses and require independent validation; multiple-testing adjustments are recorded where a family was defined.",
        "No causal conclusion follows from observational associations or group differences.",
    ])
    for n in notes:
        uncertainty.append("Input handling note: " + str(n.get("message") or n))
    status = "ok" if datasets_out else "insufficient_evidence"
    reasons: list[str] = []
    if not datasets_out:
        status = "insufficient_evidence"
        reasons.append("No tabular dataset could be read from the supplied input; no analysis or p-value was fabricated.")
    if explicit:
        failed = [r for r in all_results if r.get("status") in {"failed", "insufficient_evidence"}]
        if failed and datasets_out:
            status = "partial"
            reasons.append(f"{len(failed)} planned operation(s) could not be fully completed; see results/analysis_errors.")
    artifacts = ["result.json", "analysis_evidence.json", "report.md", "run.log"] + list(dict.fromkeys(artifacts))
    sources = []
    for ds in datasets_out:
        s = dict(ds["source"])
        s["dataset_id"] = ds["dataset_id"]
        sources.append(s)
    if manifest_path and manifest_path.exists():
        sources.append({"kind": "manifest", "path": str(manifest_path), "sha256": sha256_file(manifest_path)})
    if task_file and task_file.exists():
        sources.append({"kind": "task_narrative", "path": str(task_file), "sha256": sha256_file(task_file)})
    change_record = [
        {"seq": 1, "action": "preserve_and_hash_inputs", "detail": "Original files were read only; SHA-256 hashes recorded in sources."},
        {"seq": 2, "action": "profile_types_missing_invalid_and_duplicates", "detail": "Raw rows retained; missing tokens classified separately from invalid numeric text; exact duplicates counted and row IDs stored."},
        {"seq": 3, "action": "flag_distribution_tail_candidates", "detail": "Tukey fences and modified z used for candidate flags only; no outlier automatically deleted."},
        {"seq": 4, "action": "define_analysis_view", "detail": f"Duplicate policy={dup_policy}; outlier policy={outlier_policy}; per-analysis valid-value exclusions recorded in each result."},
        {"seq": 5, "action": "compute_and_cross_check", "detail": f"Alpha={alpha}; seed={seed}; stratified bootstrap resamples={B} where applicable; sensitivity methods computed independently of significance."},
        {"seq": 6, "action": "emit_machine_and_human_evidence", "detail": "Numeric JSON, Markdown interpretation, cleaned view, raw snapshot, row flags, and optional descriptive figures written."},
    ]
    result: dict[str, Any] = {
        "schema_version": TOOL["schema"], "tool": TOOL, "case_id": case_id, "status": status, "status_reasons": reasons,
        "question_from_manifest": prompt, "analysis_mode": "explicit_plan" if explicit else "auto_exploratory",
        "settings": settings, "environment": environments,
        "sources": sources, "datasets": datasets_out, "results": all_results, "primary_results": primary_results,
        "descriptive_statistics": {d["dataset_id"]: d["descriptive"] for d in datasets_out},
        "inferential_results": [r for r in all_results if r.get("type") not in {"descriptive_request"}],
        "uncertainty": list(dict.fromkeys(uncertainty)), "manual_confirmation": list(dict.fromkeys(uncertainty)),
        "warnings": [n for n in notes] + [e for d in datasets_out for e in d.get("analysis_errors", [])],
        "input_notes": notes, "change_record": change_record, "artifacts": artifacts,
        "applied_plan": {"source": auto_plan_source or ("explicit_plan_file" if plan_path else "auto_exploratory"),
                         "analyses": ops, "cleaning": cleaning, "plan_adapter_notes": plan_obj.get("plan_adapter_notes", [])},
        "derived_columns": derived_ledger,
        "output_contract": {"source_definition": contract, "required_fields": required_fields,
                            "contract_fill_status": "not_required" if not required_fields else "pending_mapping",
                            "instruction": "Preserve every computed value here. When output_contract is present, its required fields are mapped to TOP LEVEL automatically where a computed value is unambiguous. Review and overwrite any remaining needs_agent_mapping entries using finalize --values; never rename/delete required keys or invent unavailable values."},
    }
    # If a required name already exists as a canonical top-level or primary result field, do not hide that fact.
    already = [n for n in required_fields if n in result]
    result["output_contract"]["already_top_level"] = already
    result["output_contract"]["needs_agent_mapping"] = [n for n in required_fields if n not in result]
    # Preserve untouched computed evidence, then overlay only conservative,
    # evidence-backed mappings for common output-contract field names. Unknown
    # fields remain listed for the invoking Agent rather than being guessed.
    canonical_evidence = json.loads(json.dumps(json_safe(result), ensure_ascii=False))
    if adapter is not None and contract and required_fields:
        status_override = adapter.status_for_contract(result, contract)
        if status_override:
            result["status"] = status_override
        auto_values, unresolved_fields, mapping_basis = adapter.suggest_contract_values(result, contract)
        for k, v in auto_values.items():
            if k not in result or result[k] is None:
                result[k] = v
        validation = validate_result_object(result, required_fields, str(case_id))
        result["contract_validation"] = {"checked": True, "valid": validation["valid"],
                                         "required_fields": required_fields,
                                         "missing_fields": validation["missing_fields"],
                                         "null_required_fields": validation["null_fields"],
                                         "case_id_expected": case_id,
                                         "auto_mapped_fields": sorted(auto_values),
                                         "auto_mapping_basis": mapping_basis,
                                         "needs_agent_mapping": unresolved_fields}
        result["output_contract"]["auto_mapped_fields"] = sorted(auto_values)
        result["output_contract"]["needs_agent_mapping"] = unresolved_fields
        result["output_contract"]["contract_fill_status"] = "auto_mapped_needs_review" if auto_values else "pending_explicit_mapping"
        log.append(f"Output contract: required={len(required_fields)} auto_mapped={len(auto_values)} unresolved={len(unresolved_fields)}")
    write_json(outdir / "analysis_evidence.json", canonical_evidence)
    write_json(outdir / "result.json", result)
    (outdir / "report.md").write_text(build_report(result), encoding="utf-8")
    log.append(f"Completed: status={status} datasets={len(datasets_out)} results={len(all_results)} artifacts={len(artifacts)}")
    (outdir / "run.log").write_text("\n".join(log) + "\n", encoding="utf-8")
    return result


def finalize_output(case_path: Optional[Path], canonical_path: Path, values_path: Path, out_path: Path) -> dict:
    canonical = json.loads(canonical_path.read_text(encoding="utf-8-sig"))
    values = json.loads(values_path.read_text(encoding="utf-8-sig"))
    if not isinstance(canonical, dict) or not isinstance(values, dict):
        raise ValueError("Canonical result and values overlay must both be JSON objects.")
    manifest = read_json_if_possible(case_path)
    cid, _ = case_identity(manifest, case_path or canonical_path)
    expected = canonical.get("case_id")
    cid = expected or cid
    if "case_id" in values and str(values["case_id"]) != str(cid):
        raise ValueError(f"case_id mismatch: expected {cid!r}, overlay has {values['case_id']!r}.")
    required = contract_field_names(extract_output_contract(manifest))
    merged = dict(canonical)
    for k, v in values.items():
        if k == "case_id":
            continue
        merged[k] = v
    merged["case_id"] = cid
    merged.setdefault("sources", canonical.get("sources", []))
    merged.setdefault("uncertainty", canonical.get("uncertainty", []))
    merged.setdefault("change_record", canonical.get("change_record", []))
    merged.setdefault("artifacts", canonical.get("artifacts", []))
    validation = validate_result_object(merged, required, str(cid))
    merged["contract_validation"] = {"checked": True, "valid": validation["valid"], "required_fields": required,
                                     "missing_fields": validation["missing_fields"], "null_required_fields": validation["null_fields"],
                                     "case_id_expected": cid, "overlay_fields": [k for k in values if k != "case_id"]}
    if "output_contract" in merged and isinstance(merged["output_contract"], dict):
        merged["output_contract"] = dict(merged["output_contract"])
        merged["output_contract"]["contract_fill_status"] = "filled_and_validated" if validation["valid"] else "incomplete"
        merged["output_contract"]["needs_agent_mapping"] = validation["missing_fields"] + validation["null_fields"]
    # canonical evidence file may be same path as output; atomic replacement means read-before-write is already complete.
    write_json(out_path, merged)
    if not validation["valid"]:
        raise ValueError("Contract validation failed: " + json.dumps(validation, ensure_ascii=False))
    return {"status": "ok", "out": str(out_path), "case_id": cid, **validation}


def validate_result_object(result: dict, required: list[str], expected_case_id: str) -> dict:
    missing, nulls = [], []
    for k in required:
        if k not in result:
            missing.append(k)
        elif result[k] is None:
            nulls.append(k)
    # case_id, status and provenance companions are required by the runtime contract even without output_contract.
    mandatory = ["case_id", "status", "sources", "uncertainty", "change_record", "artifacts"]
    missing_mandatory = [k for k in mandatory if k not in result]
    null_mandatory = [k for k in mandatory if k in result and result[k] is None]
    nonfinite = _meaningful_nonfinite(result)
    cid_ok = str(result.get("case_id")) == str(expected_case_id)
    # Null placeholders are acceptable only for an explicitly non-ok/partial result.
    # An "ok" result with null contract outputs still needs attention before finalization.
    partial_null_ok = str(result.get("status")) in {"partial", "insufficient_evidence", "blocked", "failed"}
    unresolved_nulls = [] if partial_null_ok else (nulls + null_mandatory)
    valid = not (missing or unresolved_nulls or missing_mandatory or nonfinite) and cid_ok
    return {"valid": valid, "required_fields": required, "missing_fields": missing, "null_fields": nulls,
            "missing_mandatory": missing_mandatory, "null_mandatory": null_mandatory, "nonfinite_paths": nonfinite,
            "case_id": result.get("case_id"), "case_id_matches": cid_ok,
            "status": result.get("status")}


def cmd_inspect(args: argparse.Namespace) -> int:
    inp = Path(args.input)
    manifest_path = resolve_manifest(inp, args.case)
    manifest = read_json_if_possible(manifest_path)
    tables, _, notes = discover_inputs(inp, manifest_path, manifest)
    inv = {"tool": TOOL, "case_id": case_identity(manifest, inp)[0], "manifest": str(manifest_path) if manifest_path else None,
           "task_file": str(find_task_file(inp, manifest_path)), "datasets": []}
    for t in tables:
        schema = core.infer_schema(t, t.get("_units", {}))
        inv["datasets"].append({"dataset_id": t["dataset_id"], "source": t["source"], "rows": len(t["rows"]),
                                "columns": [{"name": s["name"], "role": s["role"], "unit": s["unit"], "missing": s["n_missing"],
                                             "invalid_numeric": s["n_numeric_invalid"], "unique": s["unique_nonmissing"]} for s in schema]})
    inv["notes"] = notes
    inv["output_contract"] = extract_output_contract(manifest)
    if args.out:
        write_json(Path(args.out), inv)
    print(json.dumps(json_safe(inv), ensure_ascii=False, indent=2))
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    out = Path(args.out)
    try:
        result = analyze_pipeline(Path(args.input), out, Path(args.work), case_arg=args.case, plan_path=args.plan,
                                  seed_arg=args.seed, bootstrap_arg=args.bootstrap, alpha_arg=args.alpha,
                                  figures=not args.no_figures)
        summary = {"status": result["status"], "case_id": result["case_id"], "analysis_mode": result["analysis_mode"],
                   "datasets": len(result["datasets"]), "results": len(result["results"]),
                   "primary_results": [{"dataset_id": p["dataset_id"], "id": p["id"], "type": p["type"], "status": p.get("status"),
                                        "method": p.get("method")} for p in result["primary_results"]],
                   "output_contract_required": result["output_contract"]["required_fields"],
                   "output_contract_needs_mapping": result["output_contract"]["needs_agent_mapping"],
                   "outputs": {"result": str(out / "result.json"), "report": str(out / "report.md")}}
        print(json.dumps(json_safe(summary), ensure_ascii=False, indent=2))
        return 0 if result["status"] != "failed" else 1
    except Exception as exc:
        err = {"schema_version": TOOL["schema"], "tool": TOOL, "case_id": "unknown_case", "status": "failed",
               "status_reasons": [type(exc).__name__ + ": " + str(exc)], "sources": [], "uncertainty": ["Analysis pipeline failed before completion; no result should be treated as valid."],
               "change_record": [{"seq": 1, "action": "pipeline_exception", "type": type(exc).__name__, "message": str(exc)}],
               "artifacts": ["result.json", "run.log"], "error_traceback": traceback.format_exc()}
        try:
            write_json(out / "result.json", err)
            out.mkdir(parents=True, exist_ok=True)
            (out / "run.log").write_text(traceback.format_exc(), encoding="utf-8")
        except Exception:
            pass
        print(err["status_reasons"][0], file=sys.stderr)
        return 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="statlab", description="StatAudit: evidence-first, assumption-aware statistical analysis for tabular inputs.")
    p.add_argument("--version", action="version", version=f"StatAudit statlab {core.VERSION}")
    sub = p.add_subparsers(dest="command", required=True)
    ins = sub.add_parser("inspect", help="Discover inputs, infer roles/units, and print inventory (no inference).")
    ins.add_argument("--input", default="/input")
    ins.add_argument("--case", default=None, help="Explicit manifest path (default: INPUT/case.json if present).")
    ins.add_argument("--out", default=None, help="Optional inventory JSON output path.")
    ins.set_defaults(func=cmd_inspect)
    an = sub.add_parser("analyze", help="Run auto exploratory analysis or an explicit plan.")
    an.add_argument("--input", default="/input")
    an.add_argument("--out", default="/app/output")
    an.add_argument("--work", default="/app/work")
    an.add_argument("--case", default=None)
    an.add_argument("--plan", default=None, help="Plan JSON. Omit for evidence-first auto screening.")
    an.add_argument("--seed", type=int, default=None)
    an.add_argument("--bootstrap", type=int, default=None)
    an.add_argument("--alpha", type=float, default=None)
    an.add_argument("--no-figures", action="store_true")
    an.set_defaults(func=cmd_analyze)
    fin = sub.add_parser("finalize", help="Overlay explicitly mapped output_contract values onto canonical result.json and validate.")
    fin.add_argument("--input", default="/input/case.json")
    fin.add_argument("--canonical", required=True)
    fin.add_argument("--values", required=True)
    fin.add_argument("--out", required=True)
    fin.set_defaults(func=lambda a: _finish_command(fin, a))
    val = sub.add_parser("validate-output", help="Validate case_id, mandatory companions, and non-null output_contract fields.")
    val.add_argument("--input", default="/input/case.json")
    val.add_argument("--result", required=True)
    val.set_defaults(func=lambda a: _finish_command(val, a))
    return p


def _finish_command(parser: argparse.ArgumentParser, args: argparse.Namespace) -> int:
    try:
        if args.command == "finalize":
            print(json.dumps(json_safe(finalize_output(Path(args.input), Path(args.canonical), Path(args.values), Path(args.out))), ensure_ascii=False, indent=2))
            return 0
        result = json.loads(Path(args.result).read_text(encoding="utf-8-sig"))
        manifest = read_json_if_possible(Path(args.input))
        exp, _ = case_identity(manifest, Path(args.input))
        exp = result.get("case_id") or exp
        required = contract_field_names(extract_output_contract(manifest))
        rep = validate_result_object(result, required, str(exp))
        print(json.dumps(json_safe(rep), ensure_ascii=False, indent=2))
        return 0 if rep["valid"] else 2
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": type(exc).__name__ + ": " + str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
