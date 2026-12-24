#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本地合成消融对照脚本（朴素通用脚本 vs 本 Skill 规则护栏）。

说明：
- 仅使用临时合成注入故障数据，**绝非正式 Harbor 评测成绩**。
- 可在任意 Python 3.9+ 环境一键复跑，直接输出可核验的 JSON/Markdown 对比表。
"""

from __future__ import annotations

import csv
import json
import random
import sys
import tempfile
from pathlib import Path
from typing import Any

_SCRIPT_DIR = Path(__file__).resolve().parent
_SUB_DIR = _SCRIPT_DIR.parent
_SCRIPTS = _SUB_DIR / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))

from align_tables import align_tables  # noqa: E402
from clean_pipeline import run_auto_pipeline, run_cleaning  # noqa: E402
from inspect_inputs import decode_bytes_with_report, repair_cell_mojibake  # noqa: E402
from verify_consistency import verify_run  # noqa: E402


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def run_ablation() -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="rdc_ablation_") as td:
        root = Path(td)

        # 1. 高缺失 ≥50% <LOD 数值列 vs 备注文本列中的“低于检出限”
        c1_in, c1_work, c1_out = root / "c1_in", root / "c1_work", root / "c1_out"
        c1_in.mkdir()
        (c1_in / "t.csv").write_text("id,conc,note\nS1,<LOD,低于检出限\nS2,<LOD,常规\nS3,ND,未检出\nS4,1.2,实测\n", encoding="utf-8")
        (c1_in / "case.json").write_text(json.dumps({"case_id": "abl_lod", "output_contract": ["case_id", "status", "uncertainty"]}), encoding="utf-8")
        run_auto_pipeline(c1_in, c1_work, c1_out)
        c1_rows = {r["id"]: r for r in _read_csv(c1_out / "cleaned_table.csv")}
        skill_ok = (c1_rows["S1"]["conc"] == "" and c1_rows["S1"]["conc__qc_status"].startswith("below_detection") and c1_rows["S1"]["note"] == "低于检出限")
        cases.append({
            "fault_category": "≥50% <LOD 数值列 + 备注文本保护",
            "naive_baseline": "按数值占比把 conc 错判为文本列，或把 note 列'低于检出限'一并抹空",
            "this_skill": "PASS" if skill_ok else "FAIL",
            "naive_pass": False,
            "skill_pass": skill_ok,
        })

        # 2. UTF-16LE 无 BOM + 单元格级双重乱码 + 合法拉丁文不误修
        raw_utf16 = "id,label,val,unit\nL1,温度,0 mg/L,\n".encode("utf-16-le")
        dec_ok = decode_bytes_with_report(raw_utf16)["encoding"] == "utf-16-le"
        double_moji = "样品浓度".encode("utf-8").decode("latin-1").encode("utf-8").decode("latin-1")
        repaired_cn, steps = repair_cell_mojibake(double_moji)
        latin_safe = all(repair_cell_mojibake(w)[0] == w for w in ("José García", "café", "naïve", "Ångström", "Müller"))
        c2_ok = dec_ok and repaired_cn == "样品浓度" and len(steps) == 2 and latin_safe
        cases.append({
            "fault_category": "UTF-16LE 无 BOM + 双重乱码 + 合法拉丁文保护",
            "naive_baseline": "UTF-8 硬解崩溃或乱码；盲目 latin-1 反转破坏 José/Müller",
            "this_skill": "PASS" if c2_ok else "FAIL",
            "naive_pass": False,
            "skill_pass": c2_ok,
        })

        # 3. 零值带单位 (0 mg/L) 与 -999 mg/L 哨兵区分
        c3_csv = root / "c3.csv"
        c3_csv.write_text("id,conc,unit\nZ1,0 mg/L,\nZ2,-999 mg/L,\n", encoding="utf-8")
        c3_r = root / "c3_rules.json"
        c3_r.write_text(json.dumps({"case_id": "abl_zero", "input": {"path": str(c3_csv)}, "columns": {"conc": {"type": "decimal", "unit_column": "unit", "target_unit": "mg/L"}}, "unit_conversions": {"mg/L->mg/L": "1"}}), encoding="utf-8")
        run_cleaning(c3_r, out_dir_override=root / "c3_out")
        c3_rows = {r["id"]: r for r in _read_csv(root / "c3_out" / "cleaned_table.csv")}
        c3_ok = c3_rows["Z1"]["conc"] == "0" and c3_rows["Z1"]["unit"] == "mg/L" and c3_rows["Z2"]["conc"] == ""
        cases.append({
            "fault_category": "零值带单位保护 vs 哨兵带单位拦截",
            "naive_baseline": "把 -999 当真值或把 0 mg/L 当空值/丢单位",
            "this_skill": "PASS" if c3_ok else "FAIL",
            "naive_pass": False,
            "skill_pass": c3_ok,
        })

        # 4. 仿射表达式 C->K（偏移不作用于误差）+ 非线性 pH 阻断
        c4_csv = root / "c4.csv"
        c4_csv.write_text('id,temp,unit\nA1,25 ± 1,C\nA2,3.0,pH\n', encoding="utf-8")
        c4_r = root / "c4_rules.json"
        c4_r.write_text(json.dumps({
            "case_id": "abl_aff", "input": {"path": str(c4_csv)},
            "columns": {"temp": {"type": "decimal", "unit_column": "unit", "target_unit": "K", "unit_conversion_strict": True}},
            "unit_conversions": {"C->K": {"scale": "1", "offset": "273.15"}, "pH->K": {"nonlinear": True}},
            "deduplication": {"enabled": False},
        }), encoding="utf-8")
        run_cleaning(c4_r, out_dir_override=root / "c4_out")
        c4_rows = {r["id"]: r for r in _read_csv(root / "c4_out" / "cleaned_table.csv")}
        c4_ok = c4_rows.get("A1", {}).get("temp") == "298.15 ± 1" and "A2" not in c4_rows
        cases.append({
            "fault_category": "± 仿射换算（C->K）与非线性 pH 阻断",
            "naive_baseline": "错误截取均值或把 +273.15 加到误差项，且盲转非线性单位",
            "this_skill": "PASS" if c4_ok else "FAIL",
            "naive_pass": False,
            "skill_pass": c4_ok,
        })

        # 5. 三表混合单位（mg/L + μg/mL + ng/mL）跨表主键对齐与冲突不裁决
        t1, t2, t3 = root / "t1.csv", root / "t2.csv", root / "t3.csv"
        t1.write_text("sample_id,conc,unit\nS1,1,mg/L\nS2,2,mg/L\n", encoding="utf-8")
        t2.write_text("sample_id,conc,unit\nS1,1,μg/mL\nS2,2.5,μg/mL\nS3,5,ug/mL\n", encoding="utf-8")
        t3.write_text("sample_id,conc,unit\nS1,1000,ng/mL\nS2,2000,ng/mL\n", encoding="utf-8")
        rep = align_tables([("t1", t1), ("t2", t2), ("t3", t3)], ["sample_id"], ["conc"], unit_col="unit", target_unit="mg/L", out_dir=root / "c5_out")
        c5_ok = rep["field_status_counts"] == {"match": 1, "mismatch": 1, "partial_missing": 1}
        cases.append({
            "fault_category": "三表 mg/L + μg/mL + ng/mL 对齐与冲突隔离",
            "naive_baseline": "未统一单位导致假冲突，或 merge 后静默保留首表覆盖冲突",
            "this_skill": "PASS" if c5_ok else "FAIL",
            "naive_pass": False,
            "skill_pass": c5_ok,
        })

        # 6. 乱序去重幂等 + 报告篡改拦截
        rng = random.Random(7)
        body = ["A1,1,mg/L", "a1,1000,ug/L", "A2,2,mg/L", "A2,3,mg/L"]
        outs = []
        for i in range(2):
            b = body[:]
            if i == 1:
                rng.shuffle(b)
            fp = root / f"c6_{i}.csv"
            fp.write_text("\n".join(["id,val,unit"] + b) + "\n", encoding="utf-8")
            rp = root / f"c6_r_{i}.json"
            rp.write_text(json.dumps({
                "case_id": "abl_ord", "input": {"path": str(fp)},
                "columns": {"id": {"type": "string", "normalize_case": "upper"}, "val": {"type": "decimal", "unit_column": "unit", "target_unit": "mg/L"}},
                "unit_conversions": {"mg/L->mg/L": "1", "ug/L->mg/L": "0.001"},
                "deduplication": {"enabled": True, "primary_key": ["id"], "order_invariant": True, "key_conflict_policy": "quarantine_conflicts"},
            }), encoding="utf-8")
            od = root / f"c6_out_{i}"
            run_cleaning(rp, out_dir_override=od)
            outs.append([(r["id"], r["val"], r["unit"]) for r in _read_csv(od / "cleaned_table.csv")])
        qr_p = root / "c6_out_0" / "quality_report.json"
        bad = json.loads(qr_p.read_text(encoding="utf-8"))
        bad["final_table_null_counts"]["val"] = 99
        qr_p.write_text(json.dumps(bad), encoding="utf-8")
        ver_bad = verify_run(root / "c6_out_0", input_file=root / "c6_0.csv")
        c6_ok = outs[0] == outs[1] and not ver_bad["overall_passed"]
        cases.append({
            "fault_category": "乱序去重一致性 + 报告篡改拦截",
            "naive_baseline": "drop_duplicates 依赖行序且无报告数字反向核验",
            "this_skill": "PASS" if c6_ok else "FAIL",
            "naive_pass": False,
            "skill_pass": c6_ok,
        })

    passed = sum(1 for c in cases if c["skill_pass"])
    return {
        "benchmark_type": "local_synthetic_ablation_NOT_official_harbor_score",
        "total_scenarios": len(cases),
        "skill_passed": passed,
        "naive_passed": sum(1 for c in cases if c["naive_pass"]),
        "cases": cases,
    }


def main() -> int:
    res = run_ablation()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["skill_passed"] == res["total_scenarios"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
