#!/usr/bin/env python3
"""统计分析结果独立核验器（纯 Python 3 标准库）。

核验项目：
1. 核心产物完备性与 JSON/JSONL 合法性；
2. 输入文件不可变性（SHA256 对账）；
3. 输出产物哈希对账（run_manifest.json）；
4. 行守恒等式（原始行 = 分析行 + 精确去重 + 主键冲突隔离）；
5. 统计量数值合理性（p ∈ [0,1]、CI 下界 <= 上界、校正 p >= 原始 p、R² ∈ [0,1]）；
6. 报告与 JSON 程序化一致性（防止人工篡改报告中的行数或关键统计数字）；
7. SQLite 查询只读审计（禁止 INSERT/UPDATE/DELETE/DROP/ALTER 等写操作）；
8. result.json 对 case.json 的 case_id 与 output_contract 字段完整性。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

FORBIDDEN_SQL_RE = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|VACUUM)\b", re.IGNORECASE)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _fmt_num(x: Any, digits: int = 4) -> str:
    if x is None:
        return "NA"
    if isinstance(x, (int, float)):
        if math.isnan(x):
            return "NaN"
        if math.isinf(x):
            return "inf" if x > 0 else "-inf"
        if x != 0.0 and abs(x) < 1e-3:
            return f"{x:.3e}"
        return f"{x:.{digits}f}"
    return str(x)


def _check_p(val: Any, label: str, errors: List[str]) -> None:
    if val is None:
        return
    if not isinstance(val, (int, float)) or not math.isfinite(val) or val < -1e-12 or val > 1.0 + 1e-12:
        errors.append(f"p 值越界或非法：{label} = {val}")


def _check_ci(ci: Any, label: str, errors: List[str]) -> None:
    if ci is None:
        return
    if not isinstance(ci, list) or len(ci) != 2:
        errors.append(f"置信区间格式非法：{label} = {ci}")
        return
    lo, hi = ci
    if lo is None or hi is None:
        return
    if not (math.isfinite(lo) and math.isfinite(hi) and lo <= hi + 1e-12):
        errors.append(f"置信区间下界大于上界或非有限：{label} = {ci}")


def verify_directory(
    out_dir: Path,
    case_json: Path | None = None,
    result_json: Path | None = None,
) -> Dict[str, Any]:
    checks: List[Dict[str, Any]] = []

    def add_check(name: str, passed: bool, details: str = "") -> None:
        checks.append({"check": name, "passed": bool(passed), "details": details})

    required_files = [
        "raw_snapshot.csv",
        "cleaned.csv",
        "row_quality.csv",
        "analysis_evidence.json",
        "analysis_results.json",
        "report.md",
        "analysis_report.md",
        "cleaning_audit.json",
        "sql_query_log.json",
        "run_manifest.json",
        "plan_applied.json",
        "change_log.jsonl",
        "run.log",
    ]
    missing_files = [fn for fn in required_files if not (out_dir / fn).exists()]
    add_check(
        "required_artifacts_present",
        len(missing_files) == 0,
        f"缺失文件: {missing_files}" if missing_files else "核心产物齐全",
    )
    if missing_files:
        return {"overall_passed": False, "checks": checks}

    # 读取产物
    try:
        results_doc = json.loads((out_dir / "analysis_evidence.json").read_text(encoding="utf-8"))
        audit = json.loads((out_dir / "cleaning_audit.json").read_text(encoding="utf-8"))
        sql_log = json.loads((out_dir / "sql_query_log.json").read_text(encoding="utf-8"))
        manifest = json.loads((out_dir / "run_manifest.json").read_text(encoding="utf-8"))
        report_text = (out_dir / "report.md").read_text(encoding="utf-8")
        cl_lines = (out_dir / "change_log.jsonl").read_text(encoding="utf-8").splitlines()
        for ln in cl_lines:
            if ln.strip():
                json.loads(ln)
        add_check("artifacts_valid_utf8_json", True, "全部 JSON/JSONL 解析正常")
    except Exception as exc:
        add_check("artifacts_valid_utf8_json", False, f"{type(exc).__name__}: {exc}")
        return {"overall_passed": False, "checks": checks}

    # 2. 输入不可变性
    raw_src_path = str(manifest.get("source_path") or "").strip()
    src_path = Path(raw_src_path) if raw_src_path else None
    expected_src_sha = manifest.get("source_sha256")
    if src_path is not None and src_path.is_file() and expected_src_sha:
        actual_src_sha = sha256_file(src_path)
        add_check(
            "input_immutability_sha256",
            actual_src_sha == expected_src_sha,
            "输入 SHA256 与运行清单一致" if actual_src_sha == expected_src_sha else f"输入已被修改或替换：{actual_src_sha} != {expected_src_sha}",
        )
    else:
        add_check("input_immutability_sha256", False, f"输入文件不可访问或缺少 SHA256: {src_path}")

    # 3. 输出哈希对账
    hash_mismatches: List[str] = []
    for fn, exp_h in (manifest.get("output_hashes") or {}).items():
        fp = out_dir / fn
        if not fp.exists():
            hash_mismatches.append(f"{fn}(missing)")
        else:
            act_h = sha256_file(fp)
            if act_h != exp_h:
                hash_mismatches.append(f"{fn}(hash_mismatch)")
    add_check(
        "output_hashes_match_manifest",
        len(hash_mismatches) == 0,
        "全部输出哈希与清单一致" if not hash_mismatches else f"哈希不一致: {hash_mismatches}",
    )

    # 4. 行守恒（JSON + 实际 CSV 快照交叉校验）
    rc = audit.get("row_conservation", {})
    n_raw = rc.get("n_raw")
    n_dup = rc.get("n_exact_duplicates_removed")
    n_quar = rc.get("n_pk_conflict_quarantined")
    n_ready = rc.get("n_analysis_ready")
    import csv as _csv
    with (out_dir / "raw_snapshot.csv").open("r", encoding="utf-8", newline="") as _rf:
        raw_csv_rows = max(0, sum(1 for _ in _csv.reader(_rf)) - 1)
    with (out_dir / "cleaned.csv").open("r", encoding="utf-8", newline="") as _cf:
        clean_csv_rows = max(0, sum(1 for _ in _csv.reader(_cf)) - 1)
    with (out_dir / "row_quality.csv").open("r", encoding="utf-8", newline="") as _qf:
        rq_rows = list(_csv.DictReader(_qf))
    rq_kept = sum(1 for r in rq_rows if r.get("disposition") == "kept")
    rq_dup = sum(1 for r in rq_rows if r.get("disposition") == "dedup_removed")
    rq_quar = sum(1 for r in rq_rows if r.get("disposition") == "pk_conflict_quarantined")
    conserved = (
        isinstance(n_raw, int)
        and isinstance(n_dup, int)
        and isinstance(n_quar, int)
        and isinstance(n_ready, int)
        and n_raw == n_ready + n_dup + n_quar
        and n_ready >= 0
        and raw_csv_rows == n_raw
        and clean_csv_rows == n_ready
        and rq_kept == n_ready
        and rq_dup == n_dup
        and rq_quar == n_quar
    )
    add_check(
        "row_conservation",
        conserved,
        f"raw={n_raw}(csv={raw_csv_rows}), ready={n_ready}(csv={clean_csv_rows},rq={rq_kept}), exact_dup={n_dup}(rq={rq_dup}), pk_conflict={n_quar}(rq={rq_quar})",
    )

    # 5. 统计量合理性边界
    stat_errors: List[str] = []
    for item in results_doc.get("analyses") or []:
        aid = item.get("id", "?")
        atype = item.get("type")
        if atype == "descriptive":
            for col, blk in (item.get("results") or {}).items():
                ds = blk.get("stats") or {}
                _check_ci(ds.get("mean_ci"), f"{aid}.{col}.mean_ci", stat_errors)
                _check_ci(ds.get("median_ci_bootstrap"), f"{aid}.{col}.median_ci", stat_errors)
                norm = blk.get("normality") or {}
                _check_p(norm.get("p_value"), f"{aid}.{col}.normality.p", stat_errors)
        elif atype == "group_comparison":
            res = item.get("result") or {}
            pt = res.get("primary_test") or {}
            _check_p(pt.get("p_value"), f"{aid}.primary.p", stat_errors)
            _check_ci(pt.get("diff_ci"), f"{aid}.primary.diff_ci", stat_errors)
            for pw in res.get("pairwise_posthoc") or []:
                pr = pw.get("p_raw")
                pa = pw.get("p_adjusted")
                _check_p(pr, f"{aid}.{pw.get('pair')}.p_raw", stat_errors)
                _check_p(pa, f"{aid}.{pw.get('pair')}.p_adj", stat_errors)
                if pr is not None and pa is not None and pa + 1e-12 < pr:
                    stat_errors.append(f"校正后 p 小于原始 p: {aid}.{pw.get('pair')} ({pa} < {pr})")
        elif atype == "correlation":
            pe = item.get("pearson") or {}
            sp = item.get("spearman") or {}
            _check_p(pe.get("p_value"), f"{aid}.pearson.p", stat_errors)
            _check_p(sp.get("p_value"), f"{aid}.spearman.p", stat_errors)
            _check_ci(pe.get("r_ci_fisher_z"), f"{aid}.pearson.ci", stat_errors)
            if pe.get("r") is not None and abs(pe["r"]) > 1.0 + 1e-12:
                stat_errors.append(f"Pearson r 越界: {pe['r']}")
        elif atype == "regression":
            res = item.get("result") or {}
            if res.get("status") == "ok":
                r2 = res.get("r_squared")
                if r2 is None or r2 < -1e-9 or r2 > 1.0 + 1e-9:
                    stat_errors.append(f"OLS R² 越界: {aid} = {r2}")
                _check_p(res.get("f_p_value"), f"{aid}.f_p", stat_errors)
                for c in res.get("coefficients") or []:
                    _check_p(c.get("p_value"), f"{aid}.{c.get('term')}.p", stat_errors)
                    _check_ci([c.get("ci_lower"), c.get("ci_upper")], f"{aid}.{c.get('term')}.ci", stat_errors)
        elif atype == "contingency":
            res = item.get("result") or {}
            _check_p(res.get("p_value"), f"{aid}.chi2.p", stat_errors)
            if res.get("fisher_exact"):
                _check_p(res["fisher_exact"].get("p_value"), f"{aid}.fisher.p", stat_errors)
        elif atype == "paired_comparison":
            _check_p((item.get("primary_test") or {}).get("p_value"), f"{aid}.paired.p", stat_errors)
        elif atype == "one_sample":
            _check_p((item.get("result") or {}).get("p_value"), f"{aid}.one_sample.p", stat_errors)
    add_check(
        "statistical_sanity_bounds",
        len(stat_errors) == 0,
        "所有 p 值、置信区间与 R² 均在合法范围" if not stat_errors else "; ".join(stat_errors),
    )

    # 6. 报告与 JSON 一致性
    report_mismatches: List[str] = []
    for label, expected_str in (
        ("n_raw", f"原始记录数：**{n_raw}**"),
        ("n_exact_dup", f"精确去重移除：**{n_dup}**"),
        ("n_pk_conflict", f"主键冲突整组隔离：**{n_quar}**"),
        ("n_analysis_ready", f"最终进入分析记录数：**{n_ready}**"),
    ):
        if expected_str not in report_text:
            report_mismatches.append(f"报告缺少或篡改 {label}: 期望 `{expected_str}`")
    for item in results_doc.get("analyses") or []:
        aid = item.get("id", "")
        if f"### [{aid}]" not in report_text:
            report_mismatches.append(f"报告缺少分析章节 [{aid}]")
            continue
        if item.get("type") == "group_comparison":
            pt = (item.get("result") or {}).get("primary_test") or {}
            p_str = _fmt_num(pt.get("p_value"))
            if f"p=`{p_str}`" not in report_text:
                report_mismatches.append(f"报告中 [{aid}] 主检验 p 值与 JSON 不一致，期望 p=`{p_str}`")
        elif item.get("type") == "correlation":
            pe = item.get("pearson") or {}
            r_str = _fmt_num(pe.get("r"))
            if f"Pearson r = `{r_str}`" not in report_text:
                report_mismatches.append(f"报告中 [{aid}] Pearson r 与 JSON 不一致，期望 `{r_str}`")
    add_check(
        "report_matches_json_results",
        len(report_mismatches) == 0,
        "报告关键行数与统计数字与 analysis_results.json 一致" if not report_mismatches else "; ".join(report_mismatches),
    )

    # 6b. 图表文件存在性核验
    chart_missing: List[str] = []
    chart_rec_path = out_dir / "chart_recommendations.json"
    if chart_rec_path.exists():
        try:
            crec = json.loads(chart_rec_path.read_text(encoding="utf-8"))
            items = crec.get("charts", []) if isinstance(crec, dict) else (crec if isinstance(crec, list) else [])
            for ch in items:
                files = ch.get("files") or {}
                if files:
                    for _, relp in files.items():
                        if not (out_dir / relp).exists():
                            chart_missing.append(relp)
                elif ch.get("svg_path") and not (out_dir / ch["svg_path"]).exists():
                    chart_missing.append(ch["svg_path"])
        except Exception as exc:
            chart_missing.append(f"parse_error:{exc}")
    add_check(
        "chart_files_exist",
        len(chart_missing) == 0,
        "全部登记图表文件均存在" if not chart_missing else f"缺失图表文件: {chart_missing}",
    )

    # 7. SQLite 查询只读审计
    bad_sql: List[str] = []
    for entry in sql_log:
        sql_txt = str(entry.get("sql", ""))
        if entry.get("mode") != "read_only" or FORBIDDEN_SQL_RE.search(sql_txt):
            bad_sql.append(sql_txt[:120])
    add_check(
        "sql_queries_read_only",
        len(bad_sql) == 0,
        "无写操作 SQL" if not bad_sql else f"检测到非只读或危险 SQL: {bad_sql}",
    )

    # 8. case.json 与 result.json / contract_values.json 契约完整性
    if case_json and result_json:
        if not case_json.exists() or not result_json.exists():
            add_check("output_contract_completeness", False, "case.json 或 result.json 不存在")
        else:
            cdata = json.loads(case_json.read_text(encoding="utf-8-sig"))
            rdata = json.loads(result_json.read_text(encoding="utf-8-sig"))
            exp_cid = cdata.get("case_id") or cdata.get("id")
            contract_errs: List[str] = []
            if exp_cid and rdata.get("case_id") != exp_cid:
                contract_errs.append(f"case_id 不匹配: {rdata.get('case_id')} != {exp_cid}")
            contract = cdata.get("output_contract")
            req_keys: List[str] = []
            if isinstance(contract, dict):
                if isinstance(contract.get("required_fields"), list):
                    req_keys.extend(k for k in contract["required_fields"] if isinstance(k, str))
                if isinstance(contract.get("properties"), dict):
                    req_keys.extend(k for k in contract["properties"].keys() if isinstance(k, str))
                if isinstance(contract.get("fields"), dict):
                    req_keys.extend(k for k in contract["fields"].keys() if isinstance(k, str))
                for k in contract.keys():
                    if k not in ("required_fields", "fields", "properties", "schema", "description", "notes", "format", "type"):
                        req_keys.append(k)
            elif isinstance(contract, list):
                req_keys.extend(k for k in contract if isinstance(k, str))
            missing_keys = [k for k in dict.fromkeys(req_keys) if k not in rdata]
            if missing_keys:
                contract_errs.append(f"result.json 缺失 output_contract 键: {missing_keys}")
            cv_path = out_dir / "contract_values.json"
            if cv_path.exists():
                cv_doc = json.loads(cv_path.read_text(encoding="utf-8"))
                if exp_cid and cv_doc.get("case_id") != exp_cid:
                    contract_errs.append(f"contract_values.json case_id 不匹配: {cv_doc.get('case_id')} != {exp_cid}")
                cv_fields = cv_doc.get("fields") or {}
                cv_miss = [k for k in dict.fromkeys(req_keys) if k not in cv_fields]
                if cv_miss:
                    contract_errs.append(f"contract_values.json 缺失契约键: {cv_miss}")
            add_check(
                "output_contract_completeness",
                len(contract_errs) == 0,
                "case_id 与全部 output_contract 键齐全（含 contract_values.json 溯源）" if not contract_errs else "; ".join(contract_errs),
            )

    overall = all(c["passed"] for c in checks)
    return {"overall_passed": overall, "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser(description="独立核验统计分析输出产物与契约完整性")
    parser.add_argument("--out-dir", required=True, help="分析输出目录")
    parser.add_argument("--case-json", default=None, help="可选：/input/case.json 路径")
    parser.add_argument("--result-json", default=None, help="可选：/app/output/result.json 路径")
    parser.add_argument("--out", default=None, help="可选：核验报告输出 JSON 路径")
    args = parser.parse_args()

    report = verify_directory(
        Path(args.out_dir),
        Path(args.case_json) if args.case_json else None,
        Path(args.result_json) if args.result_json else None,
    )
    txt = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        op = Path(args.out)
        op.parent.mkdir(parents=True, exist_ok=True)
        op.write_text(txt, encoding="utf-8")
    print(txt)
    return 0 if report["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
