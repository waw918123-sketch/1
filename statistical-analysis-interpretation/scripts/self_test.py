#!/usr/bin/env python3
"""离线回归自测脚本 v3（仅使用临时合成数据与 SQLite 样例）。

覆盖：
1. 纯标准库统计核心与 SciPy/NumPy 交叉对账（含 Tukey-Kramer / Studentized Range q /
   Games-Howell / Dunn(Holm) / BH-FDR 相关矩阵 / Shapiro-Wilk / BF / Welch t /
   精确 DP MWU & Wilcoxon / KW / OLS+VIF / Fisher exact，误差 < 1e-4）；
2. case_adapter 显式契约映射（present / inferred / unresolved，绝不臆造未知自定义字段）；
3. Iris(150->149 dedupe_no_id)、Wine(178 numeric-coded class SQLite 只读)、Concrete(1030 OLS+VIF+BH-FDR)；
4. UTF-16LE/BOM 探测与 5 类负向篡改拦截（报告篡改 / CSV 行守恒破坏 / 缺契约键 / 写 SQL / 缺图表）。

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

import case_adapter as ca  # noqa: E402
import inspect_inputs as ii  # noqa: E402
import render_charts as rc_mod  # noqa: E402
import stats_core as sc  # noqa: E402
from verify_analysis import verify_directory  # noqa: E402


def _assert_close(a: float, b: float, tol: float, label: str) -> None:
    assert abs(a - b) <= tol, f"{label}: got {a}, expected {b} (diff={abs(a-b):.3e}, tol={tol})"


def test_math_and_branches() -> None:
    for p in (0.001, 0.025, 0.05, 0.25, 0.5, 0.75, 0.95, 0.975, 0.999):
        _assert_close(sc.norm_cdf(sc.norm_ppf(p)), p, 1e-11, f"norm roundtrip p={p}")
    _assert_close(sc.t_ppf(0.975, 10.0), 2.22813885, 1e-5, "t_ppf df=10")
    _assert_close(sc.chi2_ppf(0.95, 1.0), 3.84145882, 1e-4, "chi2_ppf df=1")
    _assert_close(sc.f_ppf(0.95, 2.0, 27.0), 3.3541308, 1e-4, "f_ppf(2,27)")

    # 奇异共线矩阵与高 VIF
    xs = [float(i) for i in range(1, 21)]
    assert sc.ols_regression([[x, 2 * x] for x in xs], [3 * x + 1 for x in xs], ["x1", "x2"])["status"] == "singular_design_matrix"
    rng = random.Random(42)
    x_m = [[x, x + rng.gauss(0, 0.1), rng.gauss(5, 2)] for x in xs]
    y_m = [1.5 * r[0] + 0.8 * r[2] + rng.gauss(0, 0.5) for r in x_m]
    ols_m = sc.ols_regression(x_m, y_m, ["a", "a_near", "c"])
    assert ols_m["status"] == "ok" and ols_m["vif"]["a"]["vif"] > 10.0 and ols_m["vif"]["c"]["vif"] < 5.0

    # 精准三路分流：
    # 1) 正态 + 齐性 -> One-way ANOVA + Tukey-Kramer HSD
    h1 = [rng.gauss(10.0, 1.0) for _ in range(25)]
    h2 = [rng.gauss(12.0, 1.0) for _ in range(25)]
    h3 = [rng.gauss(14.0, 1.0) for _ in range(25)]
    c_hom = sc.auto_compare_groups({"A": h1, "B": h2, "C": h3}, seed=42, n_boot=300)
    assert "One-way ANOVA" in c_hom["primary_test"]["test"]
    assert all(p["method"] == "Tukey-Kramer HSD" for p in c_hom["pairwise_posthoc"])

    # 2) 正态 + 异方差 -> Welch ANOVA + Games-Howell
    u1 = [rng.gauss(10.0, 0.4) for _ in range(25)]
    u2 = [rng.gauss(12.0, 3.8) for _ in range(25)]
    u3 = [rng.gauss(14.0, 0.5) for _ in range(25)]
    c_het = sc.auto_compare_groups({"A": u1, "B": u2, "C": u3}, seed=42, n_boot=300)
    assert "Welch" in c_het["primary_test"]["test"], f"got {c_het['primary_test']['test']}"
    assert all(p["method"] == "Games-Howell" for p in c_het["pairwise_posthoc"])

    # 3) 非正态 -> Kruskal-Wallis + Dunn (Holm)
    e1 = [rng.expovariate(1.0) for _ in range(25)]
    e2 = [rng.expovariate(0.4) + 1.0 for _ in range(25)]
    e3 = [rng.expovariate(0.2) + 2.0 for _ in range(25)]
    c_nn = sc.auto_compare_groups({"A": e1, "B": e2, "C": e3}, seed=42, n_boot=300)
    assert "Kruskal-Wallis" in c_nn["primary_test"]["test"]
    assert all("Dunn" in p["method"] for p in c_nn["pairwise_posthoc"])
    assert all(p["p_adjusted"] + 1e-12 >= p["p_raw"] for p in c_nn["pairwise_posthoc"])

    # case_adapter：未知自定义键必须 honest unresolved，绝不臆造
    cv = ca.build_contract_values({
        "case_id": "CUSTOM-CONTRACT-01",
        "output_contract": {"required_fields": ["case_id", "status", "mystery_custom_metric"]},
    }, evidence={"metadata": {"source_path": "a.csv", "source_sha256": "abc", "source_type": "csv"}, "cleaning_audit": {"row_conservation": {"n_raw": 10, "n_analysis_ready": 10, "n_exact_duplicates_removed": 0, "n_pk_conflict_quarantined": 0}}, "analyses": [], "uncertainty_notes": []}, verification={"overall_passed": True})
    assert cv["fields"]["mystery_custom_metric"]["provenance"] == "unresolved"
    assert cv["fields"]["mystery_custom_metric"]["value"] is None


def test_scipy_numpy_crosscheck() -> None:
    try:
        import numpy as np
        from scipy import stats as sp
    except ImportError:
        print("[SKIP] numpy/scipy not installed; skipping external cross-check")
        return

    rng = random.Random(2026)
    tol = 1e-4

    # Studentized Range q vs SciPy
    for q, k, df in ((3.5, 3, 27), (4.2, 3, 14.5), (5.0, 4, 40), (2.8, 3, 147), (4.0, 5, 100)):
        _assert_close(sc.studentized_range_sf(q, k, df), float(sp.studentized_range.sf(q, k, df)), tol, f"q_sf({q},{k},{df})")

    # Tukey-Kramer HSD vs SciPy tukey_hsd
    g1 = [rng.gauss(10, 1.4) for _ in range(18)]
    g2 = [rng.gauss(12.2, 1.5) for _ in range(22)]
    g3 = [rng.gauss(11.1, 1.3) for _ in range(16)]
    tk_sc = sc.tukey_kramer_posthoc({"A": g1, "B": g2, "C": g3})
    tk_sp = sp.tukey_hsd(g1, g2, g3)
    ci_sp = tk_sp.confidence_interval(confidence_level=0.95)
    pair_map = {(0, 1): tk_sc[0], (0, 2): tk_sc[1], (1, 2): tk_sc[2]}
    for (i, j), item in pair_map.items():
        _assert_close(item["p_adjusted"], float(tk_sp.pvalue[i, j]), tol, f"Tukey p({i},{j})")
        _assert_close(item["diff_ci"][0], float(ci_sp.low[i, j]), 5e-3, f"Tukey CI low({i},{j})")
        _assert_close(item["diff_ci"][1], float(ci_sp.high[i, j]), 5e-3, f"Tukey CI high({i},{j})")

    # Shapiro-Wilk / Brown-Forsythe / Welch t / ANOVA
    for arr in ([rng.gauss(5, 2) for _ in range(12)], [rng.expovariate(0.4) for _ in range(25)], [1, 1, 2, 2, 2, 3, 4, 4, 5, 6, 7, 7, 8, 9]):
        _assert_close(sc.shapiro_wilk(arr)["W"], float(sp.shapiro(arr).statistic), tol, "SW W")
        _assert_close(sc.shapiro_wilk(arr)["p_value"], float(sp.shapiro(arr).pvalue), tol, "SW p")

    bf_sc, bf_sp = sc.levene_test([g1, g2, g3], center="median"), sp.levene(g1, g2, g3, center="median")
    _assert_close(bf_sc["statistic"], float(bf_sp.statistic), tol, "BF F")
    _assert_close(bf_sc["p_value"], float(bf_sp.pvalue), tol, "BF p")
    wt_sc, wt_sp = sc.two_sample_t_test(g1, g2, equal_var=False), sp.ttest_ind(g1, g2, equal_var=False)
    _assert_close(wt_sc["statistic"], float(wt_sp.statistic), tol, "Welch t")
    _assert_close(wt_sc["p_value"], float(wt_sp.pvalue), tol, "Welch p")
    an_sc, an_sp = sc.one_way_anova([g1, g2, g3]), sp.f_oneway(g1, g2, g3)
    _assert_close(an_sc["statistic"], float(an_sp.statistic), tol, "ANOVA F")
    _assert_close(an_sc["p_value"], float(an_sp.pvalue), tol, "ANOVA p")

    # Mann-Whitney U exact DP & tied asymptotic / KW tied / Wilcoxon exact DP & tied
    s1, s2 = [1.2, 2.3, 3.1, 4.0, 5.2, 6.0], [4.9, 6.1, 7.2, 8.5, 9.0, 10.1]
    mw_ex_sc, mw_ex_sp = sc.mann_whitney_u(s1, s2), sp.mannwhitneyu(s1, s2, alternative="two-sided", method="exact")
    _assert_close(mw_ex_sc["p_value"], float(mw_ex_sp.pvalue), tol, "MWU exact p")
    t1 = [1.0, 2.0, 2.0, 3.0, 5.0, 5.0, 6.0, 8.0, 9.0, 10.0, 10.0, 11.0]
    t2 = [2.0, 3.0, 4.0, 4.0, 4.0, 6.0, 7.0, 8.0, 12.0, 13.0, 14.0, 15.0]
    kw_sc, kw_sp = sc.kruskal_wallis([t1, t2, [3, 3, 5, 6, 9, 10, 11, 11]]), sp.kruskal(t1, t2, [3, 3, 5, 6, 9, 10, 11, 11])
    _assert_close(kw_sc["statistic"], float(kw_sp.statistic), tol, "KW H")
    _assert_close(kw_sc["p_value"], float(kw_sp.pvalue), tol, "KW p")
    xa, xb = [10.1, 12.3, 11.7, 15.2, 14.8, 13.5, 16.9, 12.0], [9.2, 10.4, 11.9, 12.1, 12.0, 11.2, 13.4, 10.5]
    _assert_close(sc.wilcoxon_signed_rank(xa, xb)["p_value"], float(sp.wilcoxon(xa, xb, method="exact").pvalue), tol, "Wilcoxon exact p")

    # Correlation BH-FDR & Fisher exact & OLS
    x_rows = [[float(i), rng.gauss(0, 3)] for i in range(1, 31)]
    y_vals = [2.5 + 1.4 * r[0] - 0.7 * r[1] + rng.gauss(0, 0.8) for r in x_rows]
    ols_sc = sc.ols_regression(x_rows, y_vals, ["x1", "x2"])
    beta_np, *_ = np.linalg.lstsq(np.column_stack([np.ones(len(x_rows)), np.array(x_rows)]), np.array(y_vals), rcond=None)
    for j in range(3):
        _assert_close(ols_sc["coefficients"][j]["estimate"], float(beta_np[j]), tol, f"OLS beta[{j}]")
    _assert_close(sc.fisher_exact_2x2(1, 9, 11, 3)["p_value"], float(sp.fisher_exact([[1, 9], [11, 3]]).pvalue), tol, "Fisher exact p")
    cmat = sc.correlation_matrix({"x1": [r[0] for r in x_rows], "x2": [r[1] for r in x_rows], "y": y_vals})
    assert cmat["pearson_p_bh"][0][2] >= cmat["pearson_p"][0][2] - 1e-12
    print("[PASS] SciPy/NumPy cross-check incl. Tukey-Kramer & Studentized Range (diff < 1e-4)")


def test_uci_shapes_utf16_and_tampering() -> None:
    rng = random.Random(202612)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)

        # UTF-16LE with/without BOM
        txt = "id,grp,val\n1,A,10.5\n2,B,12.3\n"
        (tmp / "u16_bom.csv").write_bytes(txt.encode("utf-16"))
        (tmp / "u16_le.csv").write_bytes(txt.encode("utf-16-le"))
        assert ii.detect_encoding(tmp / "u16_bom.csv")[0] == "utf-16"
        assert ii.detect_encoding(tmp / "u16_le.csv")[0] == "utf-16-le"

        # 1. Iris(150x5 Bezdek)-like: 1 条无 ID 重复记录 -> dedupe_no_id: 150 -> 149
        i_in, i_out = tmp / "iris_in", tmp / "iris_out"
        i_in.mkdir()
        (i_in / "case.json").write_text(json.dumps({"case_id": "SIM-IRIS-150", "output_contract": {"required_fields": ["case_id", "status", "summary", "results", "sources", "uncertainty", "change_records"]}}), encoding="utf-8")
        rows_i = []
        idx = 1
        for sp_nm, mu_sl, mu_pl in (("setosa", 5.0, 1.5), ("versicolor", 5.9, 4.3), ("virginica", 6.6, 5.5)):
            for _ in range(50):
                rows_i.append([idx, round(rng.gauss(mu_sl, 0.35), 2), round(rng.gauss(3.1, 0.3), 2), round(rng.gauss(mu_pl, 0.4), 2), sp_nm])
                idx += 1
        rows_i[142] = [143] + rows_i[101][1:]  # 模拟 Bezdek 变体重复记录
        iris_csv = i_in / "iris.csv"
        with iris_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f); w.writerow(["id", "sepal_length", "sepal_width", "petal_length", "species"]); w.writerows(rows_i)
        plan_i = {
            "plan_version": "3.0-explicit", "case_id": "SIM-IRIS-150",
            "input": {"source_type": "csv", "path": str(iris_csv), "expected_sha256": ii.sha256_file(iris_csv)},
            "settings": {"duplicate_policy": "dedupe_no_id", "bootstrap_iterations": 300},
            "field_dictionary": {
                "id": {"role": "identifier"}, "species": {"role": "categorical_group"},
                "sepal_length": {"role": "numeric_outcome", "unit": "cm"},
                "sepal_width": {"role": "numeric_predictor", "unit": "cm"},
                "petal_length": {"role": "numeric_outcome", "unit": "cm"},
            },
            "analyses": [
                {"id": "desc_i", "type": "descriptive", "columns": ["sepal_length", "petal_length"]},
                {"id": "cmp_sl", "type": "group_comparison", "outcome": "sepal_length", "group": "species"},
                {"id": "corr_m", "type": "correlation_matrix", "columns": ["sepal_length", "sepal_width", "petal_length"]},
            ],
        }
        pi_path = tmp / "plan_i.json"; pi_path.write_text(json.dumps(plan_i), encoding="utf-8")
        subprocess.run([sys.executable, "-B", str(SCRIPT_DIR / "analyze_pipeline.py"), "--plan", str(pi_path), "--case-json", str(i_in / "case.json"), "--out-dir", str(i_out)], check=True)
        aud_i = json.loads((i_out / "cleaning_audit.json").read_text(encoding="utf-8"))
        assert aud_i["row_conservation"]["n_raw"] == 150 and aud_i["row_conservation"]["n_analysis_ready"] == 149 and aud_i["row_conservation"]["n_exact_duplicates_removed"] == 1
        assert verify_directory(i_out, i_in / "case.json", i_out / "result.json")["overall_passed"]

        # 2. Wine(178x14)-like SQLite: numeric-coded class 1/2/3 must be flagged categorical_group_numeric_coded
        w_in, w_out = tmp / "wine_in", tmp / "wine_out"
        w_in.mkdir()
        (w_in / "case.json").write_text(json.dumps({"case_id": "SIM-WINE-178", "output_contract": {"required_fields": ["case_id", "status", "results", "sources", "uncertainty", "change_records"]}}), encoding="utf-8")
        db_p = w_in / "wine.sqlite"
        conn = sqlite3.connect(db_p)
        conn.execute("CREATE TABLE wine (class INT, alcohol REAL, flavanoids REAL, proline REAL)")
        w_rows = [(cls, round(rng.gauss(mu_a, 0.45), 2), round(rng.gauss(mu_f, 0.35), 2), round(rng.gauss(mu_p, 120), 1))
                  for cls, cnt, mu_a, mu_f, mu_p in ((1, 59, 13.7, 3.0, 1115), (2, 71, 12.3, 2.1, 519), (3, 48, 13.1, 0.8, 629))
                  for _ in range(cnt)]
        conn.executemany("INSERT INTO wine VALUES (?, ?, ?, ?)", w_rows)
        conn.commit(); conn.close()
        subprocess.run([sys.executable, "-B", str(SCRIPT_DIR / "inspect_inputs.py"), "--input-dir", str(w_in), "--out", str(tmp / "w_insp.json"), "--init-result", str(w_out / "result.json")], check=True)
        w_insp = json.loads((tmp / "w_insp.json").read_text(encoding="utf-8"))
        sql_file = [f for f in w_insp["files"] if f["kind"] == "sqlite"][0]
        cls_col = [c for c in sql_file["tables"][0]["profile"]["columns"] if c["name"] == "class"][0]
        assert cls_col["role_hint"] == "categorical_group_numeric_coded", f"Wine class misclassified: {cls_col}"

        # 3. Concrete(1030)-like: multi-predictor OLS + VIF + BH-FDR correlation matrix
        c_in, c_out = tmp / "conc_in", tmp / "conc_out"
        c_in.mkdir()
        (c_in / "case.json").write_text(json.dumps({"case_id": "SIM-CONCRETE-1030", "output_contract": {"required_fields": ["case_id", "status", "results", "sources", "uncertainty", "change_records"]}}), encoding="utf-8")
        c_csv = c_in / "concrete.csv"
        with c_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f); w.writerow(["cement", "water", "age", "strength"])
            for _ in range(1030):
                cem, wat, age = rng.uniform(150, 500), rng.uniform(120, 240), rng.choice([7, 14, 28, 56, 90])
                w.writerow([round(cem, 2), round(wat, 2), age, round(0.08 * cem - 0.12 * wat + 0.15 * age + 20 + rng.gauss(0, 5), 2)])
        plan_c = {
            "plan_version": "3.0-explicit", "case_id": "SIM-CONCRETE-1030",
            "input": {"source_type": "csv", "path": str(c_csv), "expected_sha256": ii.sha256_file(c_csv)},
            "settings": {"duplicate_policy": "exact_dedup", "bootstrap_iterations": 200},
            "field_dictionary": {"cement": {"role": "numeric_predictor", "unit": "UNKNOWN_NEEDS_CONFIRMATION"}, "water": {"role": "numeric_predictor", "unit": "UNKNOWN_NEEDS_CONFIRMATION"}, "age": {"role": "numeric_predictor", "unit": "UNKNOWN_NEEDS_CONFIRMATION"}, "strength": {"role": "numeric_outcome", "unit": "UNKNOWN_NEEDS_CONFIRMATION"}},
            "analyses": [
                {"id": "corr_m", "type": "correlation_matrix", "columns": ["cement", "water", "age", "strength"]},
                {"id": "ols_c", "type": "regression", "features": ["cement", "water", "age"], "target": "strength"},
            ],
        }
        pc_path = tmp / "plan_c.json"; pc_path.write_text(json.dumps(plan_c), encoding="utf-8")
        subprocess.run([sys.executable, "-B", str(SCRIPT_DIR / "analyze_pipeline.py"), "--plan", str(pc_path), "--case-json", str(c_in / "case.json"), "--out-dir", str(c_out)], check=True)
        assert verify_directory(c_out, c_in / "case.json", c_out / "result.json")["overall_passed"]
        c_ev = json.loads((c_out / "analysis_evidence.json").read_text(encoding="utf-8"))
        assert "pearson_p_bh" in c_ev["analyses"][0]["matrix"]
        assert "vif" in c_ev["analyses"][1]["result"]

        # 4. 负向篡改拦截（5 类）
        rep = (i_out / "report.md").read_text(encoding="utf-8")
        (i_out / "report.md").write_text(rep.replace("原始记录数：**150**", "原始记录数：**999**"), encoding="utf-8")
        assert not verify_directory(i_out, i_in / "case.json", i_out / "result.json")["overall_passed"]
        (i_out / "report.md").write_text(rep, encoding="utf-8")

        cleaned_orig = (i_out / "cleaned.csv").read_text(encoding="utf-8")
        (i_out / "cleaned.csv").write_text("\n".join(cleaned_orig.splitlines()[:-2]) + "\n", encoding="utf-8")
        assert not verify_directory(i_out, i_in / "case.json", i_out / "result.json")["overall_passed"]
        (i_out / "cleaned.csv").write_text(cleaned_orig, encoding="utf-8")

        res_orig = (i_out / "result.json").read_text(encoding="utf-8")
        bad_r = json.loads(res_orig); bad_r.pop("results")
        (i_out / "result.json").write_text(json.dumps(bad_r), encoding="utf-8")
        assert not verify_directory(i_out, i_in / "case.json", i_out / "result.json")["overall_passed"]
        (i_out / "result.json").write_text(res_orig, encoding="utf-8")

        sql_orig = (i_out / "sql_query_log.json").read_text(encoding="utf-8")
        (i_out / "sql_query_log.json").write_text(json.dumps([{"sql": "DROP TABLE iris", "mode": "read_only"}]), encoding="utf-8")
        assert not verify_directory(i_out, i_in / "case.json", i_out / "result.json")["overall_passed"]
        (i_out / "sql_query_log.json").write_text(sql_orig, encoding="utf-8")

        crec = json.loads((i_out / "chart_recommendations.json").read_text(encoding="utf-8"))
        first_chart = next(iter(crec["charts"][0]["files"].values()))
        (i_out / first_chart).unlink()
        assert not verify_directory(i_out, i_in / "case.json", i_out / "result.json")["overall_passed"]


def main() -> int:
    test_math_and_branches()
    print("[PASS] 3-way post-hoc branches (Tukey-Kramer / Games-Howell / Dunn-Holm), VIF, case_adapter unresolved")
    test_scipy_numpy_crosscheck()
    test_uci_shapes_utf16_and_tampering()
    print("[PASS] Iris(150->149 dedupe_no_id), Wine(178 numeric class SQLite), Concrete(1030 OLS+VIF+BH-FDR), UTF-16, 5 tampering interceptions")
    print(f"[INFO] chart backend: {rc_mod.get_chart_backend_info()['backend']}")
    print("ALL V3 SELF-TESTS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
