#!/usr/bin/env python3
"""Checkpointed multi-step runner for StatAudit.

Chain: inspect -> analyze (import/audit/inference/figures/report) -> optional
contract overlay -> validate. Every stage writes a durable artifact and an
entry in pipeline_manifest.json. `resume` skips only stages whose prior state,
input signature and expected output files still match.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
STATLAB = HERE / "statlab.py"
TOOL_VERSION = "1.0.0"


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def sha256_file(path: Path) -> Optional[str]:
    if not path.is_file():
        return None
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def sig(path: Optional[Path]) -> Optional[str]:
    return sha256_file(path) if path else None


def file_record(path: Path, base: Optional[Path] = None) -> dict[str, Any]:
    try:
        shown = str(path.relative_to(base)) if base and path.is_relative_to(base) else str(path)
    except Exception:
        shown = str(path)
    return {"path": shown, "bytes": path.stat().st_size if path.is_file() else None,
            "sha256": sha256_file(path)}


def run_command(cmd: list[str], cwd: Path, timeout: int, env: dict[str, str]) -> tuple[int, str, str, float]:
    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=str(cwd), env=env, text=True, capture_output=True,
                           encoding="utf-8", errors="replace", timeout=timeout)
        return p.returncode, p.stdout, p.stderr, round(time.time() - t0, 3)
    except subprocess.TimeoutExpired as exc:
        return 124, str(exc.stdout or ""), f"stage timeout after {timeout}s", round(time.time() - t0, 3)
    except Exception as exc:
        return 125, "", type(exc).__name__ + ": " + str(exc), round(time.time() - t0, 3)


def tail(text: str, n: int = 4000) -> str:
    return text[-n:] if len(text) > n else text


def load_state(path: Path, signature: dict[str, Any]) -> dict[str, Any]:
    old = read_json(path)
    if isinstance(old, dict) and old.get("schema") == "stataudit.multistep/v1":
        if old.get("signature") == signature:
            return old
        # Same run settings but an updated plan/value file should invalidate
        # downstream stages rather than silently reusing stale evidence.
        return {"schema": "stataudit.multistep/v1", "tool_version": TOOL_VERSION,
                "created_at": old.get("created_at", utcnow()), "updated_at": utcnow(),
                "signature": signature, "stages": {}, "previous_signature_mismatch": True}
    return {"schema": "stataudit.multistep/v1", "tool_version": TOOL_VERSION,
            "created_at": utcnow(), "updated_at": utcnow(), "signature": signature, "stages": {}}


def stage_ok(rec: Optional[dict], outputs: list[Path]) -> bool:
    return bool(rec and rec.get("status") == "ok" and all(p.is_file() and p.stat().st_size > 0 for p in outputs))


def make_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="multistep", description="Checkpointed StatAudit multi-step pipeline")
    p.add_argument("--version", action="version", version=f"StatAudit multistep {TOOL_VERSION}")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("run", "resume"):
        q = sub.add_parser(name, help="Run the full chain (resume skips valid completed checkpoints).")
        q.add_argument("--input", default="/input")
        q.add_argument("--case", default=None)
        q.add_argument("--plan", default=None)
        q.add_argument("--values", default=None, help="Optional contract_values.json for finalize stage.")
        q.add_argument("--out", default="/app/output")
        q.add_argument("--work", default="/app/work")
        q.add_argument("--seed", type=int, default=None)
        q.add_argument("--bootstrap", type=int, default=None)
        q.add_argument("--alpha", type=float, default=None)
        q.add_argument("--no-figures", action="store_true")
        q.add_argument("--timeout", type=int, default=780, help="Per-stage timeout in seconds.")
        q.add_argument("--force", action="store_true")
    st = sub.add_parser("status", help="Print saved checkpoint state without running anything.")
    st.add_argument("--work", default="/app/work")
    st.add_argument("--out", default="/app/output")
    return p


def main() -> int:
    args = make_parser().parse_args()
    work, out = Path(args.work).resolve(), Path(args.out).resolve()
    state_path = work / "pipeline_state.json"
    manifest_out = out / "pipeline_manifest.json"
    if args.command == "status":
        state = read_json(state_path)
        if not isinstance(state, dict):
            print(json.dumps({"status": "no_state", "state_path": str(state_path)}, ensure_ascii=False))
            return 1
        print(json.dumps({"status": "ok", "state_path": str(state_path), "updated_at": state.get("updated_at"),
                          "stages": {k: {"status": v.get("status"), "returncode": v.get("returncode"),
                                        "duration_seconds": v.get("duration_seconds")}
                                     for k, v in (state.get("stages") or {}).items()}}, ensure_ascii=False, indent=2))
        return 0
    resume = args.command == "resume" and not args.force
    work.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    inp = Path(args.input).resolve()
    case_path = Path(args.case).resolve() if args.case else (inp / "case.json" if inp.is_dir() else inp.parent / "case.json")
    if not case_path.is_file():
        case_path = None
    plan_path = Path(args.plan).resolve() if args.plan else None
    values_path = Path(args.values).resolve() if args.values else None
    signature = {"input": str(inp), "case_sha256": sig(case_path), "plan_sha256": sig(plan_path),
                 "values_sha256": sig(values_path), "seed": args.seed, "bootstrap": args.bootstrap,
                 "alpha": args.alpha, "figures": not args.no_figures}
    state = load_state(state_path, signature) if resume else {
        "schema": "stataudit.multistep/v1", "tool_version": TOOL_VERSION,
        "created_at": utcnow(), "updated_at": utcnow(), "signature": signature, "stages": {}}
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    py = sys.executable
    inventory = work / "inventory.json"
    result_path, evidence_path, report_path = out / "result.json", out / "analysis_evidence.json", out / "report.md"
    stages = state.setdefault("stages", {})
    stage_order = ["inspect", "analyze", "finalize", "validate"]
    log: list[str] = []

    def execute(name: str, cmd: list[str], outputs: list[Path], ok_codes: tuple[int, ...] = (0,)) -> int:
        if resume and not args.force and stage_ok(stages.get(name), outputs):
            log.append(f"SKIP {name}: checkpoint valid")
            return 0
        previous = stages.get(name)
        # An actually re-executed stage invalidates every downstream
        # checkpoint, even when an older downstream file still exists.
        if name in stage_order:
            for later in stage_order[stage_order.index(name) + 1:]:
                stages.pop(later, None)
        started = utcnow()
        rc, stdout, stderr, elapsed = run_command(cmd, work, args.timeout, env)
        status = "ok" if rc == 0 else ("needs_review" if name == "validate" and rc == 2 else "failed")
        rec = {"stage": name, "status": status, "returncode": rc, "command": cmd,
               "started_at": started, "duration_seconds": elapsed,
               "outputs": [file_record(p) for p in outputs if p.exists()],
               "stdout_tail": tail(stdout), "stderr_tail": tail(stderr)}
        if previous:
            rec["previous_attempt"] = {k: previous.get(k) for k in ("status", "returncode", "duration_seconds")}
        stages[name] = rec
        log.append(f"{name}: status={status} rc={rc} elapsed={elapsed}s")
        write_json(state_path, state)
        return rc

    # Stage 1: inventory / field alignment.
    cmd = [py, str(STATLAB), "inspect", "--input", str(inp), "--out", str(inventory)]
    if case_path:
        cmd += ["--case", str(case_path)]
    rc_ins = execute("inspect", cmd, [inventory])
    # Stage 2: import + quality ledger + plan + diagnostics + inference + figures + report.
    if rc_ins == 0:
        cmd = [py, str(STATLAB), "analyze", "--input", str(inp), "--out", str(out), "--work", str(work)]
        if case_path:
            cmd += ["--case", str(case_path)]
        if plan_path:
            cmd += ["--plan", str(plan_path)]
        if args.seed is not None:
            cmd += ["--seed", str(args.seed)]
        if args.bootstrap is not None:
            cmd += ["--bootstrap", str(args.bootstrap)]
        if args.alpha is not None:
            cmd += ["--alpha", str(args.alpha)]
        if args.no_figures:
            cmd += ["--no-figures"]
        rc_an = execute("analyze", cmd, [result_path, evidence_path, report_path])
    else:
        stages["analyze"] = {"stage": "analyze", "status": "blocked", "reason": "inspect stage failed"}
        rc_an = 125
    # Stage 3 (optional): explicit contract overlay, then validation.
    rc_fin: Optional[int] = None
    if rc_an == 0 and values_path:
        cmd = [py, str(STATLAB), "finalize", "--input", str(case_path or ""), "--canonical", str(result_path),
               "--values", str(values_path), "--out", str(result_path)]
        rc_fin = execute("finalize", cmd, [result_path], ok_codes=(0,))
    rc_val: Optional[int] = None
    if rc_an == 0 and (rc_fin in (None, 0)):
        cmd = [py, str(STATLAB), "validate-output", "--input", str(case_path or ""), "--result", str(result_path)]
        rc_val = execute("validate", cmd, [result_path], ok_codes=(0, 2))
    # Durable stage index/receipt, also embedded into an existing result object only as an artifact listing.
    final_result = read_json(result_path)
    analysis_status = final_result.get("status") if isinstance(final_result, dict) else None
    validation = final_result.get("contract_validation") if isinstance(final_result, dict) else None
    if rc_an != 0:
        overall = "failed" if rc_ins != 0 else "analysis_failed"
        exit_code = 1
    elif rc_val == 0:
        overall, exit_code = "completed", 0
    elif rc_val == 2:
        overall, exit_code = "needs_contract_review", 3
    else:
        overall, exit_code = "needs_review", 3
    state["updated_at"] = utcnow()
    state["overall"] = overall
    state["analysis_status"] = analysis_status
    state["exit_code"] = exit_code
    write_json(state_path, state)
    manifest = {
        "schema": "stataudit.multistep.manifest/v1", "tool_version": TOOL_VERSION,
        "created_at": state.get("created_at"), "updated_at": state["updated_at"],
        "overall": overall, "analysis_status": analysis_status, "exit_code": exit_code,
        "invocation": {"command": args.command, "input": str(inp), "case": str(case_path), "out": str(out), "work": str(work)},
        "signature": signature, "stages": stages,
        "stage_artifacts": {"inventory": str(inventory), "result": str(result_path),
                            "analysis_evidence": str(evidence_path), "report": str(report_path)},
        "contract_validation": validation,
        "review_required": bool(final_result.get("output_contract", {}).get("needs_agent_mapping")) if isinstance(final_result, dict) else True,
        "run_log": log,
    }
    write_json(manifest_out, manifest)
    if isinstance(final_result, dict):
        arts = final_result.setdefault("artifacts", [])
        if isinstance(arts, list) and "pipeline_manifest.json" not in arts:
            arts.append("pipeline_manifest.json")
            # Keep result.json as a truthful final receipt; analysis_evidence.json
            # remains the untouched pre-overlay computation record.
            write_json(result_path, final_result)
    print(json.dumps({"overall": overall, "analysis_status": analysis_status, "exit_code": exit_code,
                      "stages": {k: {"status": v.get("status"), "returncode": v.get("returncode"),
                                    "duration_seconds": v.get("duration_seconds")} for k, v in stages.items()},
                      "manifest": str(manifest_out), "result": str(result_path)}, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
