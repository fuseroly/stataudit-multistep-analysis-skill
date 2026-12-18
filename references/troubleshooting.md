# Troubleshooting and recovery

## Interpreter / dependency failure

Run `"$PY" "$SKILL_DIR/scripts/statlab.py" --version` first. The CLI needs NumPy+SciPy. If `python3` lacks them, try another existing environment (`python`, a scientific venv) or install only declared requirements into the runtime if permitted. Do not claim analyses ran when import failed. matplotlib absence disables figures only; textual/numeric evidence still works (`--no-figures` for clarity). XLSX needs a reader; if absent record the failure and convert using an installed spreadsheet interface—never fabricate sheet contents.

## Input is not discovered

Run `inspect` and read `notes`. Supported: CSV/TSV/semicolon text, JSON/JSONL record or column tables, inline manifest row lists, SQLite `.db/.sqlite/.sqlite3` tables/views. A `.xlsx/.parquet/.sav/.dta` without installed reader is reported as unparsed. A manifest with only paths to files outside `/input` is not followed automatically; copy/read the actual authorized material into `/app/work` or pass its actual existing directory with `--input`. Do not treat task prose numbers as a dataset.

## Wrong table or duplicate-looking analyses

Auto analyzes every discovered table, including raw SQLite tables and any supplied query. That is useful for inventory but can repeat the same rows in multiple views. Read `dataset_id`, `source.format`, `source.table`, and `source.query`. For substantive reporting choose the actual requested view; plan `dataset` selects it. Do not sum counts across overlapping views as if independent samples.

## Mixed types / units

Numeric-looking columns with ≥80% valid numeric values are numeric; minority text is counted invalid and excluded per analysis. If a unit-bearing string (`5 mg`) is not numeric, column becomes categorical/text and numeric summaries are unavailable. Do not patch raw values blindly: determine unit semantics, record a deterministic conversion, preserve raw snapshot, and then rerun on converted table. Unspecified units stay unspecified. Differential units across paired columns produce warnings.

## Duplicates / outliers / missingness

Default retains. `result.json.datasets[*].audit.duplicates` lists extra rows and row IDs. `drop_exact` is appropriate only for confirmed exact data-entry duplicates; explain the provenance in the final interpretation. Never drop legitimate identical observations just to inflate significance.

Tail flags are not errors. Inspect values/provenance, plots and `sensitivity`. If the task pre-specifies excluding a measurement-error criterion, create that justified analysis view with code and report both original and excluded sensitivity; built-in policy only flags/retains. Missing outcomes are never zero. High missingness threatens bias; no MCAR/MAR assumption is silently made. Complete-case n/exclusions are attached to each result. Proper multiple imputation or missing-not-at-random modeling is outside the built-ins—state that boundary if the task requires it.

## Non-significant, underpowered or degenerate

Small n, constant groups, zero variance, zero paired differences or too many parameters yield `insufficient_evidence` with a reason. Report the descriptive evidence and uncertainty; do not force a t-test/effect/CI. A non-significant primary is not equivalence. No sample-size/power calculation is included (outside this statistical interpretation Skill's scope); do not invent post-hoc power.

## Assumptions fail or test disagreement

Read `assumptions` and `method_selection.reason`. Primary follows fixed diagnostics. Sensitivity results are expected to differ sometimes; do not switch primary to whichever is significant. Interpret robustly: emphasize effect/CI magnitude, possible distribution-shape effects for ranks, outlier influence, and limited sample. Independence/pairing cannot be tested from table; if provenance says paired, use paired plan (real aligned columns) or obtain a reshape with a documented pairing key. If clustered/repeated, standard tests assuming independence are not valid; use appropriate modeling or state not estimable by built-ins.

## SQLite or query failure

SQLite opened with `PRAGMA query_only=ON`; only one read-only `SELECT`/`WITH` statement from `case.json` or `.sql` is attempted. Errors such as missing table/column are in `input_notes` (`kind:"query_failed"`) and never fabricated as empty successful results. Check `inspect` actual table/column names, fix the query or reference the raw table in plan. Built-in executes each supplied valid query against every SQLite file; if multiple DBs are unrelated, inspect result sources or create a small manifest/script targeted to the correct DB.

## Output contract mapping problems

`validate-output` exit 2/code invalid: read `missing_fields`, `null_fields`, `missing_mandatory`, `nonfinite_paths`, `case_id_matches`. Missing key → add exact original spelling to overlay. Null for `ok` → locate required computed result; if genuinely unavailable, status must honestly be partial/insufficient and explanation mapped, not `ok`. Wrong case → do not overwrite; inspect actual `case_id`. `finalize` on missing/unreadable values returns nonzero without a valid merged file. Keep pre-overlay copy `analysis_evidence.json`; it is not overwritten by finalize.

## Rerun / version control

The engine is deterministic for fixed input/seed/options; rerunning overwrites its own known output paths but leaves raw input untouched. Keep input hash and seed in final evidence. Do not put tokens, credentials or private data into Skill files or report; the CLI needs no network. Standard library + declared packages only. `python -m py_compile` or developer tests can verify syntax; no precomputed official outputs are stored in this Skill.
