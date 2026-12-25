"""阶段 6：独立对账核验脚本（纯 Python 3 标准库）。

从原始输入文件/SQLite 只读重算关键指标，反向校验：
1. 输入文件未被篡改（SHA256 与 run_manifest.json 一致）
2. 所有声明的输出产物真实存在且 SHA256 一致
3. 行守恒（输入行数 == 清洗输出行数，零静默丢行）
4. 核心统计量独立复算（n / mean / median / sd）与 stats_summary.json 对账一致
5. analysis_report.md 中关键指标与结构化 JSON（report_claims_index.json）一致
6. 无 NaN / Infinity 脏值泄漏
7. 所有 SVG 图表文件非空且包含合法 <svg> / </svg>
8. step_ledger.jsonl 合法且记录完整
9. 若提供 case.json 与 result.json，核验原始 case_id 与全部 output_contract 键齐全
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import stat_math
import step_ingest
import step_pipeline


def _approx_eq(a: Any, b: Any, tol: float = 1e-6) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= tol * max(1.0, abs(float(a)), abs(float(b)))


def _has_nan_inf(obj: Any) -> bool:
    if isinstance(obj, float):
        return not math.isfinite(obj)
    if isinstance(obj, dict):
        return any(_has_nan_inf(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_nan_inf(v) for v in obj)
    return False


_SVG_NAN_RE = re.compile(r"\bnan\b", re.IGNORECASE)


def verify_output(
    out_dir: Path,
    case_json: Path | None = None,
    result_json: Path | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def record(name: str, passed: bool, detail: Any = None) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    def warn(code: str, detail: Any = None) -> None:
        warnings.append({"code": code, "severity": "WARNING", "blocking": False, "detail": detail})

    manifest_path = out_dir / "run_manifest.json"
    if not manifest_path.exists():
        record("manifest_exists", False, "missing run_manifest.json")
        return {"overall_passed": False, "passed_count": 0, "total_count": 1, "checks": checks}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    record("manifest_exists", True, str(manifest_path))

    # 1. 输入不可变性 SHA256
    inp = manifest.get("input") or {}
    inp_path = Path(inp["path"]) if inp.get("path") else None
    if inp_path and inp_path.exists():
        actual_sha = step_ingest.sha256_file(inp_path)
        record("input_immutability_sha256", actual_sha == inp.get("sha256"), {
            "expected": inp.get("sha256"), "actual": actual_sha,
        })
    else:
        record("input_immutability_sha256", False, f"input_missing:{inp_path}")

    # 2. 输出产物 SHA256 完整性
    mismatches: list[str] = []
    missing_files: list[str] = []
    for rel, exp_sha in (manifest.get("output_hashes") or {}).items():
        fp = out_dir / rel
        if not fp.exists():
            missing_files.append(rel)
        elif step_ingest.sha256_file(fp) != exp_sha:
            mismatches.append(rel)
    record("output_hashes_match", not missing_files and not mismatches, {
        "missing": missing_files, "mismatched": mismatches,
    })

    # 3. 必需 JSON 加载与行守恒
    cleaning = json.loads((out_dir / "cleaning_report.json").read_text(encoding="utf-8"))
    stats = json.loads((out_dir / "stats_summary.json").read_text(encoding="utf-8"))
    charts = json.loads((out_dir / "chart_recommendations.json").read_text(encoding="utf-8"))
    claims_idx = json.loads((out_dir / "report_claims_index.json").read_text(encoding="utf-8"))
    spec_applied = json.loads((out_dir / "pipeline_spec_applied.json").read_text(encoding="utf-8"))
    report_md = (out_dir / "analysis_report.md").read_text(encoding="utf-8")

    cleaned_csv = out_dir / "cleaned_data.csv"
    with cleaned_csv.open("r", encoding="utf-8", newline="") as f:
        cleaned_rows = list(csv.reader(f))
    actual_clean_rows = max(0, len(cleaned_rows) - 1)
    row_ok = (
        cleaning.get("input_row_count") == cleaning.get("output_row_count")
        and actual_clean_rows == cleaning.get("output_row_count")
        and cleaning.get("rows_dropped_silently") == 0
    )
    record("row_conservation", row_ok, {
        "input": cleaning.get("input_row_count"),
        "reported_output": cleaning.get("output_row_count"),
        "actual_csv_rows": actual_clean_rows,
    })

    # 4. 从原始输入独立复算描述统计
    recompute_diffs: list[dict[str, Any]] = []
    if inp_path and inp_path.exists():
        try:
            spec_inp = dict(spec_applied["input"])
            spec_inp["path"] = str(inp_path)
            headers, raw_rows, _ = step_pipeline.load_input_table(spec_inp)
            hmap = (spec_applied.get("input") or {}).get("header_mapping") or {}
            mapped = [hmap.get(h, h) for h in headers]
            raw_sentinels = (spec_applied.get("cleaning") or {}).get("sentinel_tokens")
            sent_set = {str(x).strip().lower() for x in raw_sentinels} if raw_sentinels is not None else set(step_pipeline.DEFAULT_SENTINELS)
            keep_zero = bool((spec_applied.get("cleaning") or {}).get("keep_zero_as_numeric", True))
            if len(raw_rows) != cleaning.get("input_row_count"):
                recompute_diffs.append({"field": "input_row_count", "recomputed": len(raw_rows), "reported": cleaning.get("input_row_count")})
            for col, rep_desc in (stats.get("descriptive") or {}).items():
                if col not in mapped:
                    recompute_diffs.append({"col": col, "error": "column_missing_in_raw"})
                    continue
                ci = mapped.index(col)
                vals: list[float] = []
                for r in raw_rows:
                    raw_v = r[ci] if ci < len(r) else ""
                    v, _ = step_pipeline.parse_clean_float(raw_v, sent_set, keep_zero)
                    if v is not None:
                        vals.append(v)
                rd = stat_math.describe(vals)
                for k in ("n", "mean", "median", "sd"):
                    if not _approx_eq(rd.get(k), rep_desc.get(k)):
                        recompute_diffs.append({"col": col, "metric": k, "recomputed": rd.get(k), "reported": rep_desc.get(k)})
        except Exception as exc:
            recompute_diffs.append({"error": f"{type(exc).__name__}:{exc}"})
    record("independent_stats_recomputation", not recompute_diffs, {"diffs": recompute_diffs})

    # 5. report_claims_index 与 analysis_report.md 一致性校验
    missing_claims: list[dict[str, Any]] = []
    for cl in claims_idx.get("claims", []):
        val_txt = step_pipeline._fmt(cl.get("value"))
        if val_txt not in report_md:
            missing_claims.append({"claim_id": cl.get("claim_id"), "expected_text": val_txt})
    record("report_claims_present_in_markdown", not missing_claims, {"missing_claims": missing_claims[:10]})

    # 6. 无 NaN / Infinity
    bad_json = []
    for name, obj in (("cleaning", cleaning), ("stats", stats), ("charts", charts)):
        if _has_nan_inf(obj):
            bad_json.append(name)
    record("no_nan_or_inf", not bad_json, {"files_with_non_finite": bad_json})

    # 7. SVG 图表有效性
    bad_svgs: list[str] = []
    for ch in charts.get("charts", []):
        if ch.get("skipped"):
            continue
        p = Path(ch["path"])
        if not p.exists():
            bad_svgs.append(f"missing:{p.name}")
            continue
        txt = p.read_text(encoding="utf-8", errors="replace")
        if "<svg" not in txt or "</svg>" not in txt or _SVG_NAN_RE.search(txt):
            bad_svgs.append(f"invalid:{p.name}")
    record("svg_charts_valid", not bad_svgs, {"bad_svgs": bad_svgs})

    # 非致命启发式提示（仅记 WARNING，不阻断退出码 0）
    if importlib_missing_matplotlib():
        warn("optional_matplotlib_missing_svg_only", "未检测到 matplotlib，仅输出纯标准库矢量 SVG 图表")
    if not report_md.lstrip().startswith("#"):
        warn("report_heading_style_hint", "analysis_report.md 首行非 Markdown 标题")

    # 8. step_ledger.jsonl 完整性
    ledger_path = out_dir / "step_ledger.jsonl"
    ledger_entries = []
    ledger_ok = False
    if ledger_path.exists():
        try:
            for line in ledger_path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    ledger_entries.append(json.loads(line))
            ledger_ok = len(ledger_entries) >= 5 and all("step_id" in e and "status" in e for e in ledger_entries)
        except json.JSONDecodeError:
            ledger_ok = False
    record("step_ledger_valid", ledger_ok, {"entry_count": len(ledger_entries)})

    # 9. 可选：case.json 与 result.json 契约校验
    if case_json and result_json:
        case_data = json.loads(step_ingest.decode_bytes(case_json.read_bytes())["text"])
        res_data = json.loads(step_ingest.decode_bytes(result_json.read_bytes())["text"])
        req_keys = step_ingest.extract_contract_keys(case_data.get("output_contract"))
        miss_keys = [k for k in req_keys if k not in res_data]
        expected_cid = case_data.get("case_id") if case_data.get("case_id") is not None else case_data.get("id")
        actual_cid = res_data.get("case_id")
        if expected_cid is not None:
            cid_ok = actual_cid == expected_cid
        else:
            cid_ok = True
            if not (isinstance(actual_cid, str) and actual_cid.strip()):
                warn("result_case_id_missing_hint", "case.json 与 result.json 均未提供非空 case_id")
        record("result_case_id_match", cid_ok, {
            "expected": expected_cid, "actual": actual_cid,
        })
        record("result_output_contract_keys", not miss_keys, {"missing_keys": miss_keys, "required_count": len(req_keys)})
        if res_data.get("status") == "partial":
            warn("result_status_partial", "result.json 状态为 partial，请确认已在 uncertainty 中说明限制")

    passed_cnt = sum(1 for c in checks if c["passed"])
    return {
        "overall_passed": passed_cnt == len(checks),
        "passed_count": passed_cnt,
        "total_count": len(checks),
        "warning_count": len(warnings),
        "warnings": warnings,
        "checks": checks,
    }


def importlib_missing_matplotlib() -> bool:
    import importlib.util
    return importlib.util.find_spec("matplotlib") is None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="科研多步骤数据分析独立核验脚本")
    parser.add_argument("--out-dir", required=True, help="输出目录（如 /app/output）")
    parser.add_argument("--case-json", default=None, help="可选：/input/case.json 路径")
    parser.add_argument("--result-json", default=None, help="可选：/app/output/result.json 路径")
    parser.add_argument("--out", default=None, help="核验报告输出路径（默认 <out-dir>/verification_report.json）")
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir)
    res = verify_output(
        out_dir,
        case_json=Path(args.case_json) if args.case_json else None,
        result_json=Path(args.result_json) if args.result_json else None,
    )
    out_path = Path(args.out) if args.out else (out_dir / "verification_report.json")
    out_path.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[verify] overall_passed={res['overall_passed']} ({res['passed_count']}/{res['total_count']}) warnings={res.get('warning_count', 0)} out={out_path}")
    return 0 if res["overall_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
