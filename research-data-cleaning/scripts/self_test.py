#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""科研数据清洗 Skill v2 离线回归自测（仅使用临时合成示例数据，非正式测试案例）。

覆盖场景：
1. 复杂脏科学汇总表（GBK 编码、表前说明行、空白行、列数错位、真值 0 与 ND/<LOD/-999 分离、
   Unicode 负号/全角/NBSP/控制字符、千分位与欧式小数逗号、Unicode 科学计数法、内嵌单位、
   未知单位隔离、删失不等式 <0.5、歧义日期拒绝猜测、精确与近似重复、主键冲突逐列差异隔离、物理越界标记）。
2. UTF-16LE / UTF-16BE（含 BOM 与无 BOM）解码与解码后审计。
3. 零值带单位护栏（0 mg/L、0.0 µg/mL、0%）与带单位哨兵（-999 mg/L）。
4. 汇总表达式（±、[lo, hi]、lo-hi、mean (SD)）Decimal 仿射安全换算、负比例反转端点、非线性阻断与非法区间拦截。
5. 顺序无关去重：多次随机打乱输入行序，清洗结果与冲突组 group_id / column_diffs 完全一致。
6. 负向审计：人为篡改质量报告数字后 verify_consistency 精准捕获失败。
7. --auto 一键清洗模式端到端闭环（自动读 case.json + dictionary + 表格，保留全部 output_contract 键并通过核验）。
8. 边界输入（空表、UTF-8-SIG BOM 全空列）与幂等复跑。
"""

from __future__ import annotations

import csv
import json
import random
import sys
import tempfile
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from clean_pipeline import run_auto_pipeline, run_cleaning  # noqa: E402
from inspect_inputs import decode_bytes_with_report, extract_contract_keys, inspect_directory, sha256_file  # noqa: E402
from verify_consistency import main as verify_main, verify_run  # noqa: E402


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def test_dirty_scientific_table(root: Path) -> None:
    inp_dir = root / "case_dirty"
    out_dir = root / "out_dirty"
    out_dir_2 = root / "out_dirty_rerun"
    inp_dir.mkdir(parents=True, exist_ok=True)

    raw_lines = [
        "Note: Published aggregate table transcription (synthetic self-test),,,,,",
        "sample_id,sample_date,conc,unit,ph,note",
        " S-001 ,2024/05/01, 12.3 ,μg/mL,7.2,normal",
        "s-001,2024-05-01,12.3,mg/L,7.2,normal",
        "S-002,2024-05-02,0,mg/L,6.8,true_zero",
        "S-003,2024-05-03,ND,mg/L,7.0,not_detected",
        "S-004,2024-05-04,<LOD,mg/L,7.1,below_lod",
        "S-005,2024-05-05,-999,mg/L,7.0,sentinel",
        "S-006,2024-05-06,\u22121.5,mg/L,15.2,neg_and_ph",
        "S-007,2024-05-07,1.5×10^-2,g/L,7.3,sci_unicode",
        'S-008,2024-05-08,"1,234.5 ug/L",,7.0,thousands',
        'S-009,2024-05-09,"12,5",mg/L,7.4,euro_dec',
        "S-010,2024-05-10,<0.5,mg/L,7.0,censored",
        "S-011,2024-05-11,10.2 ± 0.4,mg/L,7.1,unc",
        "S-012,03/04/2024,5.0,mg/L,7.0,ambig_date",
        "S-013,2024-05-13,8.0,ppm,7.0,unknown_unit",
        "S-014,2024-05-14,3.0,mg/L,7.0,conflict_a",
        "S-014,2024-05-14,4.5,mg/L,7.0,conflict_b",
        "S-014,2024-05-14,4.5,mg/L,7.0,conflict_b",
        "",
        "S-015,2024-05-15,9.0",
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

    ins = inspect_directory(inp_dir)
    t_ins = next(f["inspection"] for f in ins["files"] if f["relative_path"] == "dirty_table.csv")
    assert t_ins["preamble_row_count"] == 1
    assert t_ins["ragged_row_count"] == 1
    assert len(t_ins["fully_blank_row_lines"]) == 1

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
        "output": {"dir": str(out_dir), "table_filename": "cleaned_table.csv", "quarantine_filename": "quarantine_rows.csv", "preserve_raw_columns": True},
        "global_cleaning": {"strip_whitespace": True, "strip_invisible_chars": True, "never_impute_missing": True},
        "columns": {
            "sample_id": {"type": "string", "normalize_case": "upper", "collapse_internal_whitespace": True},
            "sample_date": {"type": "date", "ambiguous_slash_order": "error", "output_format": "%Y-%m-%d"},
            "conc": {"type": "decimal", "decimal_format": "auto", "unit_column": "unit", "target_unit": "mg/L", "unit_conversion_strict": True, "allow_embedded_unit": True, "physical_min": 0, "outlier_action": "flag"},
            "ph": {"type": "decimal", "physical_min": 0, "physical_max": 14, "outlier_action": "flag"},
        },
        "unit_conversions": {"g/L->mg/L": "1000", "mg/L->mg/L": "1", "ug/L->mg/L": "0.001", "μg/mL->mg/L": "1"},
        "deduplication": {"enabled": True, "primary_key": ["sample_id", "sample_date"], "order_invariant": True, "exact_row_policy": "keep_first", "key_conflict_policy": "quarantine_conflicts"},
    }
    rules_path = root / "rules.json"
    rules_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")

    res = run_cleaning(rules_path, out_dir_override=out_dir)
    assert res["quality_report"]["row_accounting"]["row_conservation_ok"] is True

    rows = {r["sample_id"]: r for r in _read_csv(out_dir / "cleaned_table.csv")}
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
    assert rows["S-011"]["conc"] == "10.2 ± 0.4" and rows["S-011"]["conc__qc_status"] == "affine_converted:plus_minus"
    assert rows["S-012"]["sample_date"] == "03/04/2024" and rows["S-012"]["sample_date__qc_status"] == "date_ambiguous"
    assert "S-013" not in rows and "S-014" not in rows and "S-015" not in rows

    result_path = out_dir / "result.json"
    result_path.write_text(
        json.dumps(
            {
                "case_id": "self_test_dirty_001",
                "status": "completed_with_quarantines",
                "cleaned_table_path": "cleaned_table.csv",
                "quality_report_path": "quality_report.json",
                "uncertainty": ["S-012 date ambiguous", "S-013 ppm unknown", "S-014 pk conflict"],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    ver = verify_run(out_dir, case_json=case_json, result_json=result_path)
    assert ver["overall_passed"] is True, f"verification failed: {ver}"

    # 负向测试：人为篡改质量报告空值计数必须被拦截
    qr_path = out_dir / "quality_report.json"
    qr_orig = qr_path.read_text(encoding="utf-8")
    qr_bad = json.loads(qr_orig)
    qr_bad["final_table_null_counts"]["conc"] = 999
    qr_path.write_text(json.dumps(qr_bad, ensure_ascii=False), encoding="utf-8")
    ver_bad = verify_run(out_dir, case_json=case_json, result_json=result_path)
    failed_names = {c["check"] for c in ver_bad["checks"] if not c["passed"]}
    assert "report_matches_column_null_counts" in failed_names and "output_manifest_hashes" in failed_names
    qr_path.write_text(qr_orig, encoding="utf-8")

    # 幂等复跑
    run_cleaning(rules_path, out_dir_override=out_dir_2)
    assert (out_dir / "cleaned_table.csv").read_bytes() == (out_dir_2 / "cleaned_table.csv").read_bytes()
    assert sha256_file(raw_csv) == before_sha


def test_utf16_and_post_decode_audit(root: Path) -> None:
    content = "id,val,unit\nS1,\x07\u200b\u00a0１２．５,mg/L\nS2,0\u00a0mg/L,\nS3,-999 mg/L,\n"
    for name, raw_bytes, expect_sub in [
        ("u16le_bom.csv", content.encode("utf-16"), "utf-16-le-bom"),
        ("u16be_bom.csv", b"\xfe\xff" + content.encode("utf-16-be"), "utf-16-be-bom"),
        ("u16le_nobom.csv", content.encode("utf-16-le"), "utf-16-le"),
        ("u16be_nobom.csv", content.encode("utf-16-be"), "utf-16-be"),
    ]:
        p = root / name
        p.write_bytes(raw_bytes)
        dec = decode_bytes_with_report(raw_bytes)
        assert dec["encoding"] == expect_sub, f"{name}: expected {expect_sub}, got {dec['encoding']}"
        assert dec["post_decode_audit"]["control_chars"] >= 1
        assert dec["post_decode_audit"]["invisible_or_nbsp_chars"] >= 2
        assert dec["post_decode_audit"]["fullwidth_chars"] >= 4

        rules = {
            "case_id": f"t_{name}",
            "input": {"path": str(p), "encoding": "auto"},
            "columns": {
                "val": {"type": "decimal", "unit_column": "unit", "target_unit": "mg/L", "allow_embedded_unit": True, "unit_conversion_strict": True}
            },
            "unit_conversions": {"mg/L->mg/L": "1"},
        }
        rp = root / f"r_{name}.json"
        rp.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        out_d = root / f"o_{name}"
        res = run_cleaning(rp, out_dir_override=out_d)
        rep = res["quality_report"]
        assert rep["post_decode_cell_repairs"]["control_chars_cells"] >= 1
        assert rep["post_decode_cell_repairs"]["invisible_or_nbsp_cells"] >= 2
        assert rep["post_decode_cell_repairs"]["fullwidth_cells"] >= 1
        rows = {r["id"]: r for r in _read_csv(out_d / "cleaned_table.csv")}
        assert rows["S1"]["val"] == "12.5"
        assert rows["S2"]["val"] == "0" and rows["S2"]["unit"] == "mg/L" and "zero" in rows["S2"]["val__qc_status"]
        assert rows["S3"]["val"] == "" and rows["S3"]["val__qc_status"].startswith("sentinel_numeric")
        assert verify_run(out_d)["overall_passed"] is True


def test_zero_with_unit_and_affine_expressions(root: Path) -> None:
    lines = [
        "id,temp,unit,conc,c_unit,ph",
        "T1,25 ± 1,C,0,ug/mL,7.0",             # 仿射: 298.15 ± 1 K; 0 ug/mL -> 0 mg/L 保留
        'T2,"[0, 10]",C,1.5-3.0,g/L,6.5',       # 仿射区间: [273.15, 283.15]; 1500-3000 mg/L
        "T3,20.0 (2.5),C,0%,%,7.1",           # mean(SD) 仿射: 293.15 (2.5); 0% 零值带单位不丢失
        'T4,"[5, 2]",C,1.0,mg/L,7.0',           # 非法区间 lo > hi 拒绝交换
        "T5,10,C,2.0,mg/L,7.0",               # 正常行
        'T6,"[2, 5]",NEG,1.0,mg/L,7.0',         # 负比例缩放 -> 端点反转 [-5, -2]
        "T7,3.0,pH,1.0,mg/L,7.0",             # 非线性 pH->H+ 阻断并隔离
    ]
    csv_p = root / "affine.csv"
    csv_p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    rules = {
        "case_id": "affine_001",
        "input": {"path": str(csv_p)},
        "columns": {
            "temp": {"type": "decimal", "unit_column": "unit", "target_unit": "K", "unit_conversion_strict": True},
            "conc": {"type": "decimal", "unit_column": "c_unit", "target_unit": "mg/L", "unit_conversion_strict": False, "parse_percent_as": "preserve"},
        },
        "unit_conversions": {
            "C->K": {"scale": "1", "offset": "273.15"},
            "K->K": "1",
            "NEG->K": {"scale": "-1", "offset": "0"},
            "pH->K": {"nonlinear": True, "note": "对数尺度禁止仿射转换"},
            "g/L->mg/L": "1000",
            "ug/mL->mg/L": "1",
            "mg/L->mg/L": "1",
            "%->mg/L": {"nonlinear": True, "note": "百分比与浓度量纲不同"},
        },
        "deduplication": {"enabled": False},
    }
    rp = root / "rules_affine.json"
    rp.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    out_d = root / "out_affine"
    run_cleaning(rp, out_dir_override=out_d)
    rows = {r["id"]: r for r in _read_csv(out_d / "cleaned_table.csv")}
    assert rows["T1"]["temp"] == "298.15 ± 1" and rows["T1"]["unit"] == "K"
    assert rows["T1"]["conc"] == "0" and rows["T1"]["c_unit"] == "mg/L" and "zero" in rows["T1"]["conc__qc_status"]
    assert rows["T2"]["temp"] == "[273.15, 283.15]" and rows["T2"]["conc"] == "1500-3000"
    assert rows["T3"]["temp"] == "293.15 (2.5)" and rows["T3"]["conc"] == "0%" and rows["T3"]["conc__qc_status"] == "zero_with_unit_preserved"
    assert rows["T4"]["temp"] == "[5, 2]" and rows["T4"]["temp__qc_status"] == "invalid_interval_bounds"
    assert rows["T6"]["temp"] == "[-5, -2]"
    assert "T7" not in rows  # 非线性转换已隔离
    assert verify_run(out_d)["overall_passed"] is True


def test_order_invariant_dedup_and_conflicts(root: Path) -> None:
    header = "sample_id,batch,val,unit"
    body = [
        " A-1 ,B1,10,mg/L",
        "a-1,b1,10000,ug/L",
        "A-2,B1,5,mg/L",
        "a-2,B1,6.5,mg/L",
        "A-3,B2,0,mg/L",
        "A-3,B2,0,mg/L",
    ]
    baseline_cleaned = None
    baseline_groups = None
    rng = random.Random(42)
    for trial in range(4):
        shuffled = body[:]
        if trial > 0:
            rng.shuffle(shuffled)
        p = root / f"shuf_{trial}.csv"
        p.write_text("\n".join([header] + shuffled) + "\n", encoding="utf-8")
        rules = {
            "case_id": "order_inv",
            "input": {"path": str(p)},
            "columns": {
                "sample_id": {"type": "string", "normalize_case": "upper"},
                "batch": {"type": "string", "normalize_case": "upper"},
                "val": {"type": "decimal", "unit_column": "unit", "target_unit": "mg/L"},
            },
            "unit_conversions": {"mg/L->mg/L": "1", "ug/L->mg/L": "0.001"},
            "deduplication": {"enabled": True, "primary_key": ["sample_id", "batch"], "order_invariant": True, "key_conflict_policy": "quarantine_conflicts"},
        }
        rp = root / f"r_shuf_{trial}.json"
        rp.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
        out_d = root / f"o_shuf_{trial}"
        res = run_cleaning(rp, out_dir_override=out_d)
        cleaned_sig = [(r["sample_id"], r["batch"], r["val"], r["unit"]) for r in _read_csv(out_d / "cleaned_table.csv")]
        conflicts = [g for g in res["quality_report"]["duplicate_groups"] if g["conflict"]]
        assert len(conflicts) == 1 and "val" in conflicts[0]["column_diffs"]
        group_sig = (conflicts[0]["group_id"], conflicts[0]["primary_key"], sorted(d["value"] for d in conflicts[0]["column_diffs"]["val"]))
        if baseline_cleaned is None:
            baseline_cleaned = cleaned_sig
            baseline_groups = group_sig
        else:
            assert cleaned_sig == baseline_cleaned, f"trial {trial}: order-dependent output!"
            assert group_sig == baseline_groups, f"trial {trial}: order-dependent conflict group!"


def test_auto_mode_end_to_end(root: Path) -> None:
    inp = root / "auto_in"
    work = root / "auto_work"
    out = root / "auto_out"
    inp.mkdir(parents=True, exist_ok=True)
    (inp / "table.csv").write_bytes("sid,conc,unit\nX1,1000,ug/L\nx1,1,mg/L\nX2,0 mg/L,\nX3,ND,mg/L\n".encode("utf-16-le"))
    (inp / "case.json").write_text(
        json.dumps(
            {
                "case_id": "auto_demo_001",
                "output_contract": {"required": ["case_id", "status", "cleaned_table_path", "quality_report_path", "uncertainty"]},
                "dictionary": {
                    "primary_key_columns": ["sid"],
                    "fields": [
                        {"name": "sid", "data_type": "string", "semantic_role": "primary_key"},
                        {"name": "conc", "data_type": "decimal", "unit_column": "unit", "target_unit": "mg/L", "physical_min": 0},
                    ],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    rc = run_auto_pipeline(inp, work, out)
    assert rc == 0
    res_obj = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert res_obj["case_id"] == "auto_demo_001"
    assert (out / "verification_report.json").exists()
    assert json.loads((out / "verification_report.json").read_text(encoding="utf-8"))["overall_passed"] is True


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
    rules_bom.write_text(json.dumps({"case_id": "edge_bom", "input": {"path": str(bom_csv)}, "columns": {"empty_col": {"type": "decimal"}}}), encoding="utf-8")
    res_b = run_cleaning(rules_bom, out_dir_override=root / "out_bom")
    assert res_b["quality_report"]["final_table_null_counts"]["empty_col"] == 2
    assert res_b["quality_report"]["columns"]["empty_col"]["not_detected"] == 1
    assert res_b["quality_report"]["columns"]["empty_col"]["missing_token"] == 1
    assert verify_run(root / "out_bom")["overall_passed"] is True


def test_custom_output_contract_nested_and_meta_keys(root: Path) -> None:
    # 1. 元说明键被忽略，嵌套 result_schema.required 精准提取
    nested_oc = {
        "description": "meta description",
        "schema_version": "1.0",
        "required_files": ["cleaned_table.csv"],
        "notes": "must not be required key",
        "result_schema": {
            "type": "object",
            "required": ["case_id", "status", "cleaned_table_path", "summary.kept"],
        },
    }
    assert extract_contract_keys(nested_oc) == ["case_id", "status", "cleaned_table_path", "summary.kept"]

    # 2. 扁平 dict 自动过滤元键，但显式列在 required 中的 "notes" 仍被保留
    flat_oc = {"schema_version": "1.0", "description": "x", "format": "json", "case_id": "str", "status": "str"}
    assert extract_contract_keys(flat_oc) == ["case_id", "status"]
    assert extract_contract_keys({"required": ["case_id", "notes"]}) == ["case_id", "notes"]
    assert extract_contract_keys({"fields": [{"name": "a", "required": True}, {"name": "b", "required": False}]}) == ["a"]
    assert extract_contract_keys({"required_keys": ["case_id", "status"], "description": "y"}) == ["case_id", "status"]

    # 3. 端到端 --auto + 嵌套契约 + 元说明键不误判缺键、不污染 result.json
    inp = root / "oc_in"
    work = root / "oc_work"
    out = root / "oc_out"
    inp.mkdir(parents=True, exist_ok=True)
    (inp / "data.csv").write_text("id,val,unit\nA1,1000,ug/L\nA2,0,mg/L\n", encoding="utf-8")
    (inp / "case.json").write_text(
        json.dumps(
            {
                "case_id": "nested_oc_001",
                "output_contract": {
                    "description": "custom meta",
                    "schema_version": "v4-test",
                    "required_files": ["cleaned_table.csv", "result.json"],
                    "result_schema": {"type": "object", "required": ["case_id", "status", "cleaned_table_path", "row_accounting"]},
                },
                "dictionary": {
                    "primary_key_columns": ["id"],
                    "fields": [
                        {"name": "id", "data_type": "string"},
                        {"name": "val", "data_type": "decimal", "unit_column": "unit", "target_unit": "mg/L"},
                    ],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    assert run_auto_pipeline(inp, work, out) == 0
    res_obj = json.loads((out / "result.json").read_text(encoding="utf-8"))
    for meta_k in ("description", "schema_version", "required_files", "result_schema"):
        assert meta_k not in res_obj
    ver = verify_run(out, case_json=inp / "case.json", result_json=out / "result.json")
    assert ver["overall_passed"] is True and ver["error_count"] == 0

    # 4. 点路径嵌套键支持
    res_obj["summary"] = {"kept": 2}
    res_p = out / "result_dot.json"
    res_p.write_text(json.dumps(res_obj, ensure_ascii=False), encoding="utf-8")
    case_dot = inp / "case_dot.json"
    case_dot.write_text(json.dumps({"case_id": "nested_oc_001", "output_contract": nested_oc}, ensure_ascii=False), encoding="utf-8")
    ver_dot = verify_run(out, case_json=case_dot, result_json=res_p)
    assert ver_dot["overall_passed"] is True


def test_verify_warning_non_blocking_and_fatal_guards(root: Path) -> None:
    inp = root / "warn_in"
    out = root / "warn_out"
    inp.mkdir(parents=True, exist_ok=True)
    raw = inp / "tbl.csv"
    raw.write_text("id,val,unit\nS1,0,mg/L\nS2,1,g/L\n", encoding="utf-8")
    rules = {
        "case_id": "guard_001",
        "input": {"path": str(raw)},
        "columns": {"val": {"type": "decimal", "unit_column": "unit", "target_unit": "mg/L"}},
        "unit_conversions": {"mg/L->mg/L": "1", "g/L->mg/L": "1000"},
        "deduplication": {"enabled": True, "primary_key": ["id"], "key_conflict_policy": "quarantine_conflicts"},
    }
    rp = root / "rules_guard.json"
    rp.write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    run_cleaning(rp, out_dir_override=out)

    # 辅助函数：重算 manifest 中某文件 SHA256 以单独触发特定校验
    def _resign(fname: str) -> None:
        mp = out / "run_manifest.json"
        m = json.loads(mp.read_text(encoding="utf-8"))
        m["output_files"][fname]["sha256"] = sha256_file(out / fname)
        mp.write_text(json.dumps(m, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    cleaned_p = out / "cleaned_table.csv"
    orig_cleaned = cleaned_p.read_text(encoding="utf-8")
    orig_manifest = (out / "run_manifest.json").read_text(encoding="utf-8")
    orig_cl = (out / "change_log.jsonl").read_text(encoding="utf-8")

    # A. 非致命 WARNING（重复主键 + 哨兵词残留 + 日志计数漂移）不阻断退出码 0
    with cleaned_p.open("r", encoding="utf-8", newline="") as f:
        hdr = next(csv.reader(f))
    rows_w = list(_read_csv(cleaned_p))
    row_dup = dict(rows_w[1])
    row_dup["val"] = "ND"  # 模拟工单要求原样保留 ND
    rows_w.append(row_dup)
    with cleaned_p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=hdr)
        w.writeheader()
        w.writerows(rows_w)
    qr_p = out / "quality_report.json"
    orig_qr = qr_p.read_text(encoding="utf-8")
    qr_w = json.loads(orig_qr)
    qr_w["row_accounting"]["kept_cleaned_rows"] = 3
    qr_w["row_accounting"]["total_input_data_rows"] = 3
    qr_w["change_log_event_count"] = 999
    qr_p.write_text(json.dumps(qr_w, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _resign("cleaned_table.csv")
    _resign("quality_report.json")
    ver_w = verify_run(out)
    assert ver_w["overall_passed"] is True and ver_w["error_count"] == 0 and ver_w["warning_count"] == 3
    assert verify_main(["--out-dir", str(out), "--out", str(root / "ver_w.json")]) == 0

    # B. 致命 ERROR：真值 0 被吞成空串 -> 必须 FAIL (exit 1)
    qr_p.write_text(orig_qr, encoding="utf-8")
    rows_z = list(_read_csv(cleaned_p))
    rows_z = rows_z[:2]
    rows_z[0]["val"] = ""
    with cleaned_p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=hdr)
        w.writeheader()
        w.writerows(rows_z)
    qr_z = json.loads(orig_qr)
    qr_z["final_table_null_counts"]["val"] = 1
    qr_p.write_text(json.dumps(qr_z, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _resign("cleaned_table.csv")
    _resign("quality_report.json")
    ver_z = verify_run(out)
    assert ver_z["overall_passed"] is False
    assert any(c["check"] == "zero_value_preservation" and not c["passed"] for c in ver_z["checks"])
    assert verify_main(["--out-dir", str(out), "--out", str(root / "ver_z.json")]) == 1

    # C. 致命 ERROR：单位乱乘 -> unit_conversion_sanity 必须 FAIL
    cleaned_p.write_text(orig_cleaned, encoding="utf-8")
    qr_p.write_text(orig_qr, encoding="utf-8")
    (out / "run_manifest.json").write_text(orig_manifest, encoding="utf-8")
    cl_p = out / "change_log.jsonl"
    bad_evs = []
    for ln in orig_cl.splitlines():
        ev = json.loads(ln)
        if ev.get("action") == "unit_converted":
            ev["new_value"] = "100"  # 应为 1000，故意改错
        bad_evs.append(json.dumps(ev, ensure_ascii=False))
    cl_p.write_text("\n".join(bad_evs) + "\n", encoding="utf-8")
    _resign("change_log.jsonl")
    ver_u = verify_run(out)
    assert ver_u["overall_passed"] is False
    assert any(c["check"] == "unit_conversion_sanity" and not c["passed"] for c in ver_u["checks"])

    # D. 致命 ERROR：change_log.jsonl 含损坏 JSON 行
    cl_p.write_text("{broken json\n", encoding="utf-8")
    _resign("change_log.jsonl")
    ver_b = verify_run(out)
    assert ver_b["overall_passed"] is False
    assert any(c["check"] == "change_log_valid_jsonl" and not c["passed"] for c in ver_b["checks"])


def test_minimal_demo_internal_consistency() -> None:
    demo = _SCRIPT_DIR.parent / "examples" / "minimal_demo"
    for fn in ("case.json", "raw.csv", "cleaned.csv", "row_audit.csv", "result.json"):
        assert (demo / fn).exists(), f"missing minimal_demo/{fn}"
    case_obj = json.loads((demo / "case.json").read_text(encoding="utf-8"))
    res_obj = json.loads((demo / "result.json").read_text(encoding="utf-8"))
    assert res_obj["case_id"] == case_obj["case_id"]
    req = extract_contract_keys(case_obj["output_contract"])
    assert all(k in res_obj for k in req)
    assert res_obj["sources"][0]["sha256"] == sha256_file(demo / "raw.csv")
    raw_rows = _read_csv(demo / "raw.csv")
    clean_rows = _read_csv(demo / "cleaned.csv")
    audit_rows = _read_csv(demo / "row_audit.csv")
    ra = res_obj["row_accounting"]
    assert len(raw_rows) == ra["total_input_data_rows"] == len(audit_rows)
    assert len(clean_rows) == ra["kept_cleaned_rows"]
    assert ra["total_input_data_rows"] == ra["kept_cleaned_rows"] + ra["dedup_removed_rows"] + ra["silent_drops"]
    assert ra["silent_drops"] == 0
    assert any("UNKNOWN_NEEDS_CONFIRMATION" in r["conc__qc_status"] for r in clean_rows)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="rdc_selftest_v4_") as td:
        root = Path(td)
        test_dirty_scientific_table(root)
        test_utf16_and_post_decode_audit(root)
        test_zero_with_unit_and_affine_expressions(root)
        test_order_invariant_dedup_and_conflicts(root)
        test_auto_mode_end_to_end(root)
        test_edge_empty_and_bom_all_null(root)
        test_custom_output_contract_nested_and_meta_keys(root)
        test_verify_warning_non_blocking_and_fatal_guards(root)
    test_minimal_demo_internal_consistency()
    print("[self_test] ALL v4 TESTS PASSED (v2 full suite + nested/meta output_contract, non-blocking warnings exit 0, zero-swallow/unit-error/bad-jsonl fatal guards, minimal_demo consistency)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
