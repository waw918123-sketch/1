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
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from clean_pipeline import DEFAULT_SENTINELS, make_dedup_key  # noqa: E402
from inspect_inputs import extract_case_id, extract_contract_keys, extract_contract_obj, sha256_file  # noqa: E402


def verify_run(
    out_dir: Path,
    case_json: Path | None = None,
    result_json: Path | None = None,
    input_file: Path | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []

    def add_check(name: str, passed: bool, detail: Any) -> None:
        checks.append({"check": name, "passed": bool(passed), "detail": detail})

    manifest_path = out_dir / "run_manifest.json"
    qr_path = out_dir / "quality_report.json"
    rules_path = out_dir / "rules_applied.json"

    for req in (manifest_path, qr_path, rules_path):
        if not req.exists():
            add_check(f"exists:{req.name}", False, f"缺少必需产物文件: {req}")
            return {"overall_passed": False, "checks": checks}

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    qr = json.loads(qr_path.read_text(encoding="utf-8"))
    rules = json.loads(rules_path.read_text(encoding="utf-8"))

    # 1. 输入文件未篡改校验（支持显式 --input-file 或相对路径解析，避免报告写入绝对路径）
    inp_candidates: list[Path] = []
    if input_file is not None:
        inp_candidates.append(input_file)
    mf_in = Path(manifest["input_file"])
    inp_candidates.extend([mf_in, out_dir.parent / mf_in, out_dir / mf_in])
    if case_json is not None:
        inp_candidates.append(case_json.parent / mf_in)
    resolved_inp = next((p for p in inp_candidates if p.exists() and p.is_file()), None)
    if resolved_inp is not None:
        actual_in_sha = sha256_file(resolved_inp)
        add_check(
            "input_immutability_sha256",
            actual_in_sha == manifest["input_sha256"],
            {"expected": manifest["input_sha256"], "actual": actual_in_sha},
        )
    else:
        add_check("input_immutability_sha256", False, f"输入文件不可访问: {manifest['input_file']}")

    # 1b. 零本机绝对路径泄漏检查
    import re as _re
    abs_path_re = _re.compile(r"(?:[A-Za-z]:\\|/Users/|/home/|/tmp/|/var/folders/)")
    leaked_paths: list[str] = []
    for fname in ("run_manifest.json", "quality_report.json", "quality_report.md", "result.json"):
        fp = out_dir / fname
        if fp.exists():
            txt = fp.read_text(encoding="utf-8")
            if abs_path_re.search(txt):
                leaked_paths.append(fname)
    add_check("no_local_absolute_paths_in_reports", not leaked_paths, leaked_paths or "clean")

    # 2. 输出文件哈希完整性校验
    hash_mismatches = {}
    for fname, meta in manifest.get("output_files", {}).items():
        fp = out_dir / fname
        if not fp.exists():
            hash_mismatches[fname] = "missing"
        else:
            actual = sha256_file(fp)
            if actual != meta["sha256"]:
                hash_mismatches[fname] = {"expected": meta["sha256"], "actual": actual}
    add_check("output_manifest_hashes", not hash_mismatches, hash_mismatches or "all_matched")

    # 3. 行守恒校验
    ra = qr.get("row_accounting", {})
    total_in = ra.get("total_input_data_rows", -1)
    kept = ra.get("kept_cleaned_rows", -1)
    quar = ra.get("quarantined_and_dedup_rows", -1)
    blank = ra.get("fully_blank_rows_dropped", -1)
    add_check(
        "row_conservation",
        total_in == kept + quar + blank and total_in >= 0,
        {"total": total_in, "kept": kept, "quarantined_and_dedup": quar, "blank": blank},
    )

    # 4. 读取实际清洗后 CSV 与隔离 CSV 做严格对账
    table_name = rules.get("output", {}).get("table_filename", "cleaned_table.csv")
    quar_name = rules.get("output", {}).get("quarantine_filename", "quarantine_rows.csv")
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
    )
    add_check(
        "report_matches_quarantine_row_count",
        len(quar_rows) == quar,
        {"quarantine_csv_rows": len(quar_rows), "report_quarantined_rows": quar},
    )

    # 5. 逐列空值数对账 & 哨兵值残留扫描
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
    for c in canonical_cols:
        actual_null = sum(1 for r in cleaned_rows if r.get(c, "") == "")
        if reported_nulls.get(c) != actual_null:
            null_mismatches[c] = {"actual": actual_null, "reported": reported_nulls.get(c)}
        # 仅对数值/日期/显式声明类型扫描哨兵词残留，避免误伤自由文本
        ctype = rules.get("columns", {}).get(c, {}).get("type", "string")
        if ctype in ("decimal", "float", "integer", "number", "date", "boolean"):
            leaks = []
            for r in cleaned_rows:
                val = r.get(c, "")
                if val != "" and unicodedata.normalize("NFKC", val).strip().lower() in sentinel_check_set:
                    leaks.append(val)
            if leaks:
                sentinel_leaks[c] = leaks[:10]

    add_check("report_matches_column_null_counts", not null_mismatches, null_mismatches or "all_matched")
    add_check("no_sentinel_leakage_in_typed_cols", not sentinel_leaks, sentinel_leaks or "clean")

    # 6. 主键唯一性校验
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
        add_check("primary_key_uniqueness", not dups, dups or "all_unique")

    # 7. change_log.jsonl 合法性校验
    cl_path = out_dir / "change_log.jsonl"
    if cl_path.exists():
        lines = [ln for ln in cl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        bad_lines = 0
        for ln in lines:
            try:
                json.loads(ln)
            except json.JSONDecodeError:
                bad_lines += 1
        add_check(
            "change_log_valid_and_count_matches",
            bad_lines == 0 and len(lines) == qr.get("change_log_event_count"),
            {"jsonl_lines": len(lines), "bad_json_lines": bad_lines, "report_event_count": qr.get("change_log_event_count")},
        )

    # 8. 可选：result.json 与 case.json output_contract 校验
    if result_json is not None:
        if not result_json.exists():
            add_check("result_json_exists", False, f"缺少 {result_json}")
        else:
            res_obj = json.loads(result_json.read_text(encoding="utf-8"))
            if case_json is not None and case_json.exists():
                case_obj = json.loads(case_json.read_text(encoding="utf-8"))
                expected_cid = extract_case_id(case_obj)
                add_check(
                    "result_case_id_matches",
                    res_obj.get("case_id") == expected_cid,
                    {"expected": expected_cid, "actual": res_obj.get("case_id")},
                )
                oc = extract_contract_obj(case_obj)
                req_keys = extract_contract_keys(oc)
                missing_contract_keys = [k for k in req_keys if k not in res_obj]
                add_check("result_output_contract_keys", not missing_contract_keys, missing_contract_keys or "all_present")
                cov = res_obj.get("contract_coverage")
                if not isinstance(cov, dict) and req_keys:
                    cov = {k: ("present" if res_obj.get(k) not in (None, "") else "unresolved") for k in req_keys}
                if isinstance(cov, dict):
                    add_check("contract_coverage_reported", True, cov)
            else:
                add_check("result_has_case_id", "case_id" in res_obj, {"case_id": res_obj.get("case_id")})

    overall = all(c["passed"] for c in checks)
    return {"overall_passed": overall, "check_count": len(checks), "passed_count": sum(1 for c in checks if c["passed"]), "checks": checks}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="独立核验清洗结果与质量报告一致性")
    parser.add_argument("--out-dir", required=True, help="clean_pipeline 输出目录")
    parser.add_argument("--case-json", default=None, help="可选：/input/case.json 路径")
    parser.add_argument("--result-json", default=None, help="可选：/app/output/result.json 路径")
    parser.add_argument("--input-file", default=None, help="可选：原始输入文件路径（用于无绝对路径清单的 SHA256 校验）")
    parser.add_argument("--out", default=None, help="可选：将 verification_report.json 写入指定路径")
    args = parser.parse_args(argv)

    rep = verify_run(
        Path(args.out_dir),
        case_json=Path(args.case_json) if args.case_json else None,
        result_json=Path(args.result_json) if args.result_json else None,
        input_file=Path(args.input_file) if args.input_file else None,
    )
    out_path = Path(args.out) if args.out else Path(args.out_dir) / "verification_report.json"
    out_path.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"[verify] overall_passed={rep['overall_passed']} ({rep['passed_count']}/{rep['check_count']}) out={out_path}")
    for c in rep["checks"]:
        if not c["passed"]:
            print(f"  FAIL: {c['check']} -> {c['detail']}")
    return 0 if rep["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
