#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""科研数据清洗 Skill 离线自测脚本（仅使用临时合成示例数据，非正式测试案例）。

覆盖场景：
1. 复杂脏科学汇总表（GBK 编码、表前说明行、空白行、列数错位行、真值 0 与 ND/<LOD/-999 严格分离、
   Unicode 负号/全角字符/不换行空格、千分位与欧式小数逗号、Unicode 科学计数法、内嵌单位与单位换算、
   未知单位隔离、删失不等式 <0.5、± 不确定度、歧义日期拒绝猜测、精确重复、主键近似重复、主键冲突隔离、
   物理范围越界标记）。
2. Decimal 精确运算（杜绝 0.1 * 1000 或 12.3 * 0.001 浮点误差）。
3. 独立核验脚本通过 + 人为篡改质量报告数字后 verify_consistency 精准捕获失败。
4. 边界输入：空表、全空列、UTF-8-SIG BOM。
5. 幂等复跑：连续运行两次，cleaned_table.csv 字节完全一致。
"""

from __future__ import annotations

import csv
import json
import sys
import tempfile
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from clean_pipeline import run_cleaning  # noqa: E402
from inspect_inputs import inspect_directory, sha256_file  # noqa: E402
from verify_consistency import verify_run  # noqa: E402


def test_dirty_scientific_table(root: Path) -> None:
    inp_dir = root / "case_dirty"
    out_dir = root / "out_dirty"
    out_dir_2 = root / "out_dirty_rerun"
    inp_dir.mkdir(parents=True, exist_ok=True)

    # 模拟真实发布汇总表转录时的存储/编码故障（GBK 编码 + 表前说明行）
    raw_lines = [
        "Note: Published aggregate table transcription (synthetic self-test),,,,",
        "sample_id,sample_date,conc,unit,ph,note",
        " S-001 ,2024/05/01, 12.3 ,μg/mL,7.2,normal",
        "s-001,2024-05-01,12.3,mg/L,7.2,normal",          # 主键近似重复（单位换算后完全一致）
        "S-002,2024-05-02,0,mg/L,6.8,true_zero",            # 真值 0（绝不可误判为缺失）
        "S-003,2024-05-03,ND,mg/L,7.0,not_detected",        # 未检出（不可填 0）
        "S-004,2024-05-04,<LOD,mg/L,7.1,below_lod",         # 低于检出限
        "S-005,2024-05-05,-999,mg/L,7.0,sentinel",          # 哨兵缺失码
        "S-006,2024-05-06,\u22121.5,mg/L,15.2,neg_and_ph",  # Unicode 负号 + pH 超物理上限
        "S-007,2024-05-07,1.5×10^-2,g/L,7.3,sci_unicode",   # Unicode 科学计数法 + g/L->mg/L = 15
        "S-008,2024-05-08,\"1,234.5 ug/L\",,7.0,thousands", # 千分位 + 内嵌单位 = 1.2345 mg/L
        "S-009,2024-05-09,\"12,5\",mg/L,7.4,euro_dec",      # 欧式小数逗号 = 12.5
        "S-010,2024-05-10,<0.5,mg/L,7.0,censored",          # 删失值，保留不等号
        "S-011,2024-05-11,10.2 ± 0.4,mg/L,7.1,unc",         # ± 不确定度
        "S-012,03/04/2024,5.0,mg/L,7.0,ambig_date",         # 歧义日期，拒绝猜测
        "S-013,2024-05-13,8.0,ppm,7.0,unknown_unit",        # 未知单位，严格模式下隔离
        "S-014,2024-05-14,3.0,mg/L,7.0,conflict_a",         # 主键冲突 A
        "S-014,2024-05-14,4.5,mg/L,7.0,conflict_b",         # 主键冲突 B
        "S-014,2024-05-14,4.5,mg/L,7.0,conflict_b",         # 与冲突 B 完全相同的精确重复
        "",                                                  # 全空行
        "S-015,2024-05-15,9.0",                              # 列数错位行
    ]
    raw_csv = inp_dir / "dirty_table.csv"
    raw_csv.write_bytes("\r\n".join(raw_lines).encode("gb18030"))
    before_sha = sha256_file(raw_csv)

    case_json = inp_dir / "case.json"
    case_json.write_text(
        json.dumps(
            {
                "case_id": "self_test_dirty_001",
                "output_contract": {
                    "required_fields": ["case_id", "status", "cleaned_table_path", "quality_report_path", "uncertainty"]
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 1. 前置探查
    ins = inspect_directory(inp_dir)
    assert ins["file_count"] == 2
    t_ins = next(f["inspection"] for f in ins["files"] if f["relative_path"] == "dirty_table.csv")
    assert t_ins["preamble_row_count"] == 1, f"expected 1 preamble row, got {t_ins['preamble_row_count']}"
    assert t_ins["ragged_row_count"] == 1
    assert len(t_ins["fully_blank_row_lines"]) == 1

    # 2. 配置驱动清洗
    rules = {
        "schema_version": "research-data-cleaning/rules/v1",
        "case_id": "self_test_dirty_001",
        "seed": 0,
        "input": {
            "path": str(raw_csv),
            "encoding": "auto",
            "delimiter": "auto",
            "header_row_1based": "auto",
            "drop_preamble_rows": True,
            "drop_fully_blank_rows": True,
            "expected_sha256": before_sha,
            "ragged_row_policy": "quarantine",
        },
        "output": {
            "dir": str(out_dir),
            "table_filename": "cleaned_table.csv",
            "quarantine_filename": "quarantine_rows.csv",
            "preserve_raw_columns": True,
        },
        "global_cleaning": {
            "strip_whitespace": True,
            "strip_invisible_chars": True,
            "never_impute_missing": True,
        },
        "columns": {
            "sample_id": {"type": "string", "normalize_case": "upper", "collapse_internal_whitespace": True},
            "sample_date": {"type": "date", "ambiguous_slash_order": "error", "output_format": "%Y-%m-%d"},
            "conc": {
                "type": "decimal",
                "decimal_format": "auto",
                "unit_column": "unit",
                "target_unit": "mg/L",
                "unit_conversion_strict": True,
                "allow_embedded_unit": True,
                "physical_min": 0,
                "outlier_action": "flag",
                "outlier_rationale": "负浓度违反物理下限，标记保留原值待核查",
            },
            "ph": {
                "type": "decimal",
                "physical_min": 0,
                "physical_max": 14,
                "outlier_action": "flag",
                "outlier_rationale": "pH 通常位于 [0,14]，越界标记保留待复核",
            },
        },
        "unit_conversions": {
            "g/L->mg/L": "1000",
            "mg/L->mg/L": "1",
            "ug/L->mg/L": "0.001",
            "μg/mL->mg/L": "1",
        },
        "deduplication": {
            "enabled": True,
            "primary_key": ["sample_id", "sample_date"],
            "exact_row_policy": "keep_first",
            "key_conflict_policy": "quarantine_conflicts",
        },
    }
    rules_path = root / "rules.json"
    rules_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")

    res = run_cleaning(rules_path, out_dir_override=out_dir)
    ra = res["quality_report"]["row_accounting"]
    assert ra["row_conservation_ok"] is True

    # 读取输出表做逐项硬断言
    with (out_dir / "cleaned_table.csv").open("r", encoding="utf-8", newline="") as f:
        rows = {r["sample_id"]: r for r in csv.DictReader(f)}

    assert "S-001" in rows and rows["S-001"]["conc"] == "12.3"
    assert rows["S-002"]["conc"] == "0" and "zero" in rows["S-002"]["conc__qc_status"]
    assert rows["S-003"]["conc"] == "" and rows["S-003"]["conc__qc_status"].startswith("not_detected")
    assert rows["S-004"]["conc"] == "" and rows["S-004"]["conc__qc_status"].startswith("below_detection")
    assert rows["S-005"]["conc"] == "" and rows["S-005"]["conc__qc_status"].startswith("sentinel_numeric")
    assert rows["S-006"]["conc"] == "-1.5" and rows["S-006"]["conc__qc_status"] == "qc_out_of_range"
    assert rows["S-006"]["ph"] == "15.2" and rows["S-006"]["ph__qc_status"] == "qc_out_of_range"
    assert rows["S-007"]["conc"] == "15"
    assert rows["S-008"]["conc"] == "1.2345"
    assert rows["S-009"]["conc"] == "12.5"
    assert rows["S-010"]["conc"] == "<0.5" and rows["S-010"]["conc__qc_status"].startswith("censored_bound")
    assert rows["S-011"]["conc"] == "10.2 ± 0.4" and rows["S-011"]["conc__qc_status"] == "uncertainty_expression"
    assert rows["S-012"]["sample_date"] == "03/04/2024" and rows["S-012"]["sample_date__qc_status"] == "date_ambiguous"
    assert "S-013" not in rows  # 未知单位已隔离
    assert "S-014" not in rows  # 主键冲突整组已隔离
    assert "S-015" not in rows  # 列数错位行已隔离

    # 3. 构造 result.json 并运行独立核验
    result_path = out_dir / "result.json"
    result_path.write_text(
        json.dumps(
            {
                "case_id": "self_test_dirty_001",
                "status": "completed_with_quarantines",
                "cleaned_table_path": "cleaned_table.csv",
                "quality_report_path": "quality_report.json",
                "uncertainty": ["S-012 日期存在 DD/MM vs MM/DD 歧义", "S-013 单位 ppm 无明确换算规则", "S-014 存在主键数值冲突"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ver = verify_run(out_dir, case_json=case_json, result_json=result_path)
    assert ver["overall_passed"] is True, f"verification failed: {ver}"

    # 4. 负向测试：人为篡改报告空值数后 verify_consistency 必须检出不一致
    qr_path = out_dir / "quality_report.json"
    qr_orig = qr_path.read_text(encoding="utf-8")
    qr_bad = json.loads(qr_orig)
    qr_bad["final_table_null_counts"]["conc"] = 999
    qr_path.write_text(json.dumps(qr_bad, ensure_ascii=False), encoding="utf-8")
    ver_bad = verify_run(out_dir, case_json=case_json, result_json=result_path)
    failed_names = {c["check"] for c in ver_bad["checks"] if not c["passed"]}
    assert "report_matches_column_null_counts" in failed_names
    assert "output_manifest_hashes" in failed_names
    qr_path.write_text(qr_orig, encoding="utf-8")

    # 5. 幂等复跑校验
    run_cleaning(rules_path, out_dir_override=out_dir_2)
    assert (out_dir / "cleaned_table.csv").read_bytes() == (out_dir_2 / "cleaned_table.csv").read_bytes()
    assert sha256_file(raw_csv) == before_sha


def test_edge_empty_and_bom_all_null(root: Path) -> None:
    empty_csv = root / "empty.csv"
    empty_csv.write_bytes(b"")
    rules_empty = root / "rules_empty.json"
    rules_empty.write_text(json.dumps({"case_id": "edge_empty", "input": {"path": str(empty_csv)}}), encoding="utf-8")
    res_e = run_cleaning(rules_empty, out_dir_override=root / "out_empty")
    assert res_e["quality_report"]["row_accounting"]["kept_cleaned_rows"] == 0
    assert res_e["quality_report"]["row_accounting"]["row_conservation_ok"] is True
    assert verify_run(root / "out_empty")["overall_passed"] is True

    bom_csv = root / "bom_all_null.csv"
    bom_csv.write_bytes("\ufeffid,empty_col\nA,NA\nB,ND\n".encode("utf-8"))
    rules_bom = root / "rules_bom.json"
    rules_bom.write_text(
        json.dumps(
            {
                "case_id": "edge_bom",
                "input": {"path": str(bom_csv)},
                "columns": {"empty_col": {"type": "decimal"}},
            }
        ),
        encoding="utf-8",
    )
    res_b = run_cleaning(rules_bom, out_dir_override=root / "out_bom")
    assert res_b["quality_report"]["final_table_null_counts"]["empty_col"] == 2
    assert res_b["quality_report"]["columns"]["empty_col"]["not_detected"] == 1
    assert res_b["quality_report"]["columns"]["empty_col"]["missing_token"] == 1
    assert verify_run(root / "out_bom")["overall_passed"] is True


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="rdc_selftest_") as td:
        root = Path(td)
        test_dirty_scientific_table(root)
        test_edge_empty_and_bom_all_null(root)
    print("[self_test] ALL TESTS PASSED (dirty GBK table, Decimal precision, dedup/conflict, negative audit, idempotency, empty/BOM/all-null)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
