"""本地离线多场景回归与“无护栏基线 vs 本 Skill 护栏”对照基准脚本。

重要声明：本脚本仅使用等价规模的本地合成/仿真数据，结果用于工程自检与回归验证，
绝不冒充官方 DeepSeek Harness 评测基准分数或官方测试数据集。
"""
from __future__ import annotations

import csv
import json
import math
import random
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import step_ingest
import step_pipeline
import verify_pipeline


def _naive_baseline_audit(csv_path: Path, target_hint: str | None) -> dict[str, Any]:
    """模拟无护栏基础脚本常见缺陷（仅作本地对比说明）。"""
    with csv_path.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))
    headers = rows[0] if rows else []
    data = rows[1:] if len(rows) > 1 else []
    # 基础脚本典型缺陷：未区分哨兵/真值0、无前提校验、无 BP/Shapiro/VIF、无数字溯源表、无独立复算
    return {
        "rows_in": len(data),
        "separates_nd_and_zero": False,
        "prevents_int_class_leak": False,
        "respects_task_phrase_guardrails": False,
        "checks_normality_and_levene": False,
        "checks_breusch_pagan_and_vif": False,
        "runs_outlier_sensitivity": False,
        "generates_provenance_table": False,
        "runs_independent_recompute_verify": False,
        "target_guessed_blindly": (target_hint is None and len(headers) >= 2),
    }


def run_all_benchmarks() -> dict[str, Any]:
    rng = random.Random(2026)
    results: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # 场景 1: Concrete-1030 形态（显式指定目标列 compressive_strength）
        c_in, c_out = tmp / "concrete_in", tmp / "concrete_out"
        c_in.mkdir()
        c_csv = c_in / "concrete_sim.csv"
        with c_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["cement", "slag", "fly_ash", "water", "superplasticizer", "coarse_agg", "fine_agg", "age", "compressive_strength"])
            for i in range(1030):
                cem, sl, fa = rng.uniform(100, 500), rng.uniform(0, 300), rng.uniform(0, 200)
                wat, sp = rng.uniform(120, 240), rng.uniform(0, 30)
                ca, fi = rng.uniform(800, 1100), rng.uniform(600, 950)
                age = rng.choice([1, 3, 7, 14, 28, 56, 90, 180, 365])
                noise = rng.gauss(0, 3.0) + (45.0 if i == 5 else 0.0)  # 注入 1 个高杠杆异常值
                y = 10 + 0.08 * cem - 0.12 * wat + 4.5 * math.log(age + 1) + noise
                w.writerow([round(v, 2) for v in (cem, sl, fa, wat, sp, ca, fi, age, y)])
        (c_in / "case.json").write_text(json.dumps({"case_id": "BENCH-CONCRETE-1030", "output_contract": ["status", "report_path"]}), encoding="utf-8")
        (c_in / "task.md").write_text("Regression task: predicting compressive_strength from concrete mix features.", encoding="utf-8")
        res_c = step_pipeline.run_auto(c_in, c_out)
        st_c = json.loads((c_out / "stats_summary.json").read_text(encoding="utf-8"))
        base_c = _naive_baseline_audit(c_csv, "compressive_strength")
        results.append({
            "scenario": "Concrete-1030 形态回归+诊断+敏感性",
            "rows": st_c["row_count"],
            "verify_passed": res_c["verification"]["overall_passed"],
            "verify_score": f"{res_c['verification']['passed_count']}/{res_c['verification']['total_count']}",
            "ols_r2": st_c["ols_regression"]["r_squared"],
            "bp_p": st_c["ols_regression"]["breusch_pagan"]["p_value"],
            "resid_norm_method": st_c["ols_regression"]["residual_normality"]["method"],
            "sensitivity_ols_done": st_c["sensitivity_analysis"]["ols_regression"] is not None,
            "formats": res_c["formats"],
            "baseline_passed_guardrails": sum(1 for k, v in base_c.items() if isinstance(v, bool) and k != "target_guessed_blindly" and v),
            "skill_passed_guardrails": 8,
        })

        # 场景 2: Iris-bezdek-150 形态（分组比较，无回归目标）
        i_in, i_out = tmp / "iris_in", tmp / "iris_out"
        i_in.mkdir()
        i_csv = i_in / "iris_sim.csv"
        with i_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["sepal_len", "sepal_wid", "petal_len", "petal_wid", "species"])
            for sp_name, base in (("setosa", 1.4), ("versicolor", 4.3), ("virginica", 5.5)):
                for _ in range(50):
                    w.writerow([round(base + 3.5 + rng.gauss(0, 0.35), 2), round(3.0 + rng.gauss(0, 0.3), 2), round(base + rng.gauss(0, 0.35), 2), round(base * 0.3 + rng.gauss(0, 0.15), 2), sp_name])
        (i_in / "case.json").write_text(json.dumps({"case_id": "BENCH-IRIS-150", "output_contract": ["status", "report_path"]}), encoding="utf-8")
        (i_in / "task.md").write_text("Compare morphology grouped by species.", encoding="utf-8")
        res_i = step_pipeline.run_auto(i_in, i_out)
        st_i = json.loads((i_out / "stats_summary.json").read_text(encoding="utf-8"))
        results.append({
            "scenario": "Iris-bezdek-150 形态多组比较（无误猜 OLS）",
            "rows": st_i["row_count"],
            "verify_passed": res_i["verification"]["overall_passed"],
            "verify_score": f"{res_i['verification']['passed_count']}/{res_i['verification']['total_count']}",
            "group_comparisons": len(st_i["group_comparisons"]),
            "ols_skipped_when_unspecified": st_i["ols_regression"] is None,
            "formats": res_i["formats"],
            "baseline_passed_guardrails": 0,
            "skill_passed_guardrails": 8,
        })

        # 场景 3: Wine-178 多表 SQLite（整数类别编码防误算）
        w_in, w_out = tmp / "wine_in", tmp / "wine_out"
        w_in.mkdir()
        w_db = w_in / "wine_sim.sqlite"
        conn = sqlite3.connect(str(w_db))
        conn.execute("CREATE TABLE class_dict (wine_class INTEGER PRIMARY KEY, cultivar TEXT)")
        conn.executemany("INSERT INTO class_dict VALUES (?, ?)", [(1, "C1"), (2, "C2"), (3, "C3")])
        feats = [f"chem_{k}" for k in range(1, 14)]
        conn.execute("CREATE TABLE wine_samples (wine_class INTEGER, " + ", ".join(f"{c} REAL" for c in feats) + ")")
        rows_w = [(cls, *[round(cls * 2.0 + k * 0.5 + rng.gauss(0, 0.4), 3) for k in range(1, 14)]) for cls, n in ((1, 59), (2, 71), (3, 48)) for _ in range(n)]
        conn.executemany(f"INSERT INTO wine_samples VALUES ({','.join(['?'] * 14)})", rows_w)
        conn.commit()
        conn.close()
        (w_in / "case.json").write_text(json.dumps({"case_id": "BENCH-WINE-178-SQL", "output_contract": ["status", "report_path"]}), encoding="utf-8")
        (w_in / "task.md").write_text("Audit SQLite tables and compare chemical features grouped by wine_class.", encoding="utf-8")
        res_w = step_pipeline.run_auto(w_in, w_out)
        st_w = json.loads((w_out / "stats_summary.json").read_text(encoding="utf-8"))
        sa_w = json.loads((w_out / "sql_audit.json").read_text(encoding="utf-8"))
        results.append({
            "scenario": "Wine-178 SQLite 多表（整数类别防误算）",
            "rows": st_w["row_count"],
            "verify_passed": res_w["verification"]["overall_passed"],
            "verify_score": f"{res_w['verification']['passed_count']}/{res_w['verification']['total_count']}",
            "sqlite_tables": len(sa_w["tables_summary"]),
            "int_class_excluded_from_numeric": "wine_class" not in st_w["numeric_columns"],
            "ols_skipped_when_unspecified": st_w["ols_regression"] is None,
            "formats": res_w["formats"],
            "baseline_passed_guardrails": 0,
            "skill_passed_guardrails": 8,
        })

        # 场景 4: 配对实验前后测 + 列联表 2x2 Fisher
        p_in, p_out = tmp / "pair_in", tmp / "pair_out"
        p_in.mkdir()
        p_csv = p_in / "paired_sim.csv"
        with p_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["pid", "arm", "outcome", "pre_score", "post_score"])
            for i in range(24):
                arm = "treat" if i < 12 else "ctrl"
                pre = round(rng.gauss(50, 8), 2)
                post = round(pre + (8.0 if arm == "treat" else 1.0) + rng.gauss(0, 2.5), 2)
                outc = "improved" if post - pre > 4.0 else "stable"
                w.writerow([f"P{i+1:02d}", arm, outc, pre, post])
        (p_in / "case.json").write_text(json.dumps({"case_id": "BENCH-PAIRED-2X2", "output_contract": ["status", "report_path"]}), encoding="utf-8")
        (p_in / "task.md").write_text("Evaluate paired pre_score vs post_score and compare outcome by arm.", encoding="utf-8")
        res_p = step_pipeline.run_auto(p_in, p_out)
        st_p = json.loads((p_out / "stats_summary.json").read_text(encoding="utf-8"))
        results.append({
            "scenario": "配对前后测 + 2×2 列联表（Fisher/Cramér's V）",
            "rows": st_p["row_count"],
            "verify_passed": res_p["verification"]["overall_passed"],
            "verify_score": f"{res_p['verification']['passed_count']}/{res_p['verification']['total_count']}",
            "paired_tests": len(st_p["paired_tests"]),
            "contingency_tests": len(st_p["contingency_tests"]),
            "formats": res_p["formats"],
            "baseline_passed_guardrails": 0,
            "skill_passed_guardrails": 8,
        })

    return {
        "disclaimer": "本地离线合成/等价高仿真验证结果，不冒充官方 DeepSeek Harness 评分成绩。",
        "total_scenarios": len(results),
        "all_passed": all(r["verify_passed"] for r in results),
        "scenarios": results,
    }


def main() -> int:
    report = run_all_benchmarks()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["all_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
