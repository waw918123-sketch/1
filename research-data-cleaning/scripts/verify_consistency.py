#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立核验与报告一致性自检脚本（只读，零第三方依赖）。

验证项：
1. 输入文件未被篡改（比对 run_manifest.json 中的 input_sha256 与当前磁盘文件）。
2. 输出文件哈希完整性（核验 run_manifest.json 记录的每个输出文件 SHA256）。
3. 行守恒校验：total_input == kept + quarantined_and_dedup + fully_blank。
4. 质量报告与清洗结果表逐列严格对账：行数、最终空值计数、哨兵残留扫描。
5. 主键唯一性校验（若规则配置了 primary_key 且策略非 flag_only）。
6. result.json（若提供 --result）与原始 /input/case.json 的 case_id 与 output_contract 字段完整性校验。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import unicodedata
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from clean_pipeline import (  # noqa: E402
    DEFAULT_SENTINELS,
    apply_affine,
    build_unit_table,
    lookup_unit_rule,
    make_dedup_key,
    norm_unit_str,
    parse_decimal_strict,
)
from inspect_inputs import extract_contract_keys, sha256_file  # noqa: E402

_NULL_LIKE_TOKENS = frozenset({"", "na", "n/a", "null", "none", "nan", "nd", "n.d."})


def _is_raw_true_zero(raw_val: str, col_cfg: dict[str, Any]) -> bool:
    if raw_val.strip() == "":
        return False
    parsed = parse_decimal_strict(raw_val, col_cfg)
    if parsed["ok"]:
        return parsed["decimal"] == 0
    return parsed.get("status") == "zero_with_unit_preserved"


def _has_contract_key(obj: dict[str, Any], key: str) -> bool:
    if key in obj:
        return True
    if "." not in key:
        return False
    cur: Any = obj
    for part in key.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return False
    return True


def verify_run(
    out_dir: Path,
    case_json: Path | None = None,
    result_json: Path | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add_check(name: str, passed: bool, detail: Any, severity: str = "error") -> None:
        checks.append({"check": name, "severity": severity, "passed": bool(passed), "detail": detail})

    manifest_path = out_dir / "run_manifest.json"
    qr_path = out_dir / "quality_report.json"
    rules_path = out_dir / "rules_applied.json"

    for req in (manifest_path, qr_path, rules_path):
        if not req.exists():
            add_check(f"exists:{req.name}", False, f"缺少必需产物文件: {req}", severity="error")
            return {
                "overall_passed": False,
                "check_count": len(checks),
                "passed_count": 0,
                "error_count": len(checks),
                "warning_count": 0,
                "warnings": [],
                "checks": checks,
            }

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    qr = json.loads(qr_path.read_text(encoding="utf-8"))
    rules = json.loads(rules_path.read_text(encoding="utf-8"))

    # 1. 输入文件未篡改校验（致命 ERROR）
    inp_path = Path(manifest["input_file"])
    if inp_path.exists():
        actual_in_sha = sha256_file(inp_path)
        add_check(
            "input_immutability_sha256",
            actual_in_sha == manifest["input_sha256"],
            {"expected": manifest["input_sha256"], "actual": actual_in_sha},
            severity="error",
        )
    else:
        add_check("input_immutability_sha256", False, f"输入文件不可访问: {inp_path}", severity="error")

    # 2. 输出文件哈希完整性校验（致命 ERROR）
    hash_mismatches = {}
    for fname, meta in manifest.get("output_files", {}).items():
        fp = out_dir / fname
        if not fp.exists():
            hash_mismatches[fname] = "missing"
        else:
            actual = sha256_file(fp)
            if actual != meta["sha256"]:
                hash_mismatches[fname] = {"expected": meta["sha256"], "actual": actual}
    add_check("output_manifest_hashes", not hash_mismatches, hash_mismatches or "all_matched", severity="error")

    # 3. 行守恒校验（致命 ERROR，防静默删行）
    ra = qr.get("row_accounting", {})
    total_in = ra.get("total_input_data_rows", -1)
    kept = ra.get("kept_cleaned_rows", -1)
    quar = ra.get("quarantined_and_dedup_rows", -1)
    blank = ra.get("fully_blank_rows_dropped", -1)
    add_check(
        "row_conservation",
        total_in == kept + quar + blank and total_in >= 0,
        {"total": total_in, "kept": kept, "quarantined_and_dedup": quar, "blank": blank},
        severity="error",
    )

    # 4. 读取实际清洗后 CSV 与隔离 CSV 做严格对账
    out_cfg = rules.get("output", {})
    table_name = out_cfg.get("table_filename", "cleaned_table.csv")
    quar_name = out_cfg.get("quarantine_filename", "quarantine_rows.csv")
    raw_suffix = out_cfg.get("raw_column_suffix", "__raw")
    status_suffix = out_cfg.get("status_column_suffix", "__qc_status")
    cleaned_csv = out_dir / table_name
    quar_csv = out_dir / quar_name

    with cleaned_csv.open("r", encoding="utf-8-sig", newline="") as f:
        cleaned_rows = list(csv.DictReader(f))
    with quar_csv.open("r", encoding="utf-8-sig", newline="") as f:
        quar_rows = list(csv.DictReader(f))

    add_check(
        "report_matches_cleaned_row_count",
        len(cleaned_rows) == kept,
        {"csv_rows": len(cleaned_rows), "report_kept_rows": kept},
        severity="error",
    )
    add_check(
        "report_matches_quarantine_row_count",
        len(quar_rows) == quar,
        {"quarantine_csv_rows": len(quar_rows), "report_quarantined_rows": quar},
        severity="error",
    )

    # 5. 逐列空值数对账（ERROR）、真值 0 保护（ERROR）与哨兵值残留提示（WARNING）
    canonical_cols = list(qr.get("columns", {}).keys())
    reported_nulls = qr.get("final_table_null_counts", {})
    null_mismatches = {}
    sentinel_vocab_src = rules.get("global_cleaning", {}).get("sentinel_values") or DEFAULT_SENTINELS
    sentinel_check_set = set()
    for cat in ("not_detected", "below_detection", "sentinel_numeric", "missing"):
        for item in sentinel_vocab_src.get(cat, []):
            norm_s = unicodedata.normalize("NFKC", str(item)).strip().lower()
            if norm_s != "":
                sentinel_check_set.add(norm_s)

    sentinel_leaks: dict[str, list[str]] = {}
    zero_swallowed: list[dict[str, Any]] = []
    for c in canonical_cols:
        actual_null = sum(1 for r in cleaned_rows if r.get(c, "") == "")
        if reported_nulls.get(c) != actual_null:
            null_mismatches[c] = {"actual": actual_null, "reported": reported_nulls.get(c)}
        ccfg = rules.get("columns", {}).get(c, {})
        ctype = ccfg.get("type", "string")
        if ctype in ("decimal", "float", "integer", "number", "date", "boolean"):
            leaks = []
            for r in cleaned_rows:
                val = r.get(c, "")
                if val != "" and unicodedata.normalize("NFKC", val).strip().lower() in sentinel_check_set:
                    leaks.append(val)
            if leaks:
                sentinel_leaks[c] = leaks[:10]
        if ctype in ("decimal", "float", "integer", "number") and cleaned_rows and f"{c}{raw_suffix}" in cleaned_rows[0]:
            for idx, r in enumerate(cleaned_rows, start=1):
                if r.get(f"{c}{status_suffix}") == "qc_out_of_range_nullified":
                    continue
                raw_v = str(r.get(f"{c}{raw_suffix}", ""))
                cur_v = str(r.get(c, ""))
                if _is_raw_true_zero(raw_v, ccfg) and cur_v.strip().lower() in _NULL_LIKE_TOKENS:
                    zero_swallowed.append({"row": idx, "column": c, "raw": raw_v, "cleaned": cur_v})

    add_check("report_matches_column_null_counts", not null_mismatches, null_mismatches or "all_matched", severity="error")
    add_check("zero_value_preservation", not zero_swallowed, zero_swallowed[:10] or "all_zeros_preserved", severity="error")
    add_check("no_sentinel_leakage_in_typed_cols", not sentinel_leaks, sentinel_leaks or "clean", severity="warning")

    # 6. 主键唯一性提示（WARNING：工单合法保留复测或子集主键时不阻断）
    dedup_cfg = rules.get("deduplication", {})
    pk_cols = dedup_cfg.get("primary_key") or []
    if dedup_cfg.get("enabled", True) and pk_cols and dedup_cfg.get("key_conflict_policy", "quarantine_conflicts") != "flag_only":
        norm_cfg = dedup_cfg.get("key_normalization") or {}
        pk_counter: Counter[tuple[str, ...]] = Counter()
        for r in cleaned_rows:
            k = make_dedup_key(r, pk_cols, norm_cfg)
            if all(p == "" for p in k):
                continue
            pk_counter[k] += 1
        dups = {str(list(k)): v for k, v in pk_counter.items() if v > 1}
        add_check("primary_key_uniqueness", not dups, dups or "all_unique", severity="warning")

    # 7. change_log.jsonl 合法性（ERROR）、计数一致性（WARNING）及单位换算核验（ERROR）
    cl_path = out_dir / "change_log.jsonl"
    if cl_path.exists():
        lines = [ln for ln in cl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        bad_lines = 0
        cl_events: list[dict[str, Any]] = []
        for ln in lines:
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    cl_events.append(obj)
            except json.JSONDecodeError:
                bad_lines += 1
        add_check("change_log_valid_jsonl", bad_lines == 0, {"jsonl_lines": len(lines), "bad_json_lines": bad_lines}, severity="error")
        add_check(
            "change_log_count_matches",
            len(lines) == qr.get("change_log_event_count"),
            {"jsonl_lines": len(lines), "report_event_count": qr.get("change_log_event_count")},
            severity="warning",
        )

        exact_units, lower_units = build_unit_table(rules.get("unit_conversions", {}))
        unit_errors: list[dict[str, Any]] = []
        for ev in cl_events:
            act = str(ev.get("action", ""))
            if act not in ("unit_converted", "unit_converted_zero") and not act.startswith("affine_converted:"):
                continue
            col = str(ev.get("column", ""))
            ccfg = rules.get("columns", {}).get(col, {})
            target_u = ccfg.get("target_unit")
            old_u = ev.get("old_unit")
            new_u = ev.get("new_unit")
            if target_u and new_u and norm_unit_str(str(new_u)) != norm_unit_str(str(target_u)):
                unit_errors.append({"line": ev.get("source_line_1based"), "col": col, "issue": "target_unit_mismatch", "expected": target_u, "actual": new_u})
                continue
            if target_u and old_u is not None:
                rule, _ = lookup_unit_rule(str(old_u), str(target_u), exact_units, lower_units)
                if rule is None:
                    unit_errors.append({"line": ev.get("source_line_1based"), "col": col, "issue": "converted_without_rule", "unit": f"{old_u}->{target_u}"})
                    continue
                if rule.kind == "non_affine_blocked":
                    unit_errors.append({"line": ev.get("source_line_1based"), "col": col, "issue": "converted_non_affine_blocked", "unit": f"{old_u}->{target_u}"})
                    continue
                if act in ("unit_converted", "unit_converted_zero") and ccfg.get("significant_digits") is None and ccfg.get("decimal_places") is None:
                    parsed_old = parse_decimal_strict(str(ev.get("old_value", "")), ccfg, unit_override=str(old_u))
                    parsed_new = parse_decimal_strict(str(ev.get("new_value", "")), ccfg, unit_override=str(new_u or target_u))
                    if parsed_old["ok"] and parsed_new["ok"]:
                        expected_new = apply_affine(parsed_old["decimal"], rule)
                        if abs(parsed_new["decimal"] - expected_new) > Decimal("1e-12"):
                            unit_errors.append({"line": ev.get("source_line_1based"), "col": col, "issue": "affine_value_mismatch", "expected": str(expected_new), "actual": str(parsed_new["decimal"])})
        add_check("unit_conversion_sanity", not unit_errors, unit_errors[:10] or "all_conversions_valid", severity="error")

    # 8. 可选：result.json 与 case.json output_contract 校验（致命 ERROR）
    if result_json is not None:
        if not result_json.exists():
            add_check("result_json_exists", False, f"缺少 {result_json}", severity="error")
        else:
            res_obj = json.loads(result_json.read_text(encoding="utf-8"))
            if case_json is not None and case_json.exists():
                case_obj = json.loads(case_json.read_text(encoding="utf-8"))
                expected_cid = case_obj.get("case_id")
                add_check(
                    "result_case_id_matches",
                    res_obj.get("case_id") == expected_cid,
                    {"expected": expected_cid, "actual": res_obj.get("case_id")},
                    severity="error",
                )
                oc = case_obj.get("output_contract")
                req_keys = extract_contract_keys(oc)
                missing_contract_keys = [k for k in req_keys if not _has_contract_key(res_obj, k)]
                add_check("result_output_contract_keys", not missing_contract_keys, missing_contract_keys or "all_present", severity="error")
            else:
                add_check("result_has_case_id", "case_id" in res_obj, {"case_id": res_obj.get("case_id")}, severity="error")

    errors = [c for c in checks if not c["passed"] and c["severity"] == "error"]
    warnings = [c for c in checks if not c["passed"] and c["severity"] == "warning"]
    overall = not errors
    return {
        "overall_passed": overall,
        "check_count": len(checks),
        "passed_count": sum(1 for c in checks if c["passed"]),
        "error_count": len(errors),
        "warning_count": len(warnings),
        "warnings": [f"{c['check']}: {c['detail']}" for c in warnings],
        "checks": checks,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="独立核验清洗结果与质量报告一致性")
    parser.add_argument("--out-dir", required=True, help="clean_pipeline 输出目录")
    parser.add_argument("--case-json", default=None, help="可选：/input/case.json 路径")
    parser.add_argument("--result-json", default=None, help="可选：/app/output/result.json 路径")
    parser.add_argument("--out", default=None, help="可选：将 verification_report.json 写入指定路径")
    args = parser.parse_args(argv)

    rep = verify_run(
        Path(args.out_dir),
        case_json=Path(args.case_json) if args.case_json else None,
        result_json=Path(args.result_json) if args.result_json else None,
    )
    out_path = Path(args.out) if args.out else Path(args.out_dir) / "verification_report.json"
    out_path.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"[verify] overall_passed={rep['overall_passed']} ({rep['passed_count']}/{rep['check_count']}) "
        f"errors={rep['error_count']} warnings={rep['warning_count']} out={out_path}"
    )
    for c in rep["checks"]:
        if not c["passed"]:
            tag = "WARN" if c["severity"] == "warning" else "FAIL"
            print(f"  {tag}: {c['check']} -> {c['detail']}")
    return 0 if rep["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
