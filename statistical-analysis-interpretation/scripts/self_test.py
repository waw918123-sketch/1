#!/usr/bin/env python3
"""离线回归自测脚本（仅使用临时合成数据与 SQLite 样例，含负向篡改拦截测试）。

运行方式：python3 -B scripts/self_test.py
"""

from __future__ import annotations

import csv
import json
import math
import random
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import stats_core as sc  # noqa: E402
from verify_analysis import verify_directory  # noqa: E402


def _assert_close(a: float, b: float, tol: float, label: str) -> None:
    assert abs(a - b) <= tol, f"{label}: got {a}, expected {b} (tol={tol})"


def test_math_distributions() -> None:
    # Normal PPF/CDF 往返
    for p in (0.001, 0.025, 0.05, 0.25, 0.5, 0.75, 0.95, 0.975, 0.999):
        z = sc.norm_ppf(p)
        _assert_close(sc.norm_cdf(z), p, 1e-11, f"norm roundtrip p={p}")
    _assert_close(sc.norm_ppf(0.975), 1.9599639845, 1e-7, "norm_ppf 0.975")

    # Student's t 临界值（df=10, 30）
    _assert_close(sc.t_ppf(0.975, 10.0), 2.22813885, 1e-5, "t_ppf df=10")
    _assert_close(sc.t_ppf(0.975, 30.0), 2.04227246, 1e-5, "t_ppf df=30")

    # Chi-square 临界值
    _assert_close(sc.chi2_ppf(0.95, 1.0), 3.84145882, 1e-4, "chi2_ppf df=1")
    _assert_close(sc.chi2_ppf(0.95, 5.0), 11.0704977, 1e-4, "chi2_ppf df=5")

    # F 临界值
    _assert_close(sc.f_ppf(0.95, 2.0, 27.0), 3.3541308, 1e-4, "f_ppf(2,27)")

    # Shapiro-Wilk: 常数、小样本、正态 vs 强偏态
    assert sc.shapiro_wilk([1.0, 1.0, 1.0, 1.0])["status"] == "zero_variance"
    assert sc.shapiro_wilk([1.0, 2.0])["status"] == "insufficient_n"
    sw3 = sc.shapiro_wilk([1.0, 2.0, 3.0])
    assert sw3["status"] == "ok" and 0.99 <= sw3["W"] <= 1.0

    rng = random.Random(2025)
    norm_s = [rng.gauss(10.0, 2.0) for _ in range(80)]
    sw_n = sc.shapiro_wilk(norm_s)
    assert sw_n["status"] == "ok" and sw_n["p_value"] > 0.05, f"normal rejected: {sw_n}"
    exp_s = [rng.expovariate(0.5) for _ in range(80)]
    sw_e = sc.shapiro_wilk(exp_s)
    assert sw_e["status"] == "ok" and sw_e["p_value"] < 0.01, f"exponential not rejected: {sw_e}"
    # D'Agostino-Pearson
    dp_n = sc.dagostino_pearson_test(norm_s)
    dp_e = sc.dagostino_pearson_test(exp_s)
    assert dp_n["p_value"] > 0.05 and dp_e["p_value"] < 0.01

    # 多重比较校正：单调性 & 校正 >= 原始
    raw_ps = [0.001, 0.02, 0.04, 0.25]
    for m in ("bonferroni", "holm", "bh"):
        adj = sc.adjust_pvalues(raw_ps, method=m)
        assert all(a >= r - 1e-12 and a <= 1.0 for a, r in zip(adj, raw_ps)), f"mc failed: {m} {adj}"

    # 组间自动选择（两样本、三样本）
    g1 = [10.1, 10.4, 9.8, 10.0, 10.2, 9.9, 10.3, 10.1, 10.2, 9.7]
    g2 = [12.1, 12.4, 11.9, 12.0, 12.5, 11.8, 12.3, 12.2, 11.7, 12.6]
    g3 = [14.0, 14.3, 13.8, 14.1, 14.4, 13.9, 14.2, 14.5, 13.7, 14.0]
    cmp2 = sc.auto_compare_groups({"A": g1, "B": g2}, seed=42, n_boot=500)
    assert cmp2["primary_test"]["p_value"] < 1e-6
    cmp3 = sc.auto_compare_groups({"A": g1, "B": g2, "C": g3}, seed=42, n_boot=500)
    assert cmp3["primary_test"]["p_value"] < 1e-6
    assert len(cmp3["pairwise_posthoc"]) == 3
    assert all(pw["significant_after_adjustment"] for pw in cmp3["pairwise_posthoc"])

    # 配对与 Wilcoxon（含差值为 0）
    a = [10.0, 12.0, 11.0, 15.0, 14.0, 13.0, 16.0, 12.0]
    b = [10.0, 10.0, 9.5, 12.0, 12.0, 11.0, 13.0, 10.5]
    wt = sc.wilcoxon_signed_rank(a, b)
    assert wt["n_zero_dropped"] == 1 and wt["p_value"] < 0.05

    # 相关 & 多元 OLS
    xs = [float(i) for i in range(1, 21)]
    ys = [2.0 * x + 3.0 + (0.1 if i % 2 == 0 else -0.1) for i, x in enumerate(xs)]
    pe = sc.correlation_pearson(xs, ys)
    assert pe["r"] > 0.999 and pe["p_value"] < 1e-10
    ols = sc.ols_regression([[x] for x in xs], ys, ["x"])
    _assert_close(ols["coefficients"][0]["estimate"], 3.0, 0.1, "OLS intercept")
    _assert_close(ols["coefficients"][1]["estimate"], 2.0, 0.02, "OLS slope")
    assert ols["r_squared"] > 0.999

    # Fisher exact & Chi2 小期望警告
    chi = sc.contingency_chi2([[1, 5], [4, 2]], ["R1", "R2"], ["C1", "C2"])
    assert chi["cells_expected_lt_5"] > 0
    assert chi["recommended_primary"] == "Fisher's exact test (2x2)"
    assert 0.0 <= chi["fisher_exact"]["p_value"] <= 1.0


def test_csv_pipeline_and_negative_tampering() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        in_dir = tmp / "input"
        out_dir = tmp / "output"
        in_dir.mkdir()
        csv_path = in_dir / "synthetic.csv"
        rows = [
            ["sample_id", "group", "value_mg_L", "predictor", "outcome_flag"],
            ["S01", "Control", "10.2", "1.0", "neg"],
            ["S02", "Control", "9.8", "1.2", "neg"],
            ["S03", "Control", "0", "0.5", "neg"],         # 真值 0
            ["S04", "Control", "NA", "1.1", "neg"],        # 缺失
            ["S05", "Control", "-999", "1.3", "neg"],      # 哨兵值
            ["S05", "Control", "-999", "1.3", "neg"],      # 精确重复
            ["S06", "TreatA", "15.1", "3.0", "pos"],
            ["S07", "TreatA", "14.8", "2.9", "pos"],
            ["S08", "TreatA", "<0.5", "2.8", "pos"],       # 删失表达
            ["S09", "TreatA", "15.4", "3.1", "pos"],
            ["S10", "TreatA", "95.0", "3.2", "pos"],       # 明显离群点
            ["S11", "TreatB", "20.1", "4.5", "pos"],
            ["S12", "TreatB", "20.5", "4.8", "pos"],
            ["S13", "TreatB", "19.9", "4.6", "pos"],
            ["S14", "TreatB", "20.2", "4.7", "pos"],
            ["S15", "TreatB", "21.0", "4.9", "pos"],       # 主键冲突组 1
            ["S15", "TreatB", "22.5", "5.0", "pos"],       # 主键冲突组 2
        ]
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)

        case_json = in_dir / "case.json"
        case_json.write_text(
            json.dumps({
                "case_id": "SYNTH-CSV-001",
                "output_contract": {
                    "required_fields": ["case_id", "status", "summary", "results", "sources", "uncertainty", "change_records"]
                },
            }, ensure_ascii=False),
            encoding="utf-8",
        )

        insp_path = tmp / "inspection.json"
        res_path = out_dir / "result.json"
        subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "inspect_inputs.py"), "--input-dir", str(in_dir), "--out", str(insp_path), "--init-result", str(res_path)],
            check=True,
        )
        insp = json.loads(insp_path.read_text(encoding="utf-8"))
        sha = [f["sha256"] for f in insp["files"] if f["name"] == "synthetic.csv"][0]
        # 验证初始化了 partial 骨架与完整键
        init_res = json.loads(res_path.read_text(encoding="utf-8"))
        assert init_res["status"] == "partial" and init_res["case_id"] == "SYNTH-CSV-001"
        assert "results" in init_res and "change_records" in init_res

        plan = {
            "plan_version": "1.0",
            "case_id": "SYNTH-CSV-001",
            "input": {"source_type": "csv", "path": str(csv_path), "expected_sha256": sha},
            "settings": {
                "alpha": 0.05,
                "ci_level": 0.95,
                "multiple_comparison_method": "holm",
                "outlier_method": "iqr",
                "outlier_action": "flag",
                "duplicate_policy": "primary_key_dedup",
                "primary_key_columns": ["sample_id"],
                "random_seed": 42,
                "bootstrap_iterations": 400,
            },
            "field_dictionary": {
                "value_mg_L": {"role": "numeric_outcome", "unit": "mg/L", "sentinel_numeric": [-999]},
                "predictor": {"role": "numeric_predictor", "unit": "unitless"},
                "group": {"role": "categorical_group"},
            },
            "analyses": [
                {"id": "desc_main", "type": "descriptive", "columns": ["value_mg_L"]},
                {"id": "cmp_grp", "type": "group_comparison", "outcome": "value_mg_L", "group": "group"},
                {"id": "corr_vp", "type": "correlation", "x": "predictor", "y": "value_mg_L"},
                {"id": "ols_vp", "type": "regression", "features": ["predictor"], "target": "value_mg_L"},
                {"id": "chi2_gf", "type": "contingency", "row": "group", "col": "outcome_flag"},
            ],
        }
        plan_path = tmp / "plan.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "analyze_pipeline.py"), "--plan", str(plan_path), "--out-dir", str(out_dir)],
            check=True,
        )

        # 确认核心审计数字
        audit = json.loads((out_dir / "cleaning_audit.json").read_text(encoding="utf-8"))
        assert audit["row_conservation"]["n_raw"] == 17
        assert audit["row_conservation"]["n_exact_duplicates_removed"] == 1
        assert audit["row_conservation"]["n_pk_conflict_quarantined"] == 2
        assert audit["row_conservation"]["n_analysis_ready"] == 14
        col_a = audit["columns"]["value_mg_L"]
        assert col_a["n_true_zero_preserved"] == 1
        assert col_a["n_missing_total"] == 1
        assert col_a["n_sentinel_excluded"] == 1
        assert col_a["n_censored_preserved"] == 1

        # 确认 SVG 生成
        assert (out_dir / "charts" / "cmp_grp_boxplot.svg").exists()
        assert (out_dir / "charts" / "corr_vp_scatter.svg").exists()

        # 正向核验通过
        ver_ok = verify_directory(out_dir, case_json, res_path)
        assert ver_ok["overall_passed"], f"positive verify failed: {ver_ok}"

        # 负向测试 1：篡改报告中的行数
        rep = (out_dir / "analysis_report.md").read_text(encoding="utf-8")
        (out_dir / "analysis_report.md").write_text(rep.replace("原始记录数：**17**", "原始记录数：**99**"), encoding="utf-8")
        ver_bad1 = verify_directory(out_dir, case_json, res_path)
        assert not ver_bad1["overall_passed"], "tampered report was not intercepted!"
        (out_dir / "analysis_report.md").write_text(rep, encoding="utf-8")

        # 负向测试 2：删除 result.json 中的 output_contract 键
        bad_res = dict(init_res)
        bad_res.pop("results")
        res_path.write_text(json.dumps(bad_res, ensure_ascii=False), encoding="utf-8")
        ver_bad2 = verify_directory(out_dir, case_json, res_path)
        assert not ver_bad2["overall_passed"], "missing contract key was not intercepted!"
        res_path.write_text(json.dumps(init_res, ensure_ascii=False), encoding="utf-8")

        # 负向测试 3：sql_query_log 注入写操作 SQL
        (out_dir / "sql_query_log.json").write_text(
            json.dumps([{"sql": "DROP TABLE measurements", "mode": "read_only"}]),
            encoding="utf-8",
        )
        ver_bad3 = verify_directory(out_dir, case_json, res_path)
        assert not ver_bad3["overall_passed"], "forbidden SQL was not intercepted!"


def test_sqlite_readonly_pipeline() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        db_path = tmp / "lab_data.sqlite"
        out_dir = tmp / "out_sql"
        conn = sqlite3.connect(db_path)
        conn.execute("CREATE TABLE measurements (id INT, grp TEXT, response REAL)")
        data = [
            (1, "A", 5.1), (2, "A", 5.3), (3, "A", 4.9), (4, "A", 5.0), (5, "A", 5.2),
            (6, "B", 7.8), (7, "B", 8.1), (8, "B", 7.9), (9, "B", None), (10, "B", 8.0),
            (10, "B", 8.0),
        ]
        conn.executemany("INSERT INTO measurements VALUES (?, ?, ?)", data)
        conn.commit()
        conn.close()

        in_dir = tmp / "in"
        in_dir.mkdir()
        moved = in_dir / "lab_data.sqlite"
        db_path.replace(moved)
        insp_path = tmp / "insp.json"
        subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "inspect_inputs.py"), "--input-dir", str(in_dir), "--out", str(insp_path)],
            check=True,
        )
        insp = json.loads(insp_path.read_text(encoding="utf-8"))
        sha = insp["files"][0]["sha256"]
        assert insp["files"][0]["status"] == "ok"
        assert insp["files"][0]["tables"][0]["total_rows"] == 11

        plan = {
            "case_id": "SYNTH-SQL-001",
            "input": {"source_type": "sqlite", "path": str(moved), "expected_sha256": sha, "sqlite_table": "measurements"},
            "settings": {"alpha": 0.05, "ci_level": 0.95, "duplicate_policy": "exact_dedup", "random_seed": 7, "bootstrap_iterations": 400},
            "field_dictionary": {"response": {"role": "numeric_outcome", "unit": "μg/mL"}},
            "analyses": [{"id": "grp_sql", "type": "group_comparison", "outcome": "response", "group": "grp"}],
        }
        plan_path = tmp / "plan_sql.json"
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "analyze_pipeline.py"), "--plan", str(plan_path), "--out-dir", str(out_dir)],
            check=True,
        )
        ver = verify_directory(out_dir)
        assert ver["overall_passed"], f"sqlite verify failed: {ver}"
        sql_log = json.loads((out_dir / "sql_query_log.json").read_text(encoding="utf-8"))
        assert len(sql_log) == 1 and sql_log[0]["mode"] == "read_only" and sql_log[0]["rows_returned"] == 11


def main() -> int:
    test_math_distributions()
    print("[PASS] math distributions, assumption tests, effect sizes, CIs, OLS, Fisher exact")
    test_csv_pipeline_and_negative_tampering()
    print("[PASS] CSV dirty pipeline, audit conservation, SVG charts, negative tampering interception")
    test_sqlite_readonly_pipeline()
    print("[PASS] SQLite read-only introspection, query logging, and verification")
    print("ALL SELF-TESTS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
