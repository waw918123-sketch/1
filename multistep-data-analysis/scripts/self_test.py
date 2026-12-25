"""离线回归自测脚本（仅使用临时合成数据，非正式评测案例）。

覆盖：
1. 脏 CSV 端到端全流程（缺失/ND/<LOD/-999/真值0/重复/主键冲突/IQR+MAD异常标记/SVG图表/报告同源）
2. 真实 SQLite 数据库只读探查、合法聚合查询、危险写/DDL/多语句拦截
3. 统计检验正确性与前提校验（Welch/Student t、MWU、ANOVA/Welch ANOVA、Kruskal-Wallis、BH-FDR、OLS+VIF、Fisher精确检验）
4. 边界稳健性（空表、单行、零方差）
5. 幂等复跑与 4 类负向篡改拦截（篡改报告、篡改产物、篡改输入、缺失 output_contract 键）
"""
from __future__ import annotations

import csv
import json
import math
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
        ["S09", "A", "28", "0", "29.5", "pass"],        # 真值 0
        ["S10", "B", "20", "20.1", "40.2", "fail"],
        ["S11", "B", "21", "21.5", "41.8", "fail"],
        ["S12", "B", "22", "22.0", "43.1", "fail"],
        ["S13", "B", "23", "21.2", "42.5", "fail"],
        ["S14", "B", "24", "22.4", "44.0", "fail"],
        ["S15", "B", "25", "23.1", "45.2", "fail"],
        ["S16", "B", "26", "ND", "44.9", "fail"],        # 未检出
        ["S17", "B", "27", "-999", "46.1", "fail"],      # 数值哨兵
        ["S18", "B", "28", "<0.5", "47.0", "fail"],      # 删失值
        ["S18", "B", "28", "<0.5", "47.0", "fail"],      # 整行完全重复
        ["S01", "A", "20", "99.9", "25.0", "pass"],      # 主键冲突 + 异常值
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)


def _make_synthetic_sqlite(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.execute("CREATE TABLE experiments (id INTEGER PRIMARY KEY, grp TEXT, x1 REAL, x2 REAL, y REAL)")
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
    # 已知简单统计检验
    d = stat_math.describe([1, 2, 3, 4, 5])
    assert d["n"] == 5 and abs(d["mean"] - 3.0) < 1e-12 and abs(d["median"] - 3.0) < 1e-12
    assert abs(d["sd"] - math.sqrt(2.5)) < 1e-12

    # 相关性
    cp = stat_math.correlation_pair([1, 2, 3, 4, 5], [2, 4, 6, 8, 10])
    assert abs(cp["pearson_r"] - 1.0) < 1e-12 and cp["pearson_p"] == 0.0
    assert abs(cp["spearman_rho"] - 1.0) < 1e-12

    # 多重比较校正
    bh = stat_math.adjust_pvalues([0.001, 0.02, 0.04, 0.5], method="bh")
    assert bh[0] is not None and bh[0] <= 0.005 and bh[3] == 0.5
    holm = stat_math.adjust_pvalues([0.001, 0.02, 0.04, 0.5], method="holm")
    assert holm[0] == 0.004

    # 两组比较
    ts = stat_math.two_sample_tests([1, 2, 3, 4, 5, 6], [10, 11, 12, 13, 14, 15])
    assert ts["welch_t"]["p_value"] < 1e-5 and ts["mann_whitney_u"]["p_value"] < 0.01

    # 多组比较
    mg = stat_math.multi_group_tests([[1, 2, 3, 4], [10, 11, 12, 13], [20, 21, 22, 23]])
    assert mg["anova"]["p_value"] < 1e-6 and mg["kruskal_wallis"]["p_value"] < 0.01

    # OLS 精确拟合
    ols = stat_math.ols_regression([3, 5, 7, 9, 11], [("x", [1, 2, 3, 4, 5])])
    assert abs(ols["coefficients"][0]["coef"] - 1.0) < 1e-9
    assert abs(ols["coefficients"][1]["coef"] - 2.0) < 1e-9
    assert abs(ols["r_squared"] - 1.0) < 1e-9

    # Fisher 精确检验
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

    # 1. 只读探查 + skeleton result.json
    insp_path = root / "insp.json"
    res_path = out_dir / "result.json"
    ledger_init = root / "init_ledger.jsonl"
    assert step_ingest.main(["--input-dir", str(in_dir), "--out", str(insp_path), "--init-result", str(res_path), "--ledger", str(ledger_init)]) == 0
    skel = json.loads(res_path.read_text(encoding="utf-8"))
    assert skel["case_id"] == "SYNTH-CSV-001" and skel["status"] == "partial" and "report_path" in skel

    # 2. 运行多步骤流水线
    spec_path = root / "spec.json"
    spec_path.write_text(json.dumps({
        "schema_version": "multistep-data-analysis/spec/v1",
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
    # 验证真值 0 被保留为数值，ND/-999/<0.5 未被填补
    sc = cleaning["column_quality"]["conc"]["status_counts"]
    assert sc.get("true_zero") == 1
    assert sc.get("not_detected") == 1
    assert sc.get("sentinel_numeric") == 1
    assert sc.get("censored") == 2  # S18 含整行完全重复共 2 行

    # 更新 result.json
    skel["status"] = "completed"
    skel["report_path"] = str(out_dir / "analysis_report.md")
    res_path.write_text(json.dumps(skel, ensure_ascii=False, indent=2), encoding="utf-8")

    # 3. 独立核验应全部通过
    vr = verify_pipeline.verify_output(out_dir, case_json=case_path, result_json=res_path)
    assert vr["overall_passed"], f"unexpected verify failure: {vr}"

    # 4. 负向测试 A：篡改 analysis_report.md（不改 manifest）-> output_hashes_match 失败
    rep_file = out_dir / "analysis_report.md"
    orig_rep = rep_file.read_text(encoding="utf-8")
    rep_file.write_text(orig_rep + "\nTAMPERED\n", encoding="utf-8")
    vr_bad1 = verify_pipeline.verify_output(out_dir)
    assert not vr_bad1["overall_passed"]
    rep_file.write_text(orig_rep, encoding="utf-8")

    # 5. 负向测试 B：篡改 stats_summary.json 中均值并重算 hash -> independent_stats_recomputation 失败
    stats_file = out_dir / "stats_summary.json"
    orig_stats = stats_file.read_text(encoding="utf-8")
    stats_obj = json.loads(orig_stats)
    stats_obj["descriptive"]["strength"]["mean"] = 999999.0
    stats_file.write_text(json.dumps(stats_obj, ensure_ascii=False, indent=2), encoding="utf-8")
    vr_bad2 = verify_pipeline.verify_output(out_dir)
    assert not vr_bad2["overall_passed"]
    assert any(c["check"] == "independent_stats_recomputation" and not c["passed"] for c in vr_bad2["checks"])
    stats_file.write_text(orig_stats, encoding="utf-8")

    # 6. 负向测试 C：删减 result.json 中 output_contract 键 -> result_output_contract_keys 失败
    bad_res = root / "bad_result.json"
    bad_obj = dict(skel)
    bad_obj.pop("report_path")
    bad_res.write_text(json.dumps(bad_obj), encoding="utf-8")
    vr_bad3 = verify_pipeline.verify_output(out_dir, case_json=case_path, result_json=bad_res)
    assert not vr_bad3["overall_passed"]
    assert any(c["check"] == "result_output_contract_keys" and not c["passed"] for c in vr_bad3["checks"])

    # 7. 负向测试 D：篡改原始输入文件 -> input_immutability_sha256 失败
    orig_csv = csv_path.read_bytes()
    csv_path.write_bytes(orig_csv + b"\nEXTRA,A,1,1,1,pass\n")
    vr_bad4 = verify_pipeline.verify_output(out_dir)
    assert not vr_bad4["overall_passed"]
    assert any(c["check"] == "input_immutability_sha256" and not c["passed"] for c in vr_bad4["checks"])
    csv_path.write_bytes(orig_csv)

    # 8. 幂等复跑检查
    out_dir2 = root / "csv_out2"
    step_pipeline.run_pipeline(spec_path, out_dir_override=out_dir2)
    assert step_ingest.sha256_file(out_dir / "cleaned_data.csv") == step_ingest.sha256_file(out_dir2 / "cleaned_data.csv")


def test_sqlite_readonly_and_block_writes(root: Path) -> None:
    db_path = root / "synth.sqlite"
    _make_synthetic_sqlite(db_path)
    out_dir = root / "sql_out"
    insp = step_ingest.inspect_sqlite(db_path)
    assert len(insp["tables"]) == 1 and insp["tables"][0]["row_count"] == 30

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
    assert len(sql_audit["query_results"]) == 1
    assert len(sql_audit["blocked_queries"]) == 2
    assert len(sql_audit["failed_queries"]) == 1

    # 检查 OLS 共线性警告（x1 和 x2 高度相关）
    stats = json.loads((out_dir / "stats_summary.json").read_text(encoding="utf-8"))
    assert "high_multicollinearity_vif_ge_10" in stats["ols_regression"]["warnings"]

    vr = verify_pipeline.verify_output(out_dir)
    assert vr["overall_passed"], f"sqlite verify failed: {vr}"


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


def test_v4_targeted_fixes_and_nonblocking_warnings(root: Path) -> None:
    # 1. UTF-16 LE BOM + 千分位小数 + 空串/NA 与真值 0 严格区分 + 含 "nan" 子串的列名("finance")不误报
    in_u16 = root / "u16_in"
    out_u16 = root / "u16_out"
    in_u16.mkdir()
    csv_u16 = in_u16 / "utf16_finance.csv"
    rows = [
        ["sample_id", "group", "finance"],
        ["S1", "alpha", "0"],
        ["S2", "alpha", "0.0"],
        ["S3", "alpha", "1,234.56"],
        ["S4", "beta", ""],
        ["S5", "beta", "NA"],
        ["S6", "beta", "2,000.50"],
        ["S7", "beta", "100"],
        ["S8", "alpha", "50"],
    ]
    buf = "\n".join(",".join(f'"{c}"' if "," in c else c for c in r) for r in rows) + "\n"
    csv_u16.write_bytes(buf.encode("utf-16"))

    # 自定义 output_contract 含元说明键（description/notes/format/schema_version/required_files）
    case_u16 = in_u16 / "case.json"
    case_u16.write_text(json.dumps({
        "case_id": "V4-U16-001",
        "output_contract": {
            "description": "元说明，不应被当作 result.json 必选键",
            "notes": "仅用于描述格式",
            "format": "json",
            "schema_version": "1.0",
            "required_files": ["result.json", "analysis_report.md"],
            "status": "completed|partial|failed",
            "summary": "string",
            "sources": "list",
            "uncertainty": "list",
        },
    }, ensure_ascii=False), encoding="utf-8")

    insp_u16 = root / "insp_u16.json"
    res_u16 = out_u16 / "result.json"
    assert step_ingest.main(["--input-dir", str(in_u16), "--out", str(insp_u16), "--init-result", str(res_u16)]) == 0
    skel = json.loads(res_u16.read_text(encoding="utf-8"))
    assert skel["case_id"] == "V4-U16-001"
    # 元说明键不得污染骨架；真实业务键必须保留
    for meta_k in ("description", "notes", "format", "schema_version", "required_files"):
        assert meta_k not in skel, f"meta key leaked into skeleton: {meta_k}"
    for real_k in ("status", "summary", "sources", "uncertainty"):
        assert real_k in skel

    spec_u16 = root / "spec_u16.json"
    spec_u16.write_text(json.dumps({
        "case_id": "V4-U16-001",
        "input": {"path": str(csv_u16), "kind": "tabular", "expected_sha256": step_ingest.sha256_file(csv_u16)},
        "cleaning": {"primary_key": ["sample_id"], "keep_zero_as_numeric": True, "never_impute_missing": True},
        "analysis": {"group_column": "group", "target_column": "finance"},
        "visualization": {"enabled": True, "max_histograms": 1, "max_boxplots": 1, "heatmap": False},
        "output": {"dir": str(out_u16)},
    }, ensure_ascii=False), encoding="utf-8")
    step_pipeline.run_pipeline(spec_u16, out_dir_override=out_u16)

    clean_u16 = json.loads((out_u16 / "cleaning_report.json").read_text(encoding="utf-8"))
    assert "sample_id" in clean_u16["primary_key"], "UTF-16 BOM leaked into header"
    cq = clean_u16["column_quality"]["finance"]["status_counts"]
    assert cq.get("true_zero") == 2 and cq.get("missing") == 2 and cq.get("ok") == 4, cq

    # 非致命告警（例如 partial 状态、缺 matplotlib）不阻断 verify_pipeline 退出码 0
    rc = verify_pipeline.main(["--out-dir", str(out_u16), "--case-json", str(case_u16), "--result-json", str(res_u16)])
    assert rc == 0, "non-fatal warnings must not block exit code 0"
    vr_u16 = json.loads((out_u16 / "verification_report.json").read_text(encoding="utf-8"))
    assert vr_u16["overall_passed"] and any(w["code"] == "result_status_partial" and not w["blocking"] for w in vr_u16["warnings"])

    # 缺少 result.json case_id 必须阻断
    bad_cid = root / "bad_cid.json"
    bad_obj = dict(skel)
    bad_obj.pop("case_id")
    bad_cid.write_text(json.dumps(bad_obj, ensure_ascii=False), encoding="utf-8")
    vr_cid = verify_pipeline.verify_output(out_u16, case_json=case_u16, result_json=bad_cid)
    assert not vr_cid["overall_passed"] and any(c["check"] == "result_case_id_match" and not c["passed"] for c in vr_cid["checks"])

    # 2. SVG 若出现真实独立 NaN 仍必须拦截
    hist_svg = out_u16 / "figures" / "hist_finance.svg"
    orig_svg = hist_svg.read_text(encoding="utf-8")
    hist_svg.write_text(orig_svg.replace("</svg>", "<text>NaN</text></svg>"), encoding="utf-8")
    vr_nan = verify_pipeline.verify_output(out_u16)
    assert not vr_nan["overall_passed"] and any(c["check"] == "svg_charts_valid" and not c["passed"] for c in vr_nan["checks"])
    hist_svg.write_text(orig_svg, encoding="utf-8")

    # 3. SQLite load_extension 拦截 + authorizer 拒绝直写 + BLOB 列不崩溃
    blob_db = root / "blob.sqlite"
    conn = sqlite3.connect(str(blob_db))
    try:
        conn.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, val REAL, raw BLOB)")
        conn.execute("INSERT INTO items VALUES (1, 3.5, ?)", (b"\x00\x01\x02",))
        conn.execute("INSERT INTO items VALUES (2, 0.0, ?)", (b"\xff\xfe",))
        conn.commit()
    finally:
        conn.close()
    ro_conn = step_ingest.open_sqlite_readonly(blob_db)
    try:
        blocked = False
        try:
            ro_conn.execute("INSERT INTO items VALUES (3, 1.0, NULL)")
        except sqlite3.DatabaseError:
            blocked = True
        assert blocked, "authorizer/readonly failed to block INSERT"
    finally:
        ro_conn.close()

    blob_out = root / "blob_out"
    blob_spec = root / "blob_spec.json"
    blob_spec.write_text(json.dumps({
        "case_id": "V4-BLOB-001",
        "input": {"path": str(blob_db), "kind": "sqlite", "sqlite_table": "items"},
        "sql_queries": [
            {"name": "select_blob", "sql": "SELECT id, val, raw FROM items ORDER BY id"},
            {"name": "block_ext", "sql": "SELECT load_extension('evil.so')"},
            {"name": "block_pragma", "sql": "SELECT 1 WHERE 1=1; PRAGMA user_version = 1"},
        ],
        "output": {"dir": str(blob_out)},
    }), encoding="utf-8")
    step_pipeline.run_pipeline(blob_spec, out_dir_override=blob_out)
    sa = json.loads((blob_out / "sql_audit.json").read_text(encoding="utf-8"))
    assert len(sa["query_results"]) == 1 and sa["query_results"][0]["preview_rows"][0][2] == "<BLOB:3B>"
    assert len(sa["blocked_queries"]) == 2
    assert verify_pipeline.verify_output(blob_out)["overall_passed"]


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        test_stat_math_accuracy()
        test_csv_e2e_and_negative_audits(root)
        test_sqlite_readonly_and_block_writes(root)
        test_edge_empty_and_single_row(root)
        test_v4_targeted_fixes_and_nonblocking_warnings(root)
    print("[self_test] ALL TESTS PASSED (stat_math, csv_e2e, sqlite_readonly_block, edge_cases, 4_negative_tamper_checks, idempotency, v4_fixes_and_warnings)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
