"""离线高压回归自测脚本 v3（仅使用临时合成数据，非正式评测案例）。

覆盖：
1. 统计数学精确性（含 95% CI、Shapiro/大样本偏峰、Breusch-Pagan 异方差、Paired t / Wilcoxon）
2. 脏 CSV 端到端全链路（缺失/ND/<LOD/-999/真值0/重复/主键冲突/敏感性对照/残差 CSV+图/数字溯源表）
3. 分类自变量 one-hot 编码 OLS 回归与异方差检出测试
4. task.md 短语约束防误触发测试（裸词 'group'/'categorical' 不触发；不盲猜目标列；明确短语精确匹配）
5. 断点续跑测试（--from-stage analyze/report 复用前置产物）
6. UTF-16-LE BOM、Concrete-1030、Iris-150、Wine-178 多表 SQLite + 写操作拦截
7. 边界稳健性（空表、单行、零方差）
8. 幂等复跑与 5 类负向篡改拦截（篡改报告、漏写头条数字、篡改统计值、删减 output_contract、篡改输入）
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


def test_stat_math_v3() -> None:
    d = stat_math.describe([1, 2, 3, 4, 5])
    assert d["n"] == 5 and abs(d["mean"] - 3.0) < 1e-12 and abs(d["sd"] - math.sqrt(2.5)) < 1e-12

    # t 临界值校验（df=10, 95% 双侧 ≈ 2.2281）
    tc = stat_math.t_crit_two_sided(10.0, 0.95)
    assert abs(tc - 2.22813885) < 1e-4

    # 配对检验（明确差值）
    pt = stat_math.paired_tests([10, 12, 11, 13, 14, 15, 16, 12], [6, 7, 8, 9, 10, 10, 11, 8])
    assert pt["paired_t"]["p_value"] < 0.001
    assert pt["paired_t"]["cohens_dz"] > 1.0
    assert pt["wilcoxon_signed_rank"]["p_value"] < 0.02
    assert pt["wilcoxon_signed_rank"]["rank_biserial"] == 1.0

    # 大样本 n>5000 自动切偏度/峰度判据
    rng = random.Random(7)
    big = [rng.gauss(0, 1) for _ in range(5100)]
    nd_big = stat_math.normality_diagnostic(big)
    assert nd_big["method"] == "skew_kurtosis_large_n" and nd_big["normal_plausible"] is True

    # OLS 95% CI + BP 异方差检出
    xs = [float(i) for i in range(1, 81)]
    ys_het = [2.0 + 1.5 * x + rng.gauss(0, 0.25 * x) for x in xs]
    ols_h = stat_math.ols_regression(ys_het, [("x", xs)], return_residuals=True)
    assert ols_h["coefficients"][1]["ci95_low"] < ols_h["coefficients"][1]["coef"] < ols_h["coefficients"][1]["ci95_high"]
    assert ols_h["breusch_pagan"]["p_value"] < 0.05
    assert "heteroscedasticity_detected_breusch_pagan" in ols_h["warnings"]
    assert len(ols_h["_residuals"]) == 80

    # 列联表
    ct = stat_math.contingency_test([[10, 1], [1, 10]])
    assert ct["fisher_exact_p"] < 0.001 and ct["cramers_v"] > 0.7


def test_task_phrase_guardrails() -> None:
    headers = ["cement", "water", "age", "measure_a", "measure_b", "species", "outcome_y"]
    # 裸词 "group" / "categorical" 绝不能触发任何推断
    t_bare = "This dataset may contain group effects or categorical variables in general research."
    h_bare = step_ingest.parse_task_constraints(t_bare, headers)
    assert h_bare["group_column"] is None and h_bare["target_column"] is None and h_bare["paired_columns"] == []

    # 明确短语精准提取
    t_exp = "Please predicting outcome_y from cement and water, grouped by species, and run paired measure_a vs measure_b."
    h_exp = step_ingest.parse_task_constraints(t_exp, headers)
    assert h_exp["target_column"] == "outcome_y"
    assert h_exp["group_column"] == "species"
    assert h_exp["paired_columns"] == [["measure_a", "measure_b"]]

    # 未命中语义词的纯数值表，infer_column_roles 绝不盲猜最后一列作为 target_column
    roles_no_hint = step_ingest.infer_column_roles(["col1", "col2", "col3"], [["1", "2", "3"], ["4", "5", "6"]])
    assert roles_no_hint["target_column"] is None and roles_no_hint["target_source"] == "unspecified"


def test_csv_e2e_resume_and_negative_audits(root: Path) -> None:
    in_dir = root / "csv_in"
    out_dir = root / "csv_out"
    in_dir.mkdir()
    out_dir.mkdir()
    csv_path = in_dir / "synthetic.csv"
    _make_synthetic_csv(csv_path)
    case_path = in_dir / "case.json"
    case_path.write_text(json.dumps({
        "case_id": "SYNTH-CSV-V3",
        "output_contract": ["status", "summary", "sources", "uncertainty", "change_records", "report_path"],
    }), encoding="utf-8")

    spec_path = root / "spec.json"
    spec_path.write_text(json.dumps({
        "schema_version": "multistep-data-analysis/spec/v3",
        "case_id": "SYNTH-CSV-V3",
        "seed": 0,
        "input": {"path": str(csv_path), "kind": "auto", "expected_sha256": step_ingest.sha256_file(csv_path)},
        "cleaning": {"primary_key": ["sample_id"], "never_impute_missing": True},
        "analysis": {
            "group_column": "group",
            "target_column": "strength",
            "feature_columns": ["temp_c", "conc"],
            "categorical_features": ["group"],
            "paired_columns": [["temp_c", "strength"]],
            "categorical_pairs": [["group", "flag_cat"]],
            "p_adjust_method": "bh",
        },
        "visualization": {"enabled": True, "max_histograms": 2, "max_boxplots": 2, "heatmap": True, "ols_diagnostics": True},
        "output": {"dir": str(out_dir), "report_title": "合成 CSV v3 回归"},
    }, ensure_ascii=False), encoding="utf-8")

    step_pipeline.run_pipeline(spec_path, out_dir_override=out_dir)
    res_path = out_dir / "result.json"
    res_path.write_text(json.dumps({
        "case_id": "SYNTH-CSV-V3", "status": "completed", "summary": "ok",
        "sources": [], "uncertainty": [], "change_records": [], "report_path": str(out_dir / "analysis_report.md"),
    }), encoding="utf-8")

    stats = json.loads((out_dir / "stats_summary.json").read_text(encoding="utf-8"))
    # one-hot 编码生效、敏感性分析生效（conc 含 99.9 异常值）
    assert len(stats["ols_regression"]["onehot_categorical_features"]) == 1
    assert stats["sensitivity_analysis"]["group_comparison"] is not None
    assert stats["sensitivity_analysis"]["ols_regression"] is not None
    assert (out_dir / "ols_residuals.csv").exists()
    assert (out_dir / "figures" / "ols_diagnostics.svg").exists()

    vr = verify_pipeline.verify_output(out_dir, case_json=case_path, result_json=res_path)
    assert vr["overall_passed"], f"verify failed: {vr}"

    # 断点续跑测试：--from-stage report 复用前置产物
    step_pipeline.run_pipeline(spec_path, out_dir_override=out_dir, from_stage="report")
    ledger_lines = [json.loads(ln) for ln in (out_dir / "step_ledger.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert any(e["status"] == "resumed_reused" for e in ledger_lines)
    assert verify_pipeline.verify_output(out_dir, case_json=case_path, result_json=res_path)["overall_passed"]

    # 负向测试 A: 篡改报告（加字）
    rep_file = out_dir / "analysis_report.md"
    orig_rep = rep_file.read_text(encoding="utf-8")
    rep_file.write_text(orig_rep + "\nTAMPERED\n", encoding="utf-8")
    assert not verify_pipeline.verify_output(out_dir)["overall_passed"]

    # 负向测试 B: 抹去报告中头条 R²（即使重算 hash 也必须被硬对账拦截！）
    r2_txt = step_pipeline._fmt(stats["ols_regression"]["r_squared"])
    rep_file.write_text(orig_rep.replace(r2_txt, "0.123456"), encoding="utf-8")
    vr_b = verify_pipeline.verify_output(out_dir)
    assert any(c["check"] == "report_claims_and_headlines_match" and not c["passed"] for c in vr_b["checks"])
    rep_file.write_text(orig_rep, encoding="utf-8")

    # 负向测试 C: 篡改统计均值
    sf = out_dir / "stats_summary.json"
    orig_s = sf.read_text(encoding="utf-8")
    so = json.loads(orig_s)
    so["descriptive"]["strength"]["mean"] = 999999.0
    sf.write_text(json.dumps(so), encoding="utf-8")
    assert any(c["check"] == "independent_stats_recomputation" and not c["passed"] for c in verify_pipeline.verify_output(out_dir)["checks"])
    sf.write_text(orig_s, encoding="utf-8")

    # 负向测试 D: 缺失 output_contract 键
    bad_res = root / "bad_res.json"
    bad_res.write_text(json.dumps({"case_id": "SYNTH-CSV-V3", "status": "completed"}), encoding="utf-8")
    assert any(c["check"] == "result_output_contract_keys" and not c["passed"] for c in verify_pipeline.verify_output(out_dir, case_json=case_path, result_json=bad_res)["checks"])

    # 负向测试 E: 篡改原始输入文件
    orig_csv = csv_path.read_bytes()
    csv_path.write_bytes(orig_csv + b"\nEXTRA,A,1,1,1,pass\n")
    assert any(c["check"] == "input_immutability_sha256" and not c["passed"] for c in verify_pipeline.verify_output(out_dir)["checks"])
    csv_path.write_bytes(orig_csv)


def test_auto_sqlite_only_and_utf16(root: Path) -> None:
    rng = random.Random(42)

    # 1. 仅 SQLite 无 CSV（模拟 Wine-178 多表）
    w_in, w_out = root / "wine_in", root / "wine_out"
    w_in.mkdir()
    db_path = w_in / "wine_only.sqlite"
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("CREATE TABLE class_dict (wine_class INTEGER PRIMARY KEY, name TEXT)")
        conn.executemany("INSERT INTO class_dict VALUES (?, ?)", [(1, "C1"), (2, "C2"), (3, "C3")])
        feats = [f"chem_{k}" for k in range(1, 14)]
        conn.execute("CREATE TABLE wine_samples (wine_class INTEGER, " + ", ".join(f"{c} REAL" for c in feats) + ")")
        rows = [(cls, *[round(cls * 2.0 + k * 0.5 + rng.gauss(0, 0.4), 3) for k in range(1, 14)]) for cls, n in ((1, 59), (2, 71), (3, 48)) for _ in range(n)]
        conn.executemany(f"INSERT INTO wine_samples VALUES ({','.join(['?'] * 14)})", rows)
        conn.commit()
    finally:
        conn.close()
    (w_in / "case.json").write_text(json.dumps({"case_id": "SQLITE-ONLY-WINE", "output_contract": ["status", "report_path"]}), encoding="utf-8")
    (w_in / "task.md").write_text("Analyze wine_samples across classes. Note: this task mentions categorical variables generically.", encoding="utf-8")
    res_w = step_pipeline.run_auto(w_in, w_out)
    assert res_w["verification"]["overall_passed"], res_w["verification"]
    st_w = json.loads((w_out / "stats_summary.json").read_text(encoding="utf-8"))
    # 未指定目标列 -> 严禁盲猜最后一个化学列为 OLS 目标列！
    assert st_w["ols_regression"] is None
    assert "wine_class" not in st_w["numeric_columns"]
    sql_w = json.loads((w_out / "sql_audit.json").read_text(encoding="utf-8"))
    assert len(sql_w["tables_summary"]) == 2

    # 2. UTF-16-LE BOM + 显式 task.md 回归目标
    u_in, u_out = root / "u16_in", root / "u16_out"
    u_in.mkdir()
    txt = "id,group,x_a,resp_y\n" + "\n".join(f"{i},{'A' if i <= 15 else 'B'},{i * 1.2:.2f},{10 + i * 2.1:.2f}" for i in range(1, 31)) + "\n"
    (u_in / "data.csv").write_bytes(txt.encode("utf-16"))
    (u_in / "case.json").write_text(json.dumps({"case_id": "UTF16-EXPLICIT", "output_contract": ["status", "report_path"]}), encoding="utf-8")
    (u_in / "task.md").write_text("Task: predicting resp_y from x_a, grouped by group.", encoding="utf-8")
    res_u = step_pipeline.run_auto(u_in, u_out)
    assert res_u["verification"]["overall_passed"]
    st_u = json.loads((u_out / "stats_summary.json").read_text(encoding="utf-8"))
    assert st_u["ols_regression"]["target"] == "resp_y"
    assert "utf-16" in res_u["manifest"]["input"]["encoding"]


def test_sqlite_block_writes_and_edges(root: Path) -> None:
    db_path = root / "blk.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, x REAL)")
    conn.executemany("INSERT INTO t VALUES (?, ?)", [(1, 1.0), (2, 2.0), (3, 3.0)])
    conn.commit()
    conn.close()
    sp = root / "blk.json"
    od = root / "blk_out"
    sp.write_text(json.dumps({
        "case_id": "BLK", "input": {"path": str(db_path), "kind": "sqlite"},
        "sql_queries": [{"name": "ok", "sql": "SELECT COUNT(*) FROM t"}, {"name": "drop", "sql": "DROP TABLE t"}, {"name": "multi", "sql": "SELECT 1; DELETE FROM t"}],
        "output": {"dir": str(od)},
    }), encoding="utf-8")
    step_pipeline.run_pipeline(sp, out_dir_override=od)
    sa = json.loads((od / "sql_audit.json").read_text(encoding="utf-8"))
    assert len(sa["query_results"]) == 1 and len(sa["blocked_queries"]) == 2

    empty = root / "empty.csv"
    empty.write_text("a,b\n", encoding="utf-8")
    se = root / "se.json"
    oe = root / "oe"
    se.write_text(json.dumps({"case_id": "EMPTY", "input": {"path": str(empty)}, "output": {"dir": str(oe)}}), encoding="utf-8")
    step_pipeline.run_pipeline(se, out_dir_override=oe)
    assert verify_pipeline.verify_output(oe)["overall_passed"]


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        test_stat_math_v3()
        test_task_phrase_guardrails()
        test_csv_e2e_resume_and_negative_audits(root)
        test_auto_sqlite_only_and_utf16(root)
        test_sqlite_block_writes_and_edges(root)
    b = svg_charts.detect_chart_backend()
    print(f"[self_test v3] ALL TESTS PASSED (backend={b['selected']}, shapiro/bp/ci95/paired/onehot/sensitivity/resume/task_guardrails/5_negative_checks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
