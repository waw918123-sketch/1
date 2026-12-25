#!/usr/bin/env python3
"""离线回归自测 v4：统计核心、SciPy 对账、契约元键过滤、WARNING/ERROR 分级与篡改拦截。"""
from __future__ import annotations

import csv
import json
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


def _close(a: float, b: float, tol: float, lbl: str) -> None:
    assert abs(a - b) <= tol, f"{lbl}: got {a}, expected {b} (diff={abs(a-b):.3e})"


def _run_py(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-B", *args], check=check, capture_output=True, text=True, encoding="utf-8")


def test_math_and_contract() -> None:
    for p in (0.001, 0.025, 0.05, 0.25, 0.5, 0.75, 0.95, 0.975, 0.999):
        _close(sc.norm_cdf(sc.norm_ppf(p)), p, 1e-11, f"norm {p}")
    _close(sc.t_ppf(0.975, 10.0), 2.22813885, 1e-5, "t_ppf")
    _close(sc.chi2_ppf(0.95, 1.0), 3.84145882, 1e-4, "chi2_ppf")
    _close(sc.f_ppf(0.95, 2.0, 27.0), 3.3541308, 1e-4, "f_ppf")

    xs = [float(i) for i in range(1, 21)]
    assert sc.ols_regression([[x, 2 * x] for x in xs], [3 * x + 1 for x in xs], ["x1", "x2"])["status"] == "singular_design_matrix"
    rng = random.Random(42)
    x_m = [[x, x + rng.gauss(0, 0.1), rng.gauss(5, 2)] for x in xs]
    ols_m = sc.ols_regression(x_m, [1.5 * r[0] + 0.8 * r[2] + rng.gauss(0, 0.5) for r in x_m], ["a", "a_near", "c"])
    assert ols_m["status"] == "ok" and ols_m["vif"]["a"]["vif"] > 10.0 and ols_m["vif"]["c"]["vif"] < 5.0

    # 三路事后分流
    c_hom = sc.auto_compare_groups({k: [rng.gauss(mu, 1.0) for _ in range(25)] for k, mu in (("A", 10.0), ("B", 12.0), ("C", 14.0))}, seed=42, n_boot=300)
    assert "One-way ANOVA" in c_hom["primary_test"]["test"] and all(p["method"] == "Tukey-Kramer HSD" for p in c_hom["pairwise_posthoc"])
    c_het = sc.auto_compare_groups({k: [rng.gauss(mu, sd) for _ in range(25)] for k, mu, sd in (("A", 10.0, 0.4), ("B", 12.0, 3.8), ("C", 14.0, 0.5))}, seed=42, n_boot=300)
    assert "Welch" in c_het["primary_test"]["test"] and all(p["method"] == "Games-Howell" for p in c_het["pairwise_posthoc"])
    c_nn = sc.auto_compare_groups({"A": [rng.expovariate(1.0) for _ in range(25)], "B": [rng.expovariate(0.4) + 1.0 for _ in range(25)], "C": [rng.expovariate(0.2) + 2.0 for _ in range(25)]}, seed=42, n_boot=300)
    assert "Kruskal-Wallis" in c_nn["primary_test"]["test"] and all("Dunn" in p["method"] and p["p_adjusted"] + 1e-12 >= p["p_raw"] for p in c_nn["pairwise_posthoc"])

    # case_adapter：元说明键过滤 + JSON Schema required/properties + unresolved
    mock_ev = {
        "metadata": {"source_path": "a.csv", "source_sha256": "abc", "source_type": "csv"},
        "cleaning_audit": {"row_conservation": {"n_raw": 10, "n_analysis_ready": 10, "n_exact_duplicates_removed": 0, "n_pk_conflict_quarantined": 0}},
        "analyses": [], "uncertainty_notes": [],
    }
    meta_case = {
        "case_id": "CUSTOM-01",
        "output_contract": {
            "description": "meta", "required_files": ["result.json"], "notes": "ignore", "additionalProperties": False,
            "required": ["case_id", "status", "mystery_key"], "optional_fields": ["opt_note"],
            "properties": {"case_id": {"type": "string"}, "status": {"type": "string"}, "mystery_key": {"type": "number"}, "schema_opt": {"type": "string"}},
        },
    }
    cv = ca.build_contract_values(meta_case, evidence=mock_ev, verification={"overall_passed": True})
    for mk in ("description", "required_files", "notes", "additionalProperties", "required", "optional_fields", "properties"):
        assert mk not in cv["fields"] and mk not in cv["result_payload"]
    assert cv["fields"]["mystery_key"]["provenance"] == "unresolved" and cv["fields"]["mystery_key"]["value"] is None
    assert "opt_note" not in cv["result_payload"] and "schema_opt" not in cv["result_payload"]
    assert cv["fields"]["opt_note"].get("optional") and cv["fields"]["schema_opt"].get("optional")


def test_scipy_crosscheck() -> None:
    try:
        import numpy as np
        from scipy import stats as sp
    except ImportError:
        print("[SKIP] numpy/scipy not installed")
        return
    rng, tol = random.Random(2026), 1e-4
    for q, k, df in ((3.5, 3, 27), (4.2, 3, 14.5), (5.0, 4, 40), (2.8, 3, 147), (4.0, 5, 100)):
        _close(sc.studentized_range_sf(q, k, df), float(sp.studentized_range.sf(q, k, df)), tol, f"q_sf({q},{k},{df})")
    g1, g2, g3 = [rng.gauss(10, 1.4) for _ in range(18)], [rng.gauss(12.2, 1.5) for _ in range(22)], [rng.gauss(11.1, 1.3) for _ in range(16)]
    tk_sc, tk_sp = sc.tukey_kramer_posthoc({"A": g1, "B": g2, "C": g3}), sp.tukey_hsd(g1, g2, g3)
    ci_sp = tk_sp.confidence_interval(confidence_level=0.95)
    for (i, j), it in (((0, 1), tk_sc[0]), ((0, 2), tk_sc[1]), ((1, 2), tk_sc[2])):
        _close(it["p_adjusted"], float(tk_sp.pvalue[i, j]), tol, f"Tukey p({i},{j})")
        _close(it["diff_ci"][0], float(ci_sp.low[i, j]), 5e-3, f"Tukey low({i},{j})")
        _close(it["diff_ci"][1], float(ci_sp.high[i, j]), 5e-3, f"Tukey high({i},{j})")
    for arr in ([rng.gauss(5, 2) for _ in range(12)], [rng.expovariate(0.4) for _ in range(25)], [1, 1, 2, 2, 2, 3, 4, 4, 5, 6, 7, 7, 8, 9]):
        _close(sc.shapiro_wilk(arr)["W"], float(sp.shapiro(arr).statistic), tol, "SW W")
        _close(sc.shapiro_wilk(arr)["p_value"], float(sp.shapiro(arr).pvalue), tol, "SW p")
    for a, b, lbl in (
        (sc.levene_test([g1, g2, g3], center="median"), sp.levene(g1, g2, g3, center="median"), "BF"),
        (sc.two_sample_t_test(g1, g2, equal_var=False), sp.ttest_ind(g1, g2, equal_var=False), "Welch"),
        (sc.one_way_anova([g1, g2, g3]), sp.f_oneway(g1, g2, g3), "ANOVA"),
    ):
        _close(a["statistic"], float(b.statistic), tol, f"{lbl} stat")
        _close(a["p_value"], float(b.pvalue), tol, f"{lbl} p")
    _close(sc.mann_whitney_u([1.2, 2.3, 3.1, 4.0, 5.2, 6.0], [4.9, 6.1, 7.2, 8.5, 9.0, 10.1])["p_value"],
           float(sp.mannwhitneyu([1.2, 2.3, 3.1, 4.0, 5.2, 6.0], [4.9, 6.1, 7.2, 8.5, 9.0, 10.1], alternative="two-sided", method="exact").pvalue), tol, "MWU exact")
    t1, t2, t3 = [1, 2, 2, 3, 5, 5, 6, 8, 9, 10, 10, 11], [2, 3, 4, 4, 4, 6, 7, 8, 12, 13, 14, 15], [3, 3, 5, 6, 9, 10, 11, 11]
    kw_sc, kw_sp = sc.kruskal_wallis([t1, t2, t3]), sp.kruskal(t1, t2, t3)
    _close(kw_sc["statistic"], float(kw_sp.statistic), tol, "KW H"); _close(kw_sc["p_value"], float(kw_sp.pvalue), tol, "KW p")
    xa, xb = [10.1, 12.3, 11.7, 15.2, 14.8, 13.5, 16.9, 12.0], [9.2, 10.4, 11.9, 12.1, 12.0, 11.2, 13.4, 10.5]
    _close(sc.wilcoxon_signed_rank(xa, xb)["p_value"], float(sp.wilcoxon(xa, xb, method="exact").pvalue), tol, "Wilcoxon exact")
    xr = [[float(i), rng.gauss(0, 3)] for i in range(1, 31)]
    yv = [2.5 + 1.4 * r[0] - 0.7 * r[1] + rng.gauss(0, 0.8) for r in xr]
    ols_sc = sc.ols_regression(xr, yv, ["x1", "x2"])
    beta, *_ = np.linalg.lstsq(np.column_stack([np.ones(len(xr)), np.array(xr)]), np.array(yv), rcond=None)
    for j in range(3):
        _close(ols_sc["coefficients"][j]["estimate"], float(beta[j]), tol, f"OLS beta[{j}]")
    _close(sc.fisher_exact_2x2(1, 9, 11, 3)["p_value"], float(sp.fisher_exact([[1, 9], [11, 3]]).pvalue), tol, "Fisher exact")
    cmat = sc.correlation_matrix({"x1": [r[0] for r in xr], "x2": [r[1] for r in xr], "y": yv})
    assert cmat["pearson_p_bh"][0][2] >= cmat["pearson_p"][0][2] - 1e-12
    print("[PASS] SciPy/NumPy cross-check (diff < 1e-4)")


def test_e2e_warnings_and_errors() -> None:
    rng, pipe, ver = random.Random(202612), str(SCRIPT_DIR / "analyze_pipeline.py"), str(SCRIPT_DIR / "verify_analysis.py")
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # UTF-16LE BOM / no-BOM
        (tmp / "u16b.csv").write_bytes("id,grp,val\n1,A,10.5\n".encode("utf-16"))
        (tmp / "u16l.csv").write_bytes("id,grp,val\n1,A,10.5\n".encode("utf-16-le"))
        assert ii.detect_encoding(tmp / "u16b.csv")[0] == "utf-16" and ii.detect_encoding(tmp / "u16l.csv")[0] == "utf-16-le"

        # 1. Iris 150->149 + 元说明键/可选键
        i_in, i_out = tmp / "iris_in", tmp / "iris_out"; i_in.mkdir()
        (i_in / "case.json").write_text(json.dumps({
            "case_id": "SIM-IRIS-150",
            "output_contract": {"description": "meta", "required_files": ["result.json"], "notes": "ignore",
                                "required_fields": ["case_id", "status", "summary", "results", "sources", "uncertainty", "change_records"],
                                "optional_fields": ["optional_reviewer_note"]},
        }), encoding="utf-8")
        rows_i, idx = [], 1
        for sp_nm, ms, mp in (("setosa", 5.0, 1.5), ("versicolor", 5.9, 4.3), ("virginica", 6.6, 5.5)):
            for _ in range(50):
                rows_i.append([idx, round(rng.gauss(ms, 0.35), 2), round(rng.gauss(3.1, 0.3), 2), round(rng.gauss(mp, 0.4), 2), sp_nm]); idx += 1
        rows_i[142] = [143] + rows_i[101][1:]
        iris_csv = i_in / "iris.csv"
        with iris_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f); w.writerow(["id", "sepal_length", "sepal_width", "petal_length", "species"]); w.writerows(rows_i)
        pi = tmp / "pi.json"
        pi.write_text(json.dumps({
            "plan_version": "3.0-explicit", "case_id": "SIM-IRIS-150",
            "input": {"source_type": "csv", "path": str(iris_csv), "expected_sha256": ii.sha256_file(iris_csv)},
            "settings": {"duplicate_policy": "dedupe_no_id", "bootstrap_iterations": 300},
            "field_dictionary": {"id": {"role": "identifier"}, "species": {"role": "categorical_group"},
                                 "sepal_length": {"role": "numeric_outcome", "unit": "cm"}, "sepal_width": {"role": "numeric_predictor", "unit": "cm"}, "petal_length": {"role": "numeric_outcome", "unit": "cm"}},
            "analyses": [{"id": "desc_i", "type": "descriptive", "columns": ["sepal_length", "petal_length"]},
                         {"id": "cmp_sl", "type": "group_comparison", "outcome": "sepal_length", "group": "species"},
                         {"id": "corr_m", "type": "correlation_matrix", "columns": ["sepal_length", "sepal_width", "petal_length"]}],
        }), encoding="utf-8")
        _run_py(pipe, "--plan", str(pi), "--case-json", str(i_in / "case.json"), "--out-dir", str(i_out))
        rc_i = json.loads((i_out / "cleaning_audit.json").read_text(encoding="utf-8"))["row_conservation"]
        assert (rc_i["n_raw"], rc_i["n_analysis_ready"], rc_i["n_exact_duplicates_removed"]) == (150, 149, 1)
        bv = verify_directory(i_out, i_in / "case.json", i_out / "result.json")
        r_iris = json.loads((i_out / "result.json").read_text(encoding="utf-8"))
        assert bv["overall_passed"] and "output_contract_optional_or_unresolved" in bv["warnings"]
        assert all(k not in r_iris for k in ("description", "required_files", "notes", "optional_reviewer_note"))

        # 2. 非致命 WARNING 不阻断 exit 0
        rep_orig = (i_out / "report.md").read_text(encoding="utf-8")
        ev_orig = (i_out / "analysis_evidence.json").read_text(encoding="utf-8")
        cr_orig = (i_out / "chart_recommendations.json").read_text(encoding="utf-8")
        mf_orig = (i_out / "run_manifest.json").read_text(encoding="utf-8")
        (i_out / "report.md").write_text(rep_orig.replace("原始记录数：**150**", "原始记录数: 150").replace("### [cmp_sl]", "## [cmp_sl]"), encoding="utf-8")
        wp = _run_py(ver, "--out-dir", str(i_out), "--case-json", str(i_in / "case.json"), "--result-json", str(i_out / "result.json"), check=False)
        assert wp.returncode == 0 and {"report_formatting_minor", "prose_manifest_hash_drift"} <= set(json.loads(wp.stdout)["warnings"])
        (i_out / "report.md").write_text(rep_orig, encoding="utf-8")

        ev_s, cr_s, mf_s = json.loads(ev_orig), json.loads(cr_orig), json.loads(mf_orig)
        ev_s["chart_backend"] = cr_s["chart_backend"] = {"backend": "stdlib_svg_fallback", "formats": ["svg"]}
        (i_out / "analysis_evidence.json").write_text(json.dumps(ev_s), encoding="utf-8")
        (i_out / "chart_recommendations.json").write_text(json.dumps(cr_s), encoding="utf-8")
        for fn in ("analysis_evidence.json", "chart_recommendations.json"):
            mf_s["output_hashes"][fn] = ii.sha256_file(i_out / fn)
        (i_out / "run_manifest.json").write_text(json.dumps(mf_s), encoding="utf-8")
        vs = verify_directory(i_out, i_in / "case.json", i_out / "result.json")
        assert vs["overall_passed"] and "chart_backend_degraded" in vs["warnings"]
        for fn, txt in (("analysis_evidence.json", ev_orig), ("chart_recommendations.json", cr_orig), ("run_manifest.json", mf_orig)):
            (i_out / fn).write_text(txt, encoding="utf-8")

        # 3. Wine SQLite numeric-coded class + Concrete OLS/VIF/BH-FDR
        w_in, w_out = tmp / "wine_in", tmp / "wine_out"; w_in.mkdir()
        (w_in / "case.json").write_text(json.dumps({"case_id": "SIM-WINE-178", "output_contract": {"required_fields": ["case_id", "status", "results"]}}), encoding="utf-8")
        conn = sqlite3.connect(w_in / "wine.sqlite")
        conn.execute("CREATE TABLE wine (class INT, alcohol REAL, flavanoids REAL, proline REAL)")
        conn.executemany("INSERT INTO wine VALUES (?, ?, ?, ?)", [
            (c, round(rng.gauss(ma, 0.45), 2), round(rng.gauss(mf, 0.35), 2), round(rng.gauss(mp, 120), 1))
            for c, n, ma, mf, mp in ((1, 59, 13.7, 3.0, 1115), (2, 71, 12.3, 2.1, 519), (3, 48, 13.1, 0.8, 629)) for _ in range(n)
        ])
        conn.commit(); conn.close()
        _run_py(str(SCRIPT_DIR / "inspect_inputs.py"), "--input-dir", str(w_in), "--out", str(tmp / "w.json"), "--init-result", str(w_out / "result.json"))
        w_cols = [f for f in json.loads((tmp / "w.json").read_text(encoding="utf-8"))["files"] if f["kind"] == "sqlite"][0]["tables"][0]["profile"]["columns"]
        assert [c for c in w_cols if c["name"] == "class"][0]["role_hint"] == "categorical_group_numeric_coded"

        c_in, c_out = tmp / "conc_in", tmp / "conc_out"; c_in.mkdir()
        (c_in / "case.json").write_text(json.dumps({"case_id": "SIM-CONC-1030", "output_contract": {"required_fields": ["case_id", "status", "results"]}}), encoding="utf-8")
        c_csv = c_in / "concrete.csv"
        with c_csv.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f); w.writerow(["cement", "water", "age", "strength"])
            for _ in range(1030):
                cem, wat, age = rng.uniform(150, 500), rng.uniform(120, 240), rng.choice([7, 14, 28, 56, 90])
                w.writerow([round(cem, 2), round(wat, 2), age, round(0.08 * cem - 0.12 * wat + 0.15 * age + 20 + rng.gauss(0, 5), 2)])
        pc = tmp / "pc.json"
        pc.write_text(json.dumps({
            "plan_version": "3.0-explicit", "case_id": "SIM-CONC-1030",
            "input": {"source_type": "csv", "path": str(c_csv), "expected_sha256": ii.sha256_file(c_csv)},
            "settings": {"duplicate_policy": "exact_dedup", "bootstrap_iterations": 200},
            "field_dictionary": {k: {"role": "numeric_outcome" if k == "strength" else "numeric_predictor", "unit": "UNKNOWN_NEEDS_CONFIRMATION"} for k in ("cement", "water", "age", "strength")},
            "analyses": [{"id": "corr_m", "type": "correlation_matrix", "columns": ["cement", "water", "age", "strength"]},
                         {"id": "ols_c", "type": "regression", "features": ["cement", "water", "age"], "target": "strength"}],
        }), encoding="utf-8")
        _run_py(pipe, "--plan", str(pc), "--case-json", str(c_in / "case.json"), "--out-dir", str(c_out))
        assert verify_directory(c_out, c_in / "case.json", c_out / "result.json")["overall_passed"]
        c_ev = json.loads((c_out / "analysis_evidence.json").read_text(encoding="utf-8"))
        assert "pearson_p_bh" in c_ev["analyses"][0]["matrix"] and "vif" in c_ev["analyses"][1]["result"]

        # 4. 致命 ERROR 拦截（8 类）
        def assert_blocked(fn: str, new_txt: str, exp_err: str = "") -> None:
            orig = (i_out / fn).read_text(encoding="utf-8")
            (i_out / fn).write_text(new_txt, encoding="utf-8")
            v = verify_directory(i_out, i_in / "case.json", i_out / "result.json")
            (i_out / fn).write_text(orig, encoding="utf-8")
            assert not v["overall_passed"] and (not exp_err or exp_err in v["errors"]), f"{fn} not blocked ({exp_err}): {v['errors']}"

        assert_blocked("report.md", rep_orig.replace("原始记录数：**150**", "原始记录数：**999**"), "report_matches_json_results")
        cl_orig = (i_out / "cleaned.csv").read_text(encoding="utf-8"); cl_ls = cl_orig.splitlines()
        assert_blocked("cleaned.csv", "\n".join(cl_ls[:-2]) + "\n", "row_conservation")
        assert_blocked("cleaned.csv", "\n".join([cl_ls[0], cl_ls[1].replace(cl_ls[1].split(",")[1], "0.0", 1)] + cl_ls[2:]) + "\n", "true_zero_not_swallowed")
        res_orig = (i_out / "result.json").read_text(encoding="utf-8")
        br1 = json.loads(res_orig); br1.pop("results"); assert_blocked("result.json", json.dumps(br1), "output_contract_completeness")
        br2 = json.loads(res_orig); br2["case_id"] = "WRONG"; assert_blocked("result.json", json.dumps(br2), "output_contract_completeness")
        ev_u = json.loads(ev_orig); ev_u["analyses"][1]["result"]["pairwise_posthoc"][0].update({"mc_method": "none", "significant_after_adjustment": True})
        assert_blocked("analysis_evidence.json", json.dumps(ev_u), "statistical_sanity_bounds")
        assert_blocked("sql_query_log.json", json.dumps([{"sql": "DROP TABLE iris", "mode": "read_only"}]), "sql_queries_read_only")
        (i_out / next(iter(json.loads(cr_orig)["charts"][0]["files"].values()))).unlink()
        assert _run_py(ver, "--out-dir", str(i_out), "--case-json", str(i_in / "case.json"), "--result-json", str(i_out / "result.json"), check=False).returncode == 1


def main() -> int:
    test_math_and_contract()
    print("[PASS] 3-way post-hoc, VIF, case_adapter meta-key filtering & unresolved")
    test_scipy_crosscheck()
    test_e2e_warnings_and_errors()
    print("[PASS] Iris/Wine/Concrete, UTF-16, WARNING exit 0, 8 fatal ERROR interceptions exit 1")
    print(f"[INFO] chart backend: {rc_mod.get_chart_backend_info()['backend']}")
    print("ALL V4 SELF-TESTS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
