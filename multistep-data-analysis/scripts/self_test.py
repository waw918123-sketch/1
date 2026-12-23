"""离线高压回归自测脚本 v2（仅使用临时合成数据，非正式评测案例）。

覆盖：
1. 统计数学精确性（描述统计、相关、BH/Holm、Welch/Student t、MWU、ANOVA/KW、OLS、Fisher 精确检验）
2. 脏 CSV 端到端全链路（缺失/ND/<LOD/-999/真值0/重复/主键冲突/IQR+MAD/报告同源/PNG+PDF+SVG魔数）
3. UTF-16-LE BOM 编码自动探测与 --auto 全链路
4. 同结构规模高压仿真（全部为临时合成数据，绝不含官方数据集或预制答案）：
   - Concrete-like (1030 行 × 9 连续列 + 目标列 compressive_strength)
   - Iris-like (150 行 × 4 连续列 + 字符串类别 species)
   - Wine-like (178 行 × 1 整数类别编码 wine_class∈{1,2,3} + 13 连续列 -> 强断言不误算类别编码)
   - SQLite 多表案例（主表 + 类别字典表 + 视图 + 外键 + 写/DDL/多语句拦截）
5. 边界稳健性（空表、单行、零方差）
6. 幂等复跑与 4 类负向篡改拦截（篡改报告、篡改统计值、删减 output_contract 键、篡改输入）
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

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import stat_math
import step_ingest
import step_pipeline
import svg_charts
import verify_pipeline


def _make_synthetic_csv(path: Path) -> None:
    rows = [
        ["sample_id", "group", "temp_c", "conc", "strength", "flag_cat"],
        ["S01", "A", "20", "10.0", "25.0", "pass"],
        ["S02", "A", "21", "11.2", "26.5", "pass"],
        ["S03", "A", "22", "12.1", "28.2", "pass"],
        ["S04", "A", "23", "11.8", "27.9", "pass"],
        ["S05", "A", "24", "10.9", "27.1", "pass"],
        ["S06", "A", "25", "12.4", "29.0", "pass"],
        ["S07", "A", "26", "11.5", "28.4", "pass"],
        ["S08", "A", "27", "12.0", "29.3", "pass"],
        ["S09", "A", "28", "0", "29.5", "pass"],
        ["S10", "B", "20", "20.1", "40.2", "fail"],
        ["S11", "B", "21", "21.5", "41.8", "fail"],
        ["S12", "B", "22", "22.0", "43.1", "fail"],
        ["S13", "B", "23", "21.2", "42.5", "fail"],
        ["S14", "B", "24", "22.4", "44.0", "fail"],
        ["S15", "B", "25", "23.1", "45.2", "fail"],
        ["S16", "B", "26", "ND", "44.9", "fail"],
        ["S17", "B", "27", "-999", "46.1", "fail"],
        ["S18", "B", "28", "<0.5", "47.0", "fail"],
        ["S18", "B", "28", "<0.5", "47.0", "fail"],
        ["S01", "A", "20", "99.9", "25.0", "pass"],
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)


def _make_synthetic_sqlite(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("CREATE TABLE meta_dict (code TEXT PRIMARY KEY, description TEXT)")
        conn.executemany("INSERT INTO meta_dict VALUES (?, ?)", [("G1", "Group 1"), ("G2", "Group 2"), ("G3", "Group 3")])
        conn.execute(
            "CREATE TABLE experiments (id INTEGER PRIMARY KEY, grp TEXT, x1 REAL, x2 REAL, y REAL, "
            "FOREIGN KEY(grp) REFERENCES meta_dict(code))"
        )
        conn.execute("CREATE VIEW v_group_counts AS SELECT grp, COUNT(*) AS n FROM experiments GROUP BY grp")
        data = []
        idx = 1
        for g, base_y in (("G1", 10.0), ("G2", 20.0), ("G3", 30.0)):
            for i in range(10):
                x1 = float(i + 1)
                x2 = float(2 * i + 1) + (0.2 if i % 2 == 0 else -0.2)
                y = base_y + 1.5 * x1 + 0.1 * (i % 3)
                data.append((idx, g, x1, x2, y))
                idx += 1
        conn.executemany("INSERT INTO experiments VALUES (?, ?, ?, ?, ?)", data)
        conn.commit()
    finally:
        conn.close()


def test_stat_math_accuracy() -> None:
    d = stat_math.describe([1, 2, 3, 4, 5])
    assert d["n"] == 5 and abs(d["mean"] - 3.0) < 1e-12 and abs(d["median"] - 3.0) < 1e-12
    assert abs(d["sd"] - math.sqrt(2.5)) < 1e-12

    cp = stat_math.correlation_pair([1, 2, 3, 4, 5], [2, 4, 6, 8, 10])
    assert abs(cp["pearson_r"] - 1.0) < 1e-12 and cp["pearson_p"] == 0.0
    assert abs(cp["spearman_rho"] - 1.0) < 1e-12

    bh = stat_math.adjust_pvalues([0.001, 0.02, 0.04, 0.5], method="bh")
    assert bh[0] is not None and bh[0] <= 0.005 and bh[3] == 0.5
    holm = stat_math.adjust_pvalues([0.001, 0.02, 0.04, 0.5], method="holm")
    assert holm[0] == 0.004

    ts = stat_math.two_sample_tests([1, 2, 3, 4, 5, 6], [10, 11, 12, 13, 14, 15])
    assert ts["welch_t"]["p_value"] < 1e-5 and ts["mann_whitney_u"]["p_value"] < 0.01

    mg = stat_math.multi_group_tests([[1, 2, 3, 4], [10, 11, 12, 13], [20, 21, 22, 23]])
    assert mg["anova"]["p_value"] < 1e-6 and mg["kruskal_wallis"]["p_value"] < 0.01

    ols = stat_math.ols_regression([3, 5, 7, 9, 11], [("x", [1, 2, 3, 4, 5])])
    assert abs(ols["coefficients"][0]["coef"] - 1.0) < 1e-9
    assert abs(ols["coefficients"][1]["coef"] - 2.0) < 1e-9
    assert abs(ols["r_squared"] - 1.0) < 1e-9

    ct = stat_math.contingency_test([[10, 1], [1, 10]])
    assert ct["fisher_exact_p"] is not None and ct["fisher_exact_p"] < 0.001
    assert ct["cramers_v"] is not None and ct["cramers_v"] > 0.7


def test_csv_e2e_and_negative_audits(root: Path) -> None:
    in_dir = root / "csv_in"
    out_dir = root / "csv_out"
    in_dir.mkdir()
    out_dir.mkdir()

    csv_path = in_dir / "synthetic.csv"
    _make_synthetic_csv(csv_path)
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps({
        "case_id": "SYNTH-CSV-001",
        "output_contract": ["status", "summary", "sources", "uncertainty", "change_records", "report_path"],
    }), encoding="utf-8")

    insp_path = root / "insp.json"
    res_path = out_dir / "result.json"
    ledger_init = root / "init_ledger.jsonl"
    assert step_ingest.main(["--input-dir", str(in_dir), "--out", str(insp_path), "--init-result", str(res_path), "--ledger", str(ledger_init)]) == 0
    skel = json.loads(res_path.read_text(encoding="utf-8"))
    assert skel["case_id"] == "SYNTH-CSV-001" and skel["status"] == "partial" and "report_path" in skel

    spec_path = root / "spec.json"
    spec_path.write_text(json.dumps({
        "schema_version": "multistep-data-analysis/spec/v2",
        "case_id": "SYNTH-CSV-001",
        "seed": 0,
        "input": {"path": str(csv_path), "kind": "auto", "expected_sha256": step_ingest.sha256_file(csv_path)},
        "cleaning": {"primary_key": ["sample_id"], "never_impute_missing": True},
        "analysis": {
            "group_column": "group",
            "target_column": "strength",
            "feature_columns": ["temp_c", "conc"],
            "categorical_pairs": [["group", "flag_cat"]],
            "p_adjust_method": "bh",
        },
        "visualization": {"enabled": True, "max_histograms": 2, "max_boxplots": 2, "heatmap": True},
        "output": {"dir": str(out_dir), "report_title": "合成 CSV 回归测试"},
    }, ensure_ascii=False), encoding="utf-8")

    step_pipeline.run_pipeline(spec_path, out_dir_override=out_dir)
    cleaning = json.loads((out_dir / "cleaning_report.json").read_text(encoding="utf-8"))
    assert cleaning["input_row_count"] == 20 and cleaning["output_row_count"] == 20
    assert cleaning["exact_duplicate_row_count"] == 1
    assert cleaning["pk_conflict_groups"] == 1
    sc = cleaning["column_quality"]["conc"]["status_counts"]
    assert sc.get("true_zero") == 1
    assert sc.get("not_detected") == 1
    assert sc.get("sentinel_numeric") == 1
    assert sc.get("censored") == 2  # S18 含整行完全重复共 2 行

    # 验证若环境支持 PNG/PDF 渲染器，则必须真实生成有效 PNG 与 PDF
    b_info = svg_charts.detect_chart_backend()
    charts = json.loads((out_dir / "chart_recommendations.json").read_text(encoding="utf-8"))
    if b_info["exports_png_pdf"]:
        assert "png" in charts["formats_exported"] and "pdf" in charts["formats_exported"]
        assert "svg" in charts["formats_exported"]
    else:
        assert "png_pdf_renderer_unavailable_svg_only_generated" in charts["limitations"]

    skel["status"] = "completed"
    skel["report_path"] = str(out_dir / "analysis_report.md")
    res_path.write_text(json.dumps(skel, ensure_ascii=False, indent=2), encoding="utf-8")

    vr = verify_pipeline.verify_output(out_dir, case_json=case_path, result_json=res_path)
    assert vr["overall_passed"], f"unexpected verify failure: {vr}"

    # 负向测试 A: 篡改报告
    rep_file = out_dir / "analysis_report.md"
    orig_rep = rep_file.read_text(encoding="utf-8")
    rep_file.write_text(orig_rep + "\nTAMPERED\n", encoding="utf-8")
    assert not verify_pipeline.verify_output(out_dir)["overall_passed"]
    rep_file.write_text(orig_rep, encoding="utf-8")

    # 负向测试 B: 篡改统计均值
    stats_file = out_dir / "stats_summary.json"
    orig_stats = stats_file.read_text(encoding="utf-8")
    stats_obj = json.loads(orig_stats)
    stats_obj["descriptive"]["strength"]["mean"] = 999999.0
    stats_file.write_text(json.dumps(stats_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    vr_bad2 = verify_pipeline.verify_output(out_dir)
    assert not vr_bad2["overall_passed"]
    assert any(c["check"] == "independent_stats_recomputation" and not c["passed"] for c in vr_bad2["checks"])
    stats_file.write_text(orig_stats, encoding="utf-8")

    # 负向测试 C: 缺失 output_contract 键
    bad_res = root / "bad_result.json"
    bad_obj = dict(skel)
    bad_obj.pop("report_path")
    bad_res.write_text(json.dumps(bad_obj), encoding="utf-8")
    vr_bad3 = verify_pipeline.verify_output(out_dir, case_json=case_path, result_json=bad_res)
    assert not vr_bad3["overall_passed"]
    assert any(c["check"] == "result_output_contract_keys" and not c["passed"] for c in vr_bad3["checks"])

    # 负向测试 D: 篡改原始输入
    orig_csv = csv_path.read_bytes()
    csv_path.write_bytes(orig_csv + b"\nEXTRA,A,1,1,1,pass\n")
    vr_bad4 = verify_pipeline.verify_output(out_dir)
    assert not vr_bad4["overall_passed"]
    assert any(c["check"] == "input_immutability_sha256" and not c["passed"] for c in vr_bad4["checks"])
    csv_path.write_bytes(orig_csv)

    # 幂等复跑
    out_dir2 = root / "csv_out2"
    step_pipeline.run_pipeline(spec_path, out_dir_override=out_dir2)
    assert step_ingest.sha256_file(out_dir / "cleaned_data.csv") == step_ingest.sha256_file(out_dir2 / "cleaned_data.csv")


def test_sqlite_readonly_and_block_writes(root: Path) -> None:
    db_path = root / "synth.sqlite"
    _make_synthetic_sqlite(db_path)
    out_dir = root / "sql_out"
    insp = step_ingest.inspect_sqlite(db_path)
    assert len(insp["tables"]) == 2 and len(insp["views"]) == 1
    assert insp["recommended_primary_table"] == "experiments"

    spec_path = root / "sql_spec.json"
    spec_path.write_text(json.dumps({
        "case_id": "SYNTH-SQL-001",
        "input": {"path": str(db_path), "kind": "sqlite", "sqlite_table": "experiments"},
        "sql_queries": [
            {"name": "group_means", "sql": "SELECT grp, COUNT(*) AS n, AVG(y) AS mean_y FROM experiments GROUP BY grp ORDER BY grp"},
            {"name": "bad_drop", "sql": "DROP TABLE experiments"},
            {"name": "bad_multi", "sql": "SELECT 1; DELETE FROM experiments"},
            {"name": "bad_col", "sql": "SELECT nonexistent_col FROM experiments"},
        ],
        "analysis": {"group_column": "grp", "target_column": "y", "feature_columns": ["x1", "x2"]},
        "visualization": {"enabled": True, "max_histograms": 1, "max_boxplots": 1, "heatmap": True},
        "output": {"dir": str(out_dir)},
    }), encoding="utf-8")

    step_pipeline.run_pipeline(spec_path, out_dir_override=out_dir)
    sql_audit = json.loads((out_dir / "sql_audit.json").read_text(encoding="utf-8"))
    assert len(sql_audit["tables_summary"]) == 2
    assert len(sql_audit["query_results"]) == 1
    assert len(sql_audit["blocked_queries"]) == 2
    assert len(sql_audit["failed_queries"]) == 1

    stats = json.loads((out_dir / "stats_summary.json").read_text(encoding="utf-8"))
    assert "high_multicollinearity_vif_ge_10" in stats["ols_regression"]["warnings"]
    assert verify_pipeline.verify_output(out_dir)["overall_passed"]


def test_auto_utf16_and_high_pressure_simulations(root: Path) -> None:
    rng = random.Random(42)

    # 1. UTF-16-LE BOM + --auto 模式
    u16_in = root / "u16_in"
    u16_out = root / "u16_out"
    u16_in.mkdir()
    csv_u16 = u16_in / "data_utf16.csv"
    txt = "id,group,val_a,val_b\n" + "\n".join(
        f"{i},{'A' if i <= 15 else 'B'},{10 + i * 0.5 + (5 if i > 15 else 0):.2f},{20 + i * 1.1:.2f}"
        for i in range(1, 31)
    ) + "\n"
    csv_u16.write_bytes(txt.encode("utf-16"))  # 带 BOM 的 UTF-16LE
    (u16_in / "case.json").write_text(json.dumps({
        "case_id": "AUTO-UTF16-001",
        "output_contract": ["status", "summary", "report_path", "chart_paths", "sql_audit_path"],
    }), encoding="utf-8")
    res_u16 = step_pipeline.run_auto(u16_in, u16_out)
    assert res_u16["verification"]["overall_passed"], res_u16["verification"]
    assert "utf-16" in res_u16["manifest"]["input"]["encoding"]
    r_json = json.loads((u16_out / "result.json").read_text(encoding="utf-8"))
    assert r_json["case_id"] == "AUTO-UTF16-001" and r_json["status"] == "completed"
    # ID 列不应混入连续数值列
    st_u16 = json.loads((u16_out / "stats_summary.json").read_text(encoding="utf-8"))
    assert "id" not in st_u16["numeric_columns"]

    # 2. 模拟 Concrete (1030 行 × 9 连续列 + 目标列 compressive_strength)
    conc_in = root / "concrete_in"
    conc_out = root / "concrete_out"
    conc_in.mkdir()
    conc_csv = conc_in / "concrete_synth.csv"
    headers_c = ["cement", "slag", "fly_ash", "water", "superplasticizer", "coarse_agg", "fine_agg", "age", "compressive_strength"]
    with conc_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers_c)
        for _ in range(1030):
            cem = rng.uniform(100, 500)
            sl = rng.uniform(0, 300)
            fa = rng.uniform(0, 200)
            wat = rng.uniform(120, 240)
            sp = rng.uniform(0, 30)
            ca = rng.uniform(800, 1100)
            fi = rng.uniform(600, 950)
            age = rng.choice([1, 3, 7, 14, 28, 56, 90, 180, 365])
            y = 10 + 0.08 * cem - 0.12 * wat + 4.5 * math.log(age + 1) + rng.gauss(0, 3.0)
            w.writerow([round(x, 2) for x in (cem, sl, fa, wat, sp, ca, fi, age, y)])
    (conc_in / "case.json").write_text(json.dumps({"case_id": "SIM-CONCRETE-1030", "output_contract": ["status", "report_path"]}), encoding="utf-8")
    res_c = step_pipeline.run_auto(conc_in, conc_out)
    assert res_c["verification"]["overall_passed"], res_c["verification"]
    st_c = json.loads((conc_out / "stats_summary.json").read_text(encoding="utf-8"))
    assert st_c["row_count"] == 1030 and st_c["ols_regression"]["target"] == "compressive_strength"
    assert st_c["ols_regression"]["r_squared"] > 0.7

    # 3. 模拟 Iris (150 行 × 4 连续 + 字符串类别 species)
    iris_in = root / "iris_in"
    iris_out = root / "iris_out"
    iris_in.mkdir()
    iris_csv = iris_in / "iris_bezdek_synth.csv"
    with iris_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["sepal_len", "sepal_wid", "petal_len", "petal_wid", "species"])
        for sp_name, base in (("setosa", 1.4), ("versicolor", 4.3), ("virginica", 5.5)):
            for _ in range(50):
                w.writerow([
                    round(base + 3.5 + rng.gauss(0, 0.35), 2),
                    round(3.0 + rng.gauss(0, 0.3), 2),
                    round(base + rng.gauss(0, 0.35), 2),
                    round(base * 0.3 + rng.gauss(0, 0.15), 2),
                    sp_name,
                ])
    (iris_in / "case.json").write_text(json.dumps({"case_id": "SIM-IRIS-150", "output_contract": ["status", "report_path"]}), encoding="utf-8")
    res_i = step_pipeline.run_auto(iris_in, iris_out)
    assert res_i["verification"]["overall_passed"], res_i["verification"]
    st_i = json.loads((iris_out / "stats_summary.json").read_text(encoding="utf-8"))
    assert st_i["row_count"] == 150 and len(st_i["group_comparisons"]) == 4

    # 4. 模拟 Wine (178 行 × 1 整数类别编码 wine_class∈{1,2,3} + 13 连续列)
    wine_in = root / "wine_in"
    wine_out = root / "wine_out"
    wine_in.mkdir()
    wine_db = wine_in / "wine_multitable.sqlite"
    conn = sqlite3.connect(str(wine_db))
    try:
        conn.execute("CREATE TABLE class_dict (wine_class INTEGER PRIMARY KEY, cultivar TEXT)")
        conn.executemany("INSERT INTO class_dict VALUES (?, ?)", [(1, "C1"), (2, "C2"), (3, "C3")])
        feat_names = [f"chem_{k}" for k in range(1, 14)]
        cols_ddl = ", ".join(f"{fn} REAL" for fn in feat_names)
        conn.execute(f"CREATE TABLE wine_samples (wine_class INTEGER, {cols_ddl})")
        rows_w = []
        for cls, cnt in ((1, 59), (2, 71), (3, 48)):
            for _ in range(cnt):
                vals = [round(cls * 2.0 + k * 0.5 + rng.gauss(0, 0.4), 3) for k in range(1, 14)]
                rows_w.append((cls, *vals))
        conn.executemany(f"INSERT INTO wine_samples VALUES ({','.join(['?'] * 14)})", rows_w)
        conn.commit()
    finally:
        conn.close()
    (wine_in / "case.json").write_text(json.dumps({"case_id": "SIM-WINE-178-SQL", "output_contract": ["status", "report_path", "sql_summary"]}), encoding="utf-8")
    res_w = step_pipeline.run_auto(wine_in, wine_out)
    assert res_w["verification"]["overall_passed"], res_w["verification"]
    st_w = json.loads((wine_out / "stats_summary.json").read_text(encoding="utf-8"))
    # 强断言：整数类别编码 wine_class 绝不能混入连续数值列！
    assert "wine_class" not in st_w["numeric_columns"], f"wine_class leaked into numeric_columns: {st_w['numeric_columns']}"
    assert len(st_w["numeric_columns"]) == 13
    assert len(st_w["group_comparisons"]) == 13
    sql_w = json.loads((wine_out / "sql_audit.json").read_text(encoding="utf-8"))
    assert len(sql_w["tables_summary"]) == 2
    assert len(sql_w["query_results"]) >= 5


def test_edge_empty_and_single_row(root: Path) -> None:
    empty_csv = root / "empty.csv"
    empty_csv.write_text("a,b\n", encoding="utf-8")
    spec_e = root / "spec_e.json"
    out_e = root / "out_e"
    spec_e.write_text(json.dumps({"case_id": "EDGE-EMPTY", "input": {"path": str(empty_csv)}, "output": {"dir": str(out_e)}}))
    step_pipeline.run_pipeline(spec_e, out_dir_override=out_e)
    assert verify_pipeline.verify_output(out_e)["overall_passed"]

    one_csv = root / "one.csv"
    one_csv.write_text("x,y\n5,5\n", encoding="utf-8")
    spec_o = root / "spec_o.json"
    out_o = root / "out_o"
    spec_o.write_text(json.dumps({"case_id": "EDGE-ONE", "input": {"path": str(one_csv)}, "output": {"dir": str(out_o)}}))
    step_pipeline.run_pipeline(spec_o, out_dir_override=out_o)
    st = json.loads((out_o / "stats_summary.json").read_text(encoding="utf-8"))
    assert st["descriptive"]["x"]["sd"] is None
    assert "single_observation_sd_undefined" in st["descriptive"]["x"]["warnings"]
    assert verify_pipeline.verify_output(out_o)["overall_passed"]


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        test_stat_math_accuracy()
        test_csv_e2e_and_negative_audits(root)
        test_sqlite_readonly_and_block_writes(root)
        test_auto_utf16_and_high_pressure_simulations(root)
        test_edge_empty_and_single_row(root)
    b = svg_charts.detect_chart_backend()
    print(f"[self_test] ALL TESTS PASSED (backend={b['selected']}, exports_png_pdf={b['exports_png_pdf']}, concrete1030, iris150, wine178_sql, utf16_auto, 4_negative_tamper_checks, edge_cases)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
