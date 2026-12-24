"""阶段 6：独立对账核验脚本 v3（纯 Python 3 标准库）。

硬核对 ZNN 84 分级证据闭环：
1. 输入文件未被篡改（SHA256 与 run_manifest.json 一致）
2. 所有声明的输出产物真实存在且 SHA256 一致
3. 行守恒（输入行数 == 清洗输出行数，零静默丢行）
4. 核心统计量独立复算（n / mean / median / sd）与 stats_summary.json 对账一致
5. 头条数字硬对账：主结论中的 p、p_bh、R²、BP 异方差 p、残差正态性 p、配对 p、卡方/Fisher p
   必须真实出现在 analysis_report.md 中且与 stats_summary.json / report_claims_index.json 一致
6. ols_residuals.csv 行数与 OLS n 对齐且无 NaN/Inf
7. 无 NaN / Infinity 脏值泄漏（含 multi_table_summary.json / sql_audit.json）
8. 所有图表文件（SVG / PNG / PDF，含 ols_diagnostics）真实存在、非空且魔数有效
9. step_ledger.jsonl 合法且记录完整
10. 若提供 case.json 与 result.json，核验原始 case_id 与全部 output_contract 键齐全
"""
from __future__ import annotations

import argparse
import csv
import json
import math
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


def _validate_chart_file(path: Path, fmt: str) -> str | None:
    if not path.exists():
        return f"missing:{path.name}"
    if path.stat().st_size == 0:
        return f"empty:{path.name}"
    if fmt == "svg":
        txt = path.read_text(encoding="utf-8", errors="replace")
        if "<svg" not in txt or "</svg>" not in txt or "nan" in txt.lower():
            return f"invalid_svg:{path.name}"
    elif fmt == "png":
        if path.read_bytes()[:8] != b"\x89PNG\r\n\x1a\n":
            return f"invalid_png_magic:{path.name}"
    elif fmt == "pdf":
        if path.read_bytes()[:5] != b"%PDF-":
            return f"invalid_pdf_magic:{path.name}"
    return None


def verify_output(
    out_dir: Path,
    case_json: Path | None = None,
    result_json: Path | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def record(name: str, passed: bool, detail: Any = None) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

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
        record("input_immutability_sha256", actual_sha == inp.get("sha256"), {"expected": inp.get("sha256"), "actual": actual_sha})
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
    record("output_hashes_match", not missing_files and not mismatches, {"missing": missing_files, "mismatched": mismatches})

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
            headers, raw_rows, _ = step_pipeline.load_input_table(spec_applied["input"])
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

    # 5. report_claims_index 与头条统计量硬对账（p / p_bh / R² / BP p / 配对 p / 卡方 p）
    missing_claims: list[dict[str, Any]] = []
    for cl in claims_idx.get("claims", []):
        val_txt = step_pipeline._fmt(cl.get("value"))
        if val_txt not in report_md:
            missing_claims.append({"claim_id": cl.get("claim_id"), "expected_text": val_txt})
    headline_missing: list[dict[str, Any]] = []
    if stats.get("group_comparisons"):
        g0 = stats["group_comparisons"][0]
        for label, v in (("primary_group_p", g0.get("recommended_p_value")), ("primary_group_p_bh", g0.get("recommended_p_adjusted"))):
            if v is not None and step_pipeline._fmt(v) not in report_md:
                headline_missing.append({"headline": label, "expected": step_pipeline._fmt(v)})
    ols = stats.get("ols_regression") or {}
    if ols and not ols.get("error"):
        for label, v in (
            ("ols_r2", ols.get("r_squared")),
            ("ols_bp_p", (ols.get("breusch_pagan") or {}).get("p_value")),
            ("ols_resid_norm_p", (ols.get("residual_normality") or {}).get("p_value")),
        ):
            if v is not None and step_pipeline._fmt(v) not in report_md:
                headline_missing.append({"headline": label, "expected": step_pipeline._fmt(v)})
    for idx_p, pt in enumerate(stats.get("paired_tests") or []):
        if not pt.get("error"):
            for label, v in ((f"paired_t_p_{idx_p}", pt["paired_t"]["p_value"]), (f"wilcoxon_p_{idx_p}", pt["wilcoxon_signed_rank"]["p_value"])):
                if v is not None and step_pipeline._fmt(v) not in report_md:
                    headline_missing.append({"headline": label, "expected": step_pipeline._fmt(v)})
    for idx_c, ct in enumerate(stats.get("contingency_tests") or []):
        if not ct.get("error") and ct.get("p_value") is not None:
            if step_pipeline._fmt(ct["p_value"]) not in report_md:
                headline_missing.append({"headline": f"chi2_p_{idx_c}", "expected": step_pipeline._fmt(ct["p_value"])})
    record("report_claims_and_headlines_match", not missing_claims and not headline_missing, {
        "missing_claims": missing_claims[:10], "headline_missing": headline_missing,
    })

    # 6. OLS 残差 CSV 一致性
    resid_ok = True
    resid_detail: Any = "no_ols"
    if ols and not ols.get("error") and ols.get("residuals_csv_path"):
        rp = Path(ols["residuals_csv_path"])
        if not rp.exists():
            resid_ok, resid_detail = False, f"missing:{rp.name}"
        else:
            with rp.open("r", encoding="utf-8", newline="") as f:
                rrows = list(csv.reader(f))
            n_r = max(0, len(rrows) - 1)
            has_bad = any("nan" in c.lower() or "inf" in c.lower() for r in rrows[1:] for c in r)
            resid_ok = (n_r == ols.get("n")) and not has_bad
            resid_detail = {"expected_n": ols.get("n"), "actual_rows": n_r, "has_nan_inf": has_bad}
    record("ols_residuals_csv_valid", resid_ok, resid_detail)

    # 7. 无 NaN / Infinity
    bad_json = []
    json_targets: list[tuple[str, Any]] = [("cleaning", cleaning), ("stats", stats), ("charts", charts)]
    for opt_name in ("sql_audit.json", "multi_table_summary.json"):
        op = out_dir / opt_name
        if op.exists():
            json_targets.append((opt_name, json.loads(op.read_text(encoding="utf-8"))))
    for name, obj in json_targets:
        if _has_nan_inf(obj):
            bad_json.append(name)
    record("no_nan_or_inf", not bad_json, {"files_with_non_finite": bad_json})

    # 8. 图表有效性（SVG / PNG / PDF 全格式魔数校验）
    bad_charts: list[str] = []
    for ch in charts.get("charts", []):
        if ch.get("skipped"):
            continue
        files_map = ch.get("files") or {"svg": ch["path"]}
        for fmt, fp in files_map.items():
            err = _validate_chart_file(Path(fp), fmt)
            if err:
                bad_charts.append(err)
    record("charts_valid_all_formats", not bad_charts, {"bad_charts": bad_charts, "formats_exported": charts.get("formats_exported")})

    # 9. step_ledger.jsonl 完整性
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

    # 10. 可选：case.json 与 result.json 契约校验
    if case_json and result_json:
        case_data = json.loads(case_json.read_text(encoding="utf-8"))
        res_data = json.loads(result_json.read_text(encoding="utf-8"))
        req_keys = step_ingest.extract_contract_keys(case_data.get("output_contract"))
        miss_keys = [k for k in req_keys if k not in res_data]
        cid_ok = res_data.get("case_id") == case_data.get("case_id")
        record("result_case_id_match", cid_ok, {"expected": case_data.get("case_id"), "actual": res_data.get("case_id")})
        record("result_output_contract_keys", not miss_keys, {"missing_keys": miss_keys, "required_count": len(req_keys)})

    passed_cnt = sum(1 for c in checks if c["passed"])
    return {
        "overall_passed": passed_cnt == len(checks),
        "passed_count": passed_cnt,
        "total_count": len(checks),
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="科研多步骤数据分析独立核验脚本 v3")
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
    print(f"[verify] overall_passed={res['overall_passed']} ({res['passed_count']}/{res['total_count']}) out={out_path}")
    return 0 if res["overall_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
