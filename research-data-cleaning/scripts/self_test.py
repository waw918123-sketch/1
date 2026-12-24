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

from align_tables import align_tables  # noqa: E402
from clean_pipeline import norm_unit_str, run_auto_pipeline, run_cleaning  # noqa: E402
from inspect_inputs import decode_bytes_with_report, inspect_directory, repair_cell_mojibake, sha256_file  # noqa: E402
from verify_consistency import verify_run  # noqa: E402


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


def test_v3_high_missing_lod_and_text_guard(root: Path) -> None:
    inp, work, out = root / "v3_lod_in", root / "v3_lod_work", root / "v3_lod_out"
    inp.mkdir(parents=True, exist_ok=True)
    # conc 列 50% 以上为 <LOD/ND，但有单位与实测线索 -> 必须升为 decimal；note 列纯文本含“低于检出限” -> 绝不可抹空
    (inp / "lod_table.csv").write_text(
        "id,conc,note\nL1,<LOD,低于检出限\nL2,<LOD,常规复测\nL3,ND,未检出\nL4,1.25,实测\nL5,0,真值零\n",
        encoding="utf-8",
    )
    # 同时验证 caseId / required_outputs / 内嵌字典 键名回退
    (inp / "case.json").write_text(
        json.dumps(
            {
                "caseId": "v3_lod_fallback",
                "required_outputs": ["case_id", "status", "cleaned_table_path", "custom_summary"],
                "data_dictionary": {
                    "primary_key_columns": ["id"],
                    "fields": [
                        {"name": "id", "type": "string", "semantic_role": "primary_key"},
                        {"name": "conc", "type": "number", "physical_min": 0},
                        {"name": "note", "type": "string"},
                    ],
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    # 含 unresolved 字段时返回 status="partial" 且 verify_consistency 仍全部通过
    assert run_auto_pipeline(inp, work, out) == 0
    rows = {r["id"]: r for r in _read_csv(out / "cleaned_table.csv")}
    assert rows["L1"]["conc"] == "" and rows["L1"]["conc__qc_status"].startswith("below_detection")
    assert rows["L1"]["note"] == "低于检出限" and rows["L3"]["note"] == "未检出"
    assert rows["L5"]["conc"] == "0" and "zero" in rows["L5"]["conc__qc_status"]
    res_obj = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert res_obj["case_id"] == "v3_lod_fallback"
    assert res_obj["contract_coverage"]["case_id"] == "present"
    assert res_obj["contract_coverage"]["cleaned_table_path"] == "auto_filled"
    assert res_obj["contract_coverage"]["custom_summary"] == "unresolved"
    assert res_obj["status"] == "partial"
    # 确保报告与清单不含本机绝对路径
    import re
    abs_re = re.compile(r"(?:[A-Za-z]:\\|/Users/|/home/|/tmp/|/var/folders/)")
    for fn in ("quality_report.json", "quality_report.md", "run_manifest.json", "result.json"):
        assert not abs_re.search((out / fn).read_text(encoding="utf-8")), f"abs path leaked in {fn}"
    # 无字典、仅靠 ≥50% <LOD + 1 个 <0.5 线索的列也必须自动升为 decimal
    inp2, work2, out2 = root / "v3_nodict_in", root / "v3_nodict_work", root / "v3_nodict_out"
    inp2.mkdir(parents=True, exist_ok=True)
    (inp2 / "t2.csv").write_text("id,val,comment\nA,<LOD,低于检出限\nB,<LOD,备注\nC,ND,未检出\nD,<0.5,检出下限\n", encoding="utf-8")
    (inp2 / "case.json").write_text(json.dumps({"name": "nodict_case", "output_fields": ["case_id", "status"]}), encoding="utf-8")
    assert run_auto_pipeline(inp2, work2, out2) == 0
    r2 = {r["id"]: r for r in _read_csv(out2 / "cleaned_table.csv")}
    assert r2["A"]["val"] == "" and r2["A"]["val__qc_status"].startswith("below_detection")
    assert r2["D"]["val"] == "<0.5" and r2["D"]["val__qc_status"].startswith("censored_bound")
    assert r2["A"]["comment"] == "低于检出限"


def test_v3_double_mojibake_and_latin_protection(root: Path) -> None:
    cn_orig = "样品浓度"
    single_moji = cn_orig.encode("utf-8").decode("latin-1")
    double_moji = single_moji.encode("utf-8").decode("latin-1")
    sym_moji = "µg/mL".encode("utf-8").decode("latin-1")
    assert repair_cell_mojibake(single_moji)[0] == cn_orig
    rep_d, steps_d = repair_cell_mojibake(double_moji)
    assert rep_d == cn_orig and len(steps_d) == 2
    assert repair_cell_mojibake(sym_moji)[0] == "µg/mL"
    # 合法拉丁文绝不能被误修
    for word in ("José García", "café", "naïve", "Ångström", "Müller", "résumé", "São Paulo"):
        fixed, st = repair_cell_mojibake(word)
        assert fixed == word and not st, f"corrupted valid latin: {word} -> {fixed}"
    # 端到端表格校验 __raw 保留乱码原文 + change_log 记录 mojibake_repaired
    csv_p = root / "moji.csv"
    csv_p.write_text(f"id,label,author\nM1,{double_moji},José García\n", encoding="utf-8")
    rp = root / "r_moji.json"
    rp.write_text(json.dumps({"case_id": "moji_01", "input": {"path": str(csv_p)}}), encoding="utf-8")
    od = root / "o_moji"
    res = run_cleaning(rp, out_dir_override=od)
    rows = _read_csv(od / "cleaned_table.csv")
    assert rows[0]["label"] == cn_orig and rows[0]["label__raw"] == double_moji
    assert rows[0]["author"] == "José García"
    assert res["quality_report"]["post_decode_cell_repairs"]["mojibake_repaired_cells"] == 1
    events = [json.loads(ln) for ln in (od / "change_log.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any(e["action"] == "mojibake_repaired" and e["old_value"] == double_moji and e["new_value"] == cn_orig for e in events)


def test_v3_unit_aliases_and_three_table_alignment(root: Path) -> None:
    assert norm_unit_str("mg l-1") == "mg/L"
    assert norm_unit_str("mg·L⁻¹") == "mg/L"
    assert norm_unit_str("µg/mL") == "ug/mL"
    assert norm_unit_str("ug·mL⁻¹") == "ug/mL"
    assert norm_unit_str("℃") == "C"
    assert norm_unit_str("μmol·L⁻¹") == "uM"
    assert norm_unit_str("ppm") == "ppm"  # 模糊单位绝不擅自换算或重写

    t1, t2, t3 = root / "a_t1.csv", root / "a_t2.csv", root / "a_t3.csv"
    t1.write_text("sample_id,conc,unit\nS1,1.0,mg·L⁻¹\nS2,2.0,mg/L\nS4,0,mg l-1\n", encoding="utf-8")
    t2.write_text("sample_id,conc,unit\n s1 ,1.0,µg/mL\nS2,2.5,ug/mL\nS3,5.0,μg/mL\n", encoding="utf-8")
    t3.write_text("sample_id,conc,unit\nS1,1000,ng/mL\nS2,2000,ng·mL⁻¹\n", encoding="utf-8")
    out_a = root / "align_out"
    rep = align_tables(
        [("lab_a", t1), ("lab_b", t2), ("lab_c", t3)],
        key_cols=["sample_id"],
        value_cols=["conc"],
        unit_col="unit",
        target_unit="mg/L",
        out_dir=out_a,
    )
    assert rep["field_status_counts"] == {"match": 1, "mismatch": 1, "partial_missing": 2}
    assert rep["conflict_count"] == 1
    conflicts = _read_csv(out_a / "alignment_conflicts.csv")
    assert conflicts[0]["primary_key"] == "s2" and conflicts[0]["status"] == "mismatch"
    import re
    abs_re = re.compile(r"(?:[A-Za-z]:\\|/Users/|/home/|/tmp/|/var/folders/)")
    assert not abs_re.search((out_a / "alignment_report.json").read_text(encoding="utf-8"))
    assert not abs_re.search((out_a / "alignment_report.md").read_text(encoding="utf-8"))


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="rdc_selftest_v3_") as td:
        root = Path(td)
        test_dirty_scientific_table(root)
        test_utf16_and_post_decode_audit(root)
        test_zero_with_unit_and_affine_expressions(root)
        test_order_invariant_dedup_and_conflicts(root)
        test_auto_mode_end_to_end(root)
        test_edge_empty_and_bom_all_null(root)
        test_v3_high_missing_lod_and_text_guard(root)
        test_v3_double_mojibake_and_latin_protection(root)
        test_v3_unit_aliases_and_three_table_alignment(root)
    print("[self_test] ALL v3 TESTS PASSED (GBK, UTF-16±BOM, double-mojibake+latin-safe, >=50%<LOD+text-guard, unit-aliases+3-table-align, zero-with-unit, affine/nonlinear, order-invariant, case-fallback, zero-abs-paths, --auto, negative audit)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
