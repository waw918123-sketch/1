#!/usr/bin/env python3
"""离线回归自测脚本 v2（仅使用临时合成数据与 SQLite 样例）。

覆盖：
1. 纯标准库统计核心与 SciPy/NumPy 交叉对账（误差 < 1e-4，若环境未安装则跳过外部比对）；
2. 小样本无结 Mann-Whitney U / Wilcoxon 精确 DP p 值、ties、零方差、奇异矩阵与 VIF；
3. UTF-16（含/无 BOM）读取；
4. CSV 脏数据流水线 + 负向篡改拦截（报告篡改 / 缺契约键 / 写操作 SQL / 缺失图表）；
5. --auto 一键端到端仿真：Concrete(1030)-like CSV、Iris(bezdek,150)-like 3 组去重、Wine(178)-like SQLite 只读。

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

import inspect_inputs as ii  # noqa: E402
import render_charts as rc_mod  # noqa: E402
import stats_core as sc  # noqa: E402
from verify_analysis import verify_directory  # noqa: E402


def _assert_close(a: float, b: float, tol: float, label: str) -> None:
    assert abs(a - b) <= tol, f"{label}: got {a}, expected {b} (diff={abs(a-b):.3e}, tol={tol})"


def test_math_distributions() -> None:
    for p in (0.001, 0.025, 0.05, 0.25, 0.5, 0.75, 0.95, 0.975, 0.999):
        _assert_close(sc.norm_cdf(sc.norm_ppf(p)), p, 1e-11, f"norm roundtrip p={p}")
    _assert_close(sc.norm_ppf(0.975), 1.9599639845, 1e-7, "norm_ppf 0.975")
    _assert_close(sc.t_ppf(0.975, 10.0), 2.22813885, 1e-5, "t_ppf df=10")
    _assert_close(sc.chi2_ppf(0.95, 1.0), 3.84145882, 1e-4, "chi2_ppf df=1")
    _assert_close(sc.f_ppf(0.95, 2.0, 27.0), 3.3541308, 1e-4, "f_ppf(2,27)")

    assert sc.shapiro_wilk([1.0, 1.0, 1.0, 1.0])["status"] == "zero_variance"
    assert sc.shapiro_wilk([1.0, 2.0])["status"] == "insufficient_n"
    assert sc.shapiro_wilk([1.0, 2.0, 3.0])["status"] == "ok"

    # 奇异设计矩阵（完全共线）与 VIF
    xs = [float(i) for i in range(1, 21)]
    x_collinear = [[x, 2.0 * x] for x in xs]
    y_collinear = [3.0 * x + 1.0 for x in xs]
    ols_sing = sc.ols_regression(x_collinear, y_collinear, ["x1", "x2"])
    assert ols_sing["status"] == "singular_design_matrix"

    rng = random.Random(42)
    x_multi = [[x, x + rng.gauss(0, 0.1), rng.gauss(5, 2)] for x in xs]
    y_multi = [1.5 * r[0] + 0.8 * r[2] + rng.gauss(0, 0.5) for r in x_multi]
    ols_m = sc.ols_regression(x_multi, y_multi, ["a", "a_near", "c"])
    assert ols_m["status"] == "ok"
    assert ols_m["vif"]["a"]["vif"] > 10.0, f"expected high VIF: {ols_m['vif']}"
    assert ols_m["vif"]["c"]["vif"] < 5.0

    # 多重比较校正单调性
    raw_ps = [0.001, 0.02, 0.04, 0.25]
    for m in ("bonferroni", "holm", "bh"):
        adj = sc.adjust_pvalues(raw_ps, method=m)
        assert all(a >= r - 1e-12 and a <= 1.0 for a, r in zip(adj, raw_ps))

    # 确定性 Bootstrap 复现性
    data = [rng.gauss(10.0, 2.0) for _ in range(30)]
    ci1 = sc.bootstrap_ci(data, sc.mean_val, n_boot=600, seed=99)
    ci2 = sc.bootstrap_ci(data, sc.mean_val, n_boot=600, seed=99)
    assert ci1 == ci2 and ci1[0] < sc.mean_val(data) < ci1[1]

    # 2x2 Fisher exact 经典茶杯检验
    _assert_close(sc.fisher_exact_2x2(3, 1, 1, 3)["p_value"], 0.4857142857, 1e-6, "fisher tea 3,1,1,3")
    _assert_close(sc.fisher_exact_2x2(4, 0, 0, 4)["p_value"], 0.0285714286, 1e-6, "fisher tea 4,0,0,4")


def test_scipy_numpy_crosscheck() -> None:
    try:
        import numpy as np
        from scipy import stats as sp
    except ImportError:
        print("[SKIP] numpy/scipy not installed; skipping external cross-check")
        return

    rng = random.Random(2026)
    tol = 1e-4

    # 1. Shapiro-Wilk（正态、指数、含结值）
    for label, arr in (
        ("sw_norm_10", [rng.gauss(5, 2) for _ in range(10)]),
        ("sw_norm_60", [rng.gauss(5, 2) for _ in range(60)]),
        ("sw_exp_25", [rng.expovariate(0.4) for _ in range(25)]),
        ("sw_ties_20", [1, 1, 2, 2, 2, 3, 4, 4, 5, 5, 6, 7, 7, 7, 8, 9, 9, 10, 10, 11]),
    ):
        r_sc = sc.shapiro_wilk(arr)
        r_sp = sp.shapiro(arr)
        _assert_close(r_sc["W"], float(r_sp.statistic), tol, f"{label} W")
        _assert_close(r_sc["p_value"], float(r_sp.pvalue), tol, f"{label} p")

    # 2. Brown-Forsythe / Welch t / One-way ANOVA
    g1 = [rng.gauss(10, 1.4) for _ in range(22)]
    g2 = [rng.gauss(12.2, 2.8) for _ in range(26)]
    g3 = [rng.gauss(11.1, 1.1) for _ in range(19)]
    bf_sc = sc.levene_test([g1, g2, g3], center="median")
    bf_sp = sp.levene(g1, g2, g3, center="median")
    _assert_close(bf_sc["statistic"], float(bf_sp.statistic), tol, "BF F")
    _assert_close(bf_sc["p_value"], float(bf_sp.pvalue), tol, "BF p")

    wt_sc = sc.two_sample_t_test(g1, g2, equal_var=False)
    wt_sp = sp.ttest_ind(g1, g2, equal_var=False)
    _assert_close(wt_sc["statistic"], float(wt_sp.statistic), tol, "Welch t")
    _assert_close(wt_sc["p_value"], float(wt_sp.pvalue), tol, "Welch p")

    an_sc = sc.one_way_anova([g1, g2, g3])
    an_sp = sp.f_oneway(g1, g2, g3)
    _assert_close(an_sc["statistic"], float(an_sp.statistic), tol, "ANOVA F")
    _assert_close(an_sc["p_value"], float(an_sp.pvalue), tol, "ANOVA p")

    # 3. Mann-Whitney U（小样本无结精确 DP + 含结渐近）
    s1 = [1.2, 2.3, 3.1, 4.0, 5.2, 6.0]
    s2 = [4.9, 6.1, 7.2, 8.5, 9.0, 10.1]
    mw_ex_sc = sc.mann_whitney_u(s1, s2)
    mw_ex_sp = sp.mannwhitneyu(s1, s2, alternative="two-sided", method="exact")
    assert mw_ex_sc["p_method"] == "exact_dp_no_ties"
    _assert_close(mw_ex_sc["U1"], float(mw_ex_sp.statistic), tol, "MWU exact U")
    _assert_close(mw_ex_sc["p_value"], float(mw_ex_sp.pvalue), tol, "MWU exact p")

    t1 = [1.0, 2.0, 2.0, 3.0, 5.0, 5.0, 6.0, 8.0, 9.0, 10.0, 10.0, 11.0]
    t2 = [2.0, 3.0, 4.0, 4.0, 4.0, 6.0, 7.0, 8.0, 12.0, 13.0, 14.0, 15.0]
    mw_t_sc = sc.mann_whitney_u(t1, t2)
    mw_t_sp = sp.mannwhitneyu(t1, t2, alternative="two-sided", method="asymptotic")
    _assert_close(mw_t_sc["U1"], float(mw_t_sp.statistic), tol, "MWU tied U")
    _assert_close(mw_t_sc["p_value"], float(mw_t_sp.pvalue), tol, "MWU tied p")

    # 4. Kruskal-Wallis（含结）
    kw_sc = sc.kruskal_wallis([t1, t2, [3.0, 3.0, 5.0, 6.0, 9.0, 10.0, 11.0, 11.0]])
    kw_sp = sp.kruskal(t1, t2, [3.0, 3.0, 5.0, 6.0, 9.0, 10.0, 11.0, 11.0])
    _assert_close(kw_sc["statistic"], float(kw_sp.statistic), tol, "KW H")
    _assert_close(kw_sc["p_value"], float(kw_sp.pvalue), tol, "KW p")

    # 5. Wilcoxon signed-rank（小样本无结精确 DP + 含零差值渐近）
    xa = [10.1, 12.3, 11.7, 15.2, 14.8, 13.5, 16.9, 12.0]
    xb = [9.2, 10.4, 11.9, 12.1, 12.0, 11.2, 13.4, 10.5]
    wx_ex_sc = sc.wilcoxon_signed_rank(xa, xb)
    wx_ex_sp = sp.wilcoxon(xa, xb, method="exact")
    assert wx_ex_sc["p_method"] == "exact_dp_no_ties"
    _assert_close(wx_ex_sc["p_value"], float(wx_ex_sp.pvalue), tol, "Wilcoxon exact p")

    wa = [10, 12, 11, 15, 14, 13, 16, 12, 18, 19, 20, 15, 17, 14]
    wb = [10, 10, 9.5, 12, 12, 11, 13, 10.5, 14, 16, 17, 13, 14, 12]
    wx_t_sc = sc.wilcoxon_signed_rank(wa, wb)
    wx_t_sp = sp.wilcoxon(wa, wb, zero_method="wilcox", method="approx", correction=True)
    _assert_close(wx_t_sc["p_value"], float(wx_t_sp.pvalue), tol, "Wilcoxon tied p")

    # 6. OLS 与 NumPy lstsq + R² + 效应量
    x_rows = [[float(i), rng.gauss(0, 3)] for i in range(1, 31)]
    y_vals = [2.5 + 1.4 * r[0] - 0.7 * r[1] + rng.gauss(0, 0.8) for r in x_rows]
    ols_sc = sc.ols_regression(x_rows, y_vals, ["x1", "x2"])
    X_np = np.column_stack([np.ones(len(x_rows)), np.array(x_rows)])
    beta_np, *_ = np.linalg.lstsq(X_np, np.array(y_vals), rcond=None)
    for j in range(3):
        _assert_close(ols_sc["coefficients"][j]["estimate"], float(beta_np[j]), tol, f"OLS beta[{j}]")

    # 7. Fisher exact + Cramer's V
    fe_sc = sc.fisher_exact_2x2(1, 9, 11, 3)
    fe_sp = sp.fisher_exact([[1, 9], [11, 3]])
    _assert_close(fe_sc["p_value"], float(fe_sp.pvalue), tol, "Fisher exact p")

    # 8. 效应量核验：Cliff's delta / Hedges' g / eta^2 / omega^2 / epsilon^2
    # Hedges' g 对照公式
    n1, n2 = len(g1), len(g2)
    sp_sd = math.sqrt(((n1 - 1) * np.var(g1, ddof=1) + (n2 - 1) * np.var(g2, ddof=1)) / (n1 + n2 - 2))
    d_ref = (np.mean(g1) - np.mean(g2)) / sp_sd
    j_ref = 1.0 - 3.0 / (4.0 * (n1 + n2 - 2) - 1.0)
    _assert_close(wt_sc["effect_size"]["value"], float(d_ref * j_ref), tol, "Hedges' g")
    assert -1.0 <= mw_ex_sc["effect_size"]["value"] <= 1.0
    assert 0.0 <= an_sc["effect_size"]["eta_squared"] <= 1.0
    assert 0.0 <= an_sc["effect_size"]["omega_squared"] <= an_sc["effect_size"]["eta_squared"] + 1e-12
    assert 0.0 <= kw_sc["effect_size"]["value"] <= 1.0

    # 9. Pearson / Spearman
    px = [r[0] for r in x_rows]
    py = y_vals
    pr_sc = sc.correlation_pearson(px, py)
    pr_sp = sp.pearsonr(px, py)
    _assert_close(pr_sc["r"], float(pr_sp.statistic), tol, "Pearson r")
    _assert_close(pr_sc["p_value"], float(pr_sp.pvalue), tol, "Pearson p")
    sr_sc = sc.correlation_spearman(px, py)
    sr_sp = sp.spearmanr(px, py)
    _assert_close(sr_sc["rho"], float(sr_sp.statistic), tol, "Spearman rho")
    _assert_close(sr_sc["p_value"], float(sr_sp.pvalue), tol, "Spearman p")
    print("[PASS] SciPy/NumPy cross-check (all diffs < 1e-4)")


def test_utf16_and_negative_tampering() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # UTF-16LE with BOM & without BOM
        sample_txt = "id,grp,val\n1,A,10.5\n2,B,12.3\n"
        p_bom = tmp / "u16_bom.csv"
        p_bom.write_bytes(sample_txt.encode("utf-16"))
        enc1, has_bom, txt1 = ii.detect_encoding(p_bom)
        assert enc1 == "utf-16" and has_bom and "10.5" in txt1

        p_nobom = tmp / "u16_le_nobom.csv"
        p_nobom.write_bytes(sample_txt.encode("utf-16-le"))
        enc2, _, txt2 = ii.detect_encoding(p_nobom)
        assert enc2 == "utf-16-le" and "12.3" in txt2

        # CSV 脏数据流水线 + 负向篡改拦截
        in_dir = tmp / "in"
        out_dir = tmp / "out"
        work_dir = tmp / "work"
        in_dir.mkdir()
        csv_path = in_dir / "dirty.csv"
        rows = [
            ["sample_id", "group", "value_mg_L", "predictor", "outcome_flag"],
            ["S01", "Control", "10.2", "1.0", "neg"],
            ["S02", "Control", "0", "0.5", "neg"],
            ["S03", "Control", "NA", "1.1", "neg"],
            ["S04", "Control", "-999", "1.3", "neg"],
            ["S04", "Control", "-999", "1.3", "neg"],
            ["S05", "TreatA", "<0.5", "2.8", "pos"],
            ["S06", "TreatA", "15.1", "3.0", "pos"],
            ["S07", "TreatA", "15.4", "3.1", "pos"],
            ["S08", "TreatA", "95.0", "3.2", "pos"],
            ["S09", "TreatB", "20.1", "4.5", "pos"],
            ["S10", "TreatB", "20.5", "4.8", "pos"],
            ["S11", "TreatB", "19.9", "4.6", "pos"],
            ["S12", "TreatB", "20.2", "4.7", "pos"],
            ["S13", "TreatB", "21.0", "4.9", "pos"],
            ["S13", "TreatB", "22.5", "5.0", "pos"],
        ]
        with csv_path.open("w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows(rows)
        case_json = in_dir / "case.json"
        case_json.write_text(json.dumps({
            "case_id": "SYNTH-DIRTY-001",
            "output_contract": {"required_fields": ["case_id", "status", "summary", "results", "sources", "uncertainty", "change_records"]},
        }), encoding="utf-8")

        subprocess.run(
            [sys.executable, "-B", str(SCRIPT_DIR / "analyze_pipeline.py"), "--auto", "--input-dir", str(in_dir), "--out-dir", str(out_dir), "--work-dir", str(work_dir)],
            check=True,
        )
        ver_ok = verify_directory(out_dir, case_json, out_dir / "result.json")
        assert ver_ok["overall_passed"], f"auto dirty verify failed: {ver_ok}"
        audit = json.loads((out_dir / "cleaning_audit.json").read_text(encoding="utf-8"))
        assert audit["row_conservation"]["n_exact_duplicates_removed"] == 1
        assert audit["row_conservation"]["n_pk_conflict_quarantined"] == 2
        assert audit["columns"]["value_mg_L"]["n_true_zero_preserved"] == 1
        assert audit["columns"]["value_mg_L"]["n_censored_preserved"] == 1

        # 负向 1：篡改报告行数
        rep = (out_dir / "analysis_report.md").read_text(encoding="utf-8")
        (out_dir / "analysis_report.md").write_text(rep.replace("原始记录数：**15**", "原始记录数：**99**"), encoding="utf-8")
        assert not verify_directory(out_dir, case_json, out_dir / "result.json")["overall_passed"]
        (out_dir / "analysis_report.md").write_text(rep, encoding="utf-8")

        # 负向 2：删契约键
        res_obj = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
        bad_res = dict(res_obj); bad_res.pop("results")
        (out_dir / "result.json").write_text(json.dumps(bad_res), encoding="utf-8")
        assert not verify_directory(out_dir, case_json, out_dir / "result.json")["overall_passed"]
        (out_dir / "result.json").write_text(json.dumps(res_obj), encoding="utf-8")

        # 负向 3：写操作 SQL
        orig_sql = (out_dir / "sql_query_log.json").read_text(encoding="utf-8")
        (out_dir / "sql_query_log.json").write_text(json.dumps([{"sql": "DELETE FROM t", "mode": "read_only"}]), encoding="utf-8")
        assert not verify_directory(out_dir, case_json, out_dir / "result.json")["overall_passed"]
        (out_dir / "sql_query_log.json").write_text(orig_sql, encoding="utf-8")

        # 负向 4：删除登记的图表文件
        crec = json.loads((out_dir / "chart_recommendations.json").read_text(encoding="utf-8"))
        first_svg = next(iter(crec["charts"][0]["files"].values()))
        (out_dir / first_svg).unlink()
        assert not verify_directory(out_dir, case_json, out_dir / "result.json")["overall_passed"]


def test_uci_style_auto_simulations() -> None:
    """UCI Concrete(1030)-like, Iris(bezdek,150)-like, Wine(178)-like 合成 --auto 仿真。"""
    rng = random.Random(202612)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # 1. Concrete-like (1030 行, 连续特征回归 + VIF + 相关热图)
        c_in, c_out, c_work = tmp / "concrete_in", tmp / "concrete_out", tmp / "concrete_work"
        c_in.mkdir()
        (c_in / "case.json").write_text(json.dumps({"case_id": "SIM-CONCRETE-1030", "output_contract": {"required_fields": ["case_id", "status", "summary", "results", "sources", "uncertainty", "change_records"]}}), encoding="utf-8")
        with (c_in / "concrete_synth.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["cement", "water", "age", "strength"])
            for _ in range(1030):
                cem = rng.uniform(150, 500)
                wat = rng.uniform(120, 240)
                age = rng.choice([7, 14, 28, 56, 90])
                strg = 0.08 * cem - 0.12 * wat + 0.15 * age + 20.0 + rng.gauss(0, 5.0)
                w.writerow([round(cem, 2), round(wat, 2), age, round(strg, 2)])
        subprocess.run([sys.executable, "-B", str(SCRIPT_DIR / "analyze_pipeline.py"), "--auto", "--input-dir", str(c_in), "--out-dir", str(c_out), "--work-dir", str(c_work)], check=True)
        assert verify_directory(c_out, c_in / "case.json", c_out / "result.json")["overall_passed"]
        assert (c_out / "charts" / "corr_matrix_heatmap.svg").exists()
        assert (c_out / "charts" / "corr_primary_scatter_resid.svg").exists()

        # 2. Iris(bezdek)-like (150 行, 3 组 + 2 条重复 + 强制 Holm 校正)
        i_in, i_out, i_work = tmp / "iris_in", tmp / "iris_out", tmp / "iris_work"
        i_in.mkdir()
        (i_in / "case.json").write_text(json.dumps({"case_id": "SIM-IRIS-150", "output_contract": {"required_fields": ["case_id", "status", "summary", "results", "sources", "uncertainty", "change_records"]}}), encoding="utf-8")
        with (i_in / "iris_synth.csv").open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(["sepal_length", "petal_length", "species"])
            rows_i = []
            for sp_name, mu_s, mu_p in (("setosa", 5.0, 1.5), ("versicolor", 5.9, 4.3), ("virginica", 6.6, 5.5)):
                for _ in range(50):
                    rows_i.append([round(rng.gauss(mu_s, 0.35), 2), round(rng.gauss(mu_p, 0.4), 2), sp_name])
            rows_i[10] = rows_i[9]
            rows_i[20] = rows_i[19]
            w.writerows(rows_i)
        subprocess.run([sys.executable, "-B", str(SCRIPT_DIR / "analyze_pipeline.py"), "--auto", "--input-dir", str(i_in), "--out-dir", str(i_out), "--work-dir", str(i_work)], check=True)
        assert verify_directory(i_out, i_in / "case.json", i_out / "result.json")["overall_passed"]
        i_audit = json.loads((i_out / "cleaning_audit.json").read_text(encoding="utf-8"))
        assert i_audit["row_conservation"]["n_exact_duplicates_removed"] == 2
        i_res = json.loads((i_out / "analysis_results.json").read_text(encoding="utf-8"))
        grp_a = [a for a in i_res["analyses"] if a["type"] == "group_comparison"][0]
        assert len(grp_a["result"]["pairwise_posthoc"]) == 3
        i_rep = (i_out / "analysis_report.md").read_text(encoding="utf-8")
        assert "统计显著 vs 实际意义" in i_rep and "UNKNOWN_NEEDS_CONFIRMATION" in i_rep and "敏感性对照" in i_rep

        # 3. Wine-like (178 行, SQLite 只读 + 整数 class 1/2/3 + NULL + 离群)
        w_in, w_out, w_work = tmp / "wine_in", tmp / "wine_out", tmp / "wine_work"
        w_in.mkdir()
        (w_in / "case.json").write_text(json.dumps({"case_id": "SIM-WINE-178-SQL", "output_contract": {"required_fields": ["case_id", "status", "summary", "results", "sources", "uncertainty", "change_records"]}}), encoding="utf-8")
        db_p = w_in / "wine_synth.sqlite"
        conn = sqlite3.connect(db_p)
        conn.execute("CREATE TABLE wine (class INT, alcohol REAL, flavanoids REAL, color_intensity REAL)")
        w_rows = []
        for cls, n_cls, alc_mu, fl_mu in ((1, 59, 13.7, 3.0), (2, 71, 12.3, 2.1), (3, 48, 13.1, 0.8)):
            for k in range(n_cls):
                alc = None if (cls == 2 and k == 0) else round(rng.gauss(alc_mu, 0.5), 2)
                if cls == 1 and k == 0:
                    alc = 21.5
                w_rows.append((cls, alc, round(rng.gauss(fl_mu, 0.4), 2), round(rng.uniform(2.0, 10.0), 2)))
        conn.executemany("INSERT INTO wine VALUES (?, ?, ?, ?)", w_rows)
        conn.commit()
        conn.close()
        subprocess.run([sys.executable, "-B", str(SCRIPT_DIR / "analyze_pipeline.py"), "--auto", "--input-dir", str(w_in), "--out-dir", str(w_out), "--work-dir", str(w_work)], check=True)
        assert verify_directory(w_out, w_in / "case.json", w_out / "result.json")["overall_passed"]
        sql_log = json.loads((w_out / "sql_query_log.json").read_text(encoding="utf-8"))
        assert len(sql_log) == 1 and sql_log[0]["mode"] == "read_only" and sql_log[0]["rows_returned"] == 178
        w_res = json.loads((w_out / "result.json").read_text(encoding="utf-8"))
        assert w_res["status"] == "complete" and w_res["case_id"] == "SIM-WINE-178-SQL"


def main() -> int:
    test_math_distributions()
    print("[PASS] math distributions, exact DP small-n note, VIF, collinearity, Bootstrap, Fisher exact")
    test_scipy_numpy_crosscheck()
    test_utf16_and_negative_tampering()
    print("[PASS] UTF-16LE/BOM, --auto dirty CSV, and 4 negative tampering interceptions")
    test_uci_style_auto_simulations()
    print("[PASS] Concrete(1030)-like, Iris(150)-like, Wine(178)-like SQLite --auto simulations")
    print(f"[INFO] chart backend in this environment: {rc_mod.get_chart_backend_info()['backend']}")
    print("ALL V2 SELF-TESTS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
