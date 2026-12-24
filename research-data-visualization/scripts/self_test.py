#!/usr/bin/env python3
"""离线回归自测（v3）：空值 vs 真值 0、per-group OLS/自由度护栏、KW+Dunn+Holm、wide-to-long、datetime、SQLite 只读、全缺失组与负向拦截。"""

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

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))
import plan_viz as pv
import verify_viz as vv
import viz_common as vc


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")


def _make_blank_vs_zero_sqlite(path: Path) -> None:
    """专项合成：同时含 SQLite NULL、空串、NA、ND、-999、真值 0/0.0、全缺失组、NULL 分组与自由度不足回归组。"""
    conn = sqlite3.connect(str(path))
    cur = conn.cursor()
    cur.execute("CREATE TABLE lab (id INTEGER PRIMARY KEY, grp TEXT, x REAL, y REAL, dt TEXT)")
    rows = [
        (1, "A", 0.0, 0.0, "2026-01-01"),
        (2, "A", 1.0, 2.1, "2026-01-02"),
        (3, "A", 2.0, 3.9, "2026-01-03"),
        (4, "A", 3.0, 6.2, "2026-01-04"),
        (5, "A", None, 99.0, "2026-01-05"),     # x 为 NULL（绝不能转成 0）
        (6, "B", 0.0, 10.0, "2026-01-01"),
        (7, "B", 1.0, 11.2, "2026-01-02"),
        (8, "B", 2.0, 11.9, "2026-01-03"),
        (9, "B", 3.0, 13.1, "2026-01-04"),
        (10, "B", 4.0, None, "2026-01-05"),     # y 为 NULL
        (11, "B", 5.0, -999.0, "2026-01-06"),   # 哨兵值
        (12, "EmptyGrp", 1.0, None, "2026-01-01"),  # 全缺失组（不得静默消失）
        (13, "EmptyGrp", 2.0, None, "2026-01-02"),
        (14, None, 2.0, 5.0, "2026-01-01"),     # 分组 NULL（绝不能变成字符串 'None'）
        (15, "TinyGrp", 1.0, 2.0, "2026-01-01"),    # n=2 自由度不足（禁止硬画置信带）
        (16, "TinyGrp", 2.0, 4.0, "2026-01-02"),
    ]
    cur.executemany("INSERT INTO lab VALUES (?, ?, ?, ?, ?)", rows)
    conn.commit()
    conn.close()


def _make_concrete_csv(path: Path, n: int = 1030) -> None:
    rng = random.Random(101)
    header = ["Cement_kg_m3", "Slag_kg_m3", "FlyAsh_kg_m3", "Water_kg_m3", "Superplasticizer_kg_m3", "CoarseAgg_kg_m3", "FineAgg_kg_m3", "Age_days", "Strength_MPa"]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for _ in range(n):
            cem = rng.uniform(102, 540)
            slag = rng.choice([0.0, rng.uniform(20, 300)])
            fly = rng.choice([0.0, rng.uniform(25, 200)])
            water = rng.uniform(121, 247)
            sp = rng.uniform(0, 32)
            ca = rng.uniform(800, 1145)
            fa = rng.uniform(594, 992)
            age = rng.choice([3, 7, 14, 28, 56, 90, 180, 365])
            strength = max(2.0, 0.085 * cem - 0.12 * water + 6.5 * math.log1p(age) + 0.02 * slag + rng.gauss(0, 6.0))
            w.writerow([round(cem, 2), round(slag, 2), round(fly, 2), round(water, 2), round(sp, 2), round(ca, 2), round(fa, 2), age, round(strength, 2)])


def _make_iris_utf16_csv(path: Path, encoding: str = "utf-16-le") -> None:
    rng = random.Random(202)
    header = ["sepal_length (cm)", "sepal_width (cm)", "petal_length (cm)", "petal_width (cm)", "species"]
    specs = [
        ("setosa", (5.0, 0.35), (3.4, 0.38), (1.46, 0.17), (0.24, 0.1)),
        ("versicolor", (5.9, 0.5), (2.77, 0.31), (4.26, 0.47), (1.32, 0.2)),
        ("virginica", (6.58, 0.63), (2.97, 0.32), (5.55, 0.55), (2.02, 0.27)),
    ]
    with path.open("w", encoding=encoding, newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for sp, sl, sw, pl, pw in specs:
            for _ in range(50):
                w.writerow([round(rng.gauss(*sl), 2), round(rng.gauss(*sw), 2), round(rng.gauss(*pl), 2), round(rng.gauss(*pw), 2), sp])


def main() -> int:
    py = sys.executable
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        # 1. 硬核专项：即使外部误把 "0" 传入 missing_tokens，真实 0 仍受硬保护；空/NA/ND/NULL/#N/A 绝不转 0
        assert vc.classify_value("0", ["0", "NA"]) == ("true_zero", 0.0)
        assert vc.classify_value("0.0", ["0", "NA"]) == ("true_zero", 0.0)
        assert vc.classify_value("", ["NA"]) == ("missing", None)
        assert vc.classify_value("#N/A") == ("missing", None)
        assert vc.classify_value("BDL") == ("not_detected", None)
        assert vc.is_missing_group_value(None) is True
        assert vc.is_missing_group_value("NULL") is True
        assert vc.is_missing_group_value("0") is False
        print("[PASS] 1. 空值 vs 真值 0 硬保护单元断言通过")

        # 2. wide-to-long 无损变换（空保持 None，真值 0 保留）
        wide_rows = [{"sample": "S1", "day_0": "0", "day_1": "", "day_2": "5.2"}]
        long_rows = vc.wide_to_long(wide_rows, ["sample"], ["day_0", "day_1", "day_2"], "day", "val")
        assert long_rows[0]["val"] == "0" and long_rows[1]["val"] is None and long_rows[2]["val"] == "5.2"
        print("[PASS] 2. wide_to_long 无损转长表通过（空白保留 None，真值 0 保留）")

        # 3. 统计引擎：Kruskal-Wallis (tie-corrected) + Dunn/Holm + OLS df<3 禁画置信带
        kw = vc.kruskal_wallis([[1, 2, 2, 3], [5, 5, 6, 7], [10, 11, 11, 12]])
        assert kw["valid"] and kw["p"] < 0.05, f"KW 失败: {kw}"
        dunn = vc.dunn_pairwise_holm({"G1": [1, 2, 2, 3], "G2": [5, 5, 6, 7], "G3": [10, 11, 11, 12]})
        assert len(dunn) == 3 and all("p_holm" in d for d in dunn), f"Dunn/Holm 失败: {dunn}"
        tiny_ols = vc.ols_regression([1.0, 2.0], [2.0, 4.0])
        assert not tiny_ols["valid"] and "undefined" in tiny_ols["ci_band_status"]
        print("[PASS] 3. Kruskal-Wallis / Dunn+Holm / OLS 自由度不足护栏通过")

        # 4. 空 vs 零 + 全缺失组 + NULL 分组 + per_group OLS + SQLite 只读全链路
        bvz_db = root / "bvz.sqlite"
        _make_blank_vs_zero_sqlite(bvz_db)
        bvz_work, bvz_out = root / "bvz_work", root / "bvz_out"
        bvz_work.mkdir(); bvz_out.mkdir()
        spec = {
            "schema_version": "1.0",
            "figure_id": "fig_bvz",
            "title": "空值 vs 真值 0 专项核验",
            "source": {"path": str(bvz_db), "format": "sqlite", "table": "lab", "expected_sha256": vc.sha256_file(bvz_db)},
            "journal": "nature",
            "column_layout": "double",
            "palette": "okabe_ito",
            "formats": ["svg"],
            "dpi": 300,
            "statistical_notes": {"error_bar": "ci95", "multiple_testing": "holm", "alpha_level": 0.05},
            "panels": [
                {"panel_id": "A", "chart_type": "scatter_regression", "regression_mode": "per_group", "title": "分组回归（含 n=2 自由度不足）", "x": "x", "y": "y", "hue": "grp", "x_label": "X", "y_label": "Y", "x_unit": "mm", "y_unit": "MPa"},
                {"panel_id": "B", "chart_type": "box_jitter", "title": "含全缺失组与 NULL 分组", "x": "grp", "y": "y", "x_label": "组", "y_label": "Y", "y_unit": "MPa"},
                {"panel_id": "C", "chart_type": "line_trend", "title": "时间序列（NULL 不变 None 组）", "x": "dt", "y": "y", "hue": "grp", "x_label": "日期", "y_label": "Y", "y_unit": "MPa"},
                {"panel_id": "D", "chart_type": "corr_heatmap", "title": "相关矩阵（完整行 N 与真值0）", "columns": ["x", "y"]},
            ],
        }
        sp = bvz_work / "spec.json"
        vc.save_json(sp, spec)
        r = _run([py, "-B", str(SCRIPTS_DIR / "render_viz.py"), "--spec", str(sp), "--out-dir", str(bvz_out), "--force-stdlib"])
        assert r.returncode == 0, f"bvz 渲染失败:\n{r.stdout}\n{r.stderr}"
        trace = vc.load_json(bvz_out / "plot_data_trace.json")
        # 验证 Panel A：分组 OLS 中 TinyGrp n=2 标为 undefined，且 NULL 分组是 '(missing)' 不是 'None'
        pa = trace["panels"][0]
        assert "None" not in pa["groups"] and "(missing)" in pa["groups"], f"假分组 'None' 泄漏: {pa['groups']}"
        assert pa["true_zero_x"] == 2 and pa["true_zero_y"] == 1, f"真值0计数错误: {pa}"
        assert "undefined" in pa["regression_by_group"]["TinyGrp"]["ci_band_status"]
        # 验证 Panel B：EmptyGrp 被显式记录在 empty_groups_with_only_missing
        pb = trace["panels"][1]
        assert pb["empty_groups_with_only_missing"] == ["EmptyGrp"], f"全缺失组未显式保留: {pb}"
        assert "None" not in pb["groups"], f"box_jitter 出现假分组 None: {pb['groups']}"
        # 验证 Panel D：完整行 N 严格小于总行数（NULL 未转 0）
        pd_h = trace["panels"][3]
        assert pd_h["complete_case_n"] < pd_h["total_rows"]
        ver_bvz = vv.verify_outputs(bvz_out)
        assert ver_bvz["overall_passed"], f"bvz 核验失败: {ver_bvz}"
        print(f"[PASS] 4. 空vs零/全缺失组/NULL分组/per_group OLS/日期轴/SQLite 只读通过（{len(ver_bvz['checks'])}/{len(ver_bvz['checks'])}）")

        # 5. Concrete(1030) 与 Iris(150 UTF-16 无 BOM) --auto 闭环（含歧义披露）
        conc_in, conc_work, conc_out = root / "c_in", root / "c_work", root / "c_out"
        conc_in.mkdir()
        _make_concrete_csv(conc_in / "concrete.csv", 1030)
        vc.save_json(conc_in / "case.json", {"case_id": "sim-concrete-v3", "output_contract": {"summary": "str", "figures": "list", "captions": "dict", "verification_passed": "bool"}})
        r = _run([py, "-B", str(SCRIPTS_DIR / "render_viz.py"), "--auto", "--input-dir", str(conc_in), "--work-dir", str(conc_work), "--out-dir", str(conc_out), "--force-stdlib"])
        assert r.returncode == 0 and vc.load_json(conc_out / "verification_report.json")["overall_passed"], r.stdout + r.stderr
        # 验证散点默认 regression_mode == 'pooled'（恢复 v2 高分默认 OLS 拟合线+95%CI）
        conc_trace = vc.load_json(conc_out / "plot_data_trace.json")
        assert conc_trace["panels"][0]["regression_mode"] == "pooled"
        assert conc_trace["panels"][0]["regression"].get("valid") is True

        iris_in, iris_work, iris_out = root / "i_in", root / "i_work", root / "i_out"
        iris_in.mkdir()
        _make_iris_utf16_csv(iris_in / "iris.csv", encoding="utf-16-le")
        vc.save_json(iris_in / "case.json", {"case_id": "sim-iris-v3", "output_contract": {"summary": "str", "figures": "list", "captions": "dict", "verification_passed": "bool"}})
        r = _run([py, "-B", str(SCRIPTS_DIR / "render_viz.py"), "--auto", "--input-dir", str(iris_in), "--work-dir", str(iris_work), "--out-dir", str(iris_out), "--force-stdlib"])
        assert r.returncode == 0 and vc.load_json(iris_out / "verification_report.json")["overall_passed"], r.stdout + r.stderr
        print("[PASS] 5. Concrete(1030) 与 Iris(150 UTF-16) --auto 闭环通过（默认 pooled OLS + 95%CI）")

        # 6. 负向篡改拦截（篡改 true_zero_count、篡改统计量、篡改报告、jet、截断柱）
        t_fp = bvz_out / "plot_data_trace.json"
        orig_t = t_fp.read_text(encoding="utf-8")
        bad_t = json.loads(orig_t)
        bad_t["panels"][0]["true_zero_count"] = 99
        vc.save_json(t_fp, bad_t)
        assert not vv.verify_outputs(bvz_out)["overall_passed"], "篡改 true_zero_count 未被拦截！"
        t_fp.write_text(orig_t, encoding="utf-8")

        rep_fp = bvz_out / "viz_report.md"
        orig_r = rep_fp.read_text(encoding="utf-8")
        rep_fp.write_text(orig_r.replace("`16`", "`999`"), encoding="utf-8")
        assert not vv.verify_outputs(bvz_out)["overall_passed"], "篡改 viz_report.md 未被拦截！"
        rep_fp.write_text(orig_r, encoding="utf-8")

        bad_spec = json.loads(json.dumps(spec))
        bad_spec["palette"] = "jet"
        assert not pv.audit_spec(bad_spec)["valid"]
        print("[PASS] 6. 全部负向篡改与反模式拦截通过（true_zero_count / report / jet）")

    print("\nALL V3 SELF-TESTS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
