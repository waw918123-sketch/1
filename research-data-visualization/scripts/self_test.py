#!/usr/bin/env python3
"""离线回归自测脚本（仅使用临时合成数据，含负向篡改与反模式拦截测试）。"""

from __future__ import annotations

import csv
import json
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


def _make_synthetic_csv(path: Path) -> None:
    rows = [
        ["组别", "温度_C", "抗压强度_MPa", "日期"],
        ["对照组", "20.0", "32.1", "2026-01-01"],
        ["对照组", "22.5", "34.5", "2026-01-02"],
        ["对照组", "24.0", "35.8", "2026-01-03"],
        ["对照组", "25.0", "0", "2026-01-04"],      # 真值 0 必须保留！
        ["对照组", "26.0", "NA", "2026-01-05"],     # 缺失值
        ["对照组", "27.0", "-999", "2026-01-06"],   # 哨兵值
        ["处理组A", "21.0", "45.2", "2026-01-01"],
        ["处理组A", "23.0", "47.8", "2026-01-02"],
        ["处理组A", "25.0", "49.1", "2026-01-03"],
        ["处理组A", "27.0", "52.0", "2026-01-04"],
        ["处理组A", "28.0", "98.5", "2026-01-05"],  # 异常高值（保留标记）
        ["处理组A", "29.0", "54.2", "2026-01-06"],
        ["处理组B", "20.5", "39.0", "2026-01-01"],
        ["处理组B", "22.0", "41.2", "2026-01-02"],
        ["处理组B", "24.5", "43.5", "2026-01-03"],
        ["处理组B", "26.5", "44.9", "2026-01-04"],
        ["处理组B", "28.5", "46.8", "2026-01-05"],
        ["处理组B", "30.0", "48.1", "2026-01-06"],
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)


def _make_synthetic_sqlite(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    cur = conn.cursor()
    cur.execute("CREATE TABLE measurements (id INTEGER PRIMARY KEY, species TEXT, x_val REAL, y_val REAL, z_val REAL)")
    data = []
    for i in range(1, 31):
        sp = "Alpha" if i <= 10 else ("Beta" if i <= 20 else "Gamma")
        base = 10.0 if sp == "Alpha" else (20.0 if sp == "Beta" else 30.0)
        x = base + (i % 10) * 1.1
        y = 2.0 * x + 5.0 + ((i % 3) - 1) * 0.8
        z = -0.5 * x + 40.0 + ((i % 4) - 1.5) * 0.6
        data.append((i, sp, round(x, 2), round(y, 2), round(z, 2)))
    cur.executemany("INSERT INTO measurements VALUES (?, ?, ?, ?, ?)", data)
    conn.commit()
    conn.close()


def main() -> int:
    py = sys.executable
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        in_dir = root / "input"
        work_dir = root / "work"
        out_dir = root / "output"
        in_dir.mkdir()
        work_dir.mkdir()
        out_dir.mkdir()

        # 1. 准备合成 CSV（含中文列名、BOM、真值0、缺失、哨兵、异常值、日期）与 case.json
        csv_path = in_dir / "sample_zh.csv"
        _make_synthetic_csv(csv_path)
        case_path = in_dir / "case.json"
        vc.save_json(case_path, {
            "case_id": "synthetic-selftest-001",
            "output_contract": {
                "summary": "string",
                "figures": "list",
                "captions": "dict",
                "verification_passed": "bool",
            },
        })

        # 2. 阶段 1：只读探查 + 初始化 partial result.json
        r = _run([py, "-B", str(SCRIPTS_DIR / "inspect_data.py"),
                  "--input-dir", str(in_dir),
                  "--out", str(work_dir / "inspection.json"),
                  "--init-result", str(out_dir / "result.json")])
        assert r.returncode == 0, f"inspect_data 失败: {r.stderr}"
        partial = vc.load_json(out_dir / "result.json")
        assert partial["case_id"] == "synthetic-selftest-001"
        assert partial["status"] == "partial"
        for k in ("summary", "figures", "captions", "verification_passed"):
            assert k in partial, f"partial 骨架缺少契约键: {k}"
        print("[PASS] 阶段 1 只读探查与 partial 骨架初始化通过（含中文/BOM/真值0/哨兵/异常值）")

        # 3. 验证真值 0 未被当成缺失
        insp = vc.load_json(work_dir / "inspection.json")
        strength_col = next(c for c in insp["datasets"][0]["columns"] if c["name"] == "抗压强度_MPa")
        assert strength_col["counts"]["true_zero"] == 1, f"真值 0 计数错误: {strength_col['counts']}"
        assert strength_col["counts"]["missing"] == 1, f"缺失计数错误: {strength_col['counts']}"
        assert strength_col["counts"]["sentinel_numeric"] == 1, f"哨兵计数错误: {strength_col['counts']}"
        print("[PASS] 语义分离测试通过（true_zero=1, missing=1, sentinel_numeric=1）")

        # 4. 阶段 2：生成与校验声明式 viz_spec.json（顺便测试 summary_bar 基线=0）
        spec_path = work_dir / "viz_spec.json"
        r = _run([py, "-B", str(SCRIPTS_DIR / "plan_viz.py"),
                  "--inspection", str(work_dir / "inspection.json"),
                  "--out", str(spec_path),
                  "--journal", "nature",
                  "--palette", "okabe_ito",
                  "--error-bar", "ci95"])
        assert r.returncode == 0, f"plan_viz 失败: {r.stderr}"
        spec = vc.load_json(spec_path)
        spec["panels"].append({
            "panel_id": "E",
            "chart_type": "summary_bar",
            "title": "各组抗压强度均值对比",
            "x": "组别",
            "y": "抗压强度_MPa",
            "x_label": "组别",
            "y_label": "抗压强度",
            "y_unit": "MPa",
            "y_baseline": 0,
            "error_bar": "ci95",
            "rationale": "验证零基线与 CI95 误差棒绘制。",
            "rejected_alternatives": [],
        })
        vc.save_json(spec_path, spec)

        # 5. 阶段 3：纯标准库 SVG 渲染
        r = _run([py, "-B", str(SCRIPTS_DIR / "render_viz.py"),
                  "--spec", str(spec_path),
                  "--out-dir", str(out_dir),
                  "--force-stdlib"])
        assert r.returncode == 0, f"render_viz 失败: {r.stderr}"
        assert (out_dir / "figures" / f"{spec['figure_id']}.svg").exists()
        print("[PASS] 阶段 3 纯标准库 SVG 渲染与溯源导出通过（含 5 个面板）")

        # 更新最终 result.json
        result = vc.load_json(out_dir / "result.json")
        result["status"] = "completed_with_warnings"
        result["summary"] = "合成自测完成"
        result["figures"] = [f"figures/{spec['figure_id']}.svg"]
        result["captions"] = vc.load_json(out_dir / "captions.json")
        result["verification_passed"] = True
        vc.save_json(out_dir / "result.json", result)

        # 6. 阶段 4：独立复算对账核验
        ver = vv.verify_outputs(out_dir, case_path, out_dir / "result.json")
        assert ver["overall_passed"], f"verify_viz 失败: {json.dumps(ver, ensure_ascii=False, indent=2)}"
        print("[PASS] 阶段 4 独立核验与源数据统计量复算对账 100% 通过")

        # 7. 负向测试 A：篡改 plot_data_trace.json 中的统计量 -> 必须拦截！
        trace_path = out_dir / "plot_data_trace.json"
        orig_trace = trace_path.read_text(encoding="utf-8")
        tampered = json.loads(orig_trace)
        tampered["panels"][0]["n_valid"] = 9999
        vc.save_json(trace_path, tampered)
        ver_bad = vv.verify_outputs(out_dir, case_path, out_dir / "result.json")
        assert not ver_bad["overall_passed"], "负向测试失败：篡改统计量未被拦截！"
        trace_path.write_text(orig_trace, encoding="utf-8")
        print("[PASS] 负向拦截 A：篡改 plot_data_trace.json 统计量被精准拦截")

        # 8. 负向测试 B：篡改 viz_report.md 数字 -> 必须拦截！
        rep_md_path = out_dir / "viz_report.md"
        orig_md = rep_md_path.read_text(encoding="utf-8")
        rep_md_path.write_text(orig_md.replace("`18`", "`999`"), encoding="utf-8")
        ver_bad_md = vv.verify_outputs(out_dir, case_path, out_dir / "result.json")
        assert not ver_bad_md["overall_passed"], "负向测试失败：篡改 viz_report.md 数字未被拦截！"
        rep_md_path.write_text(orig_md, encoding="utf-8")
        print("[PASS] 负向拦截 B：篡改 viz_report.md 数字被精准拦截")

        # 9. 负向测试 C：反模式硬拦截（jet 彩虹色标 & 截断柱基线）
        bad_spec = dict(spec)
        bad_spec["palette"] = "jet"
        bad_audit = pv.audit_spec(bad_spec)
        assert not bad_audit["valid"], "负向测试失败：jet 彩虹色标未被拒绝！"
        bar_spec = json.loads(json.dumps(spec))
        bar_spec["panels"][-1]["y_baseline"] = 20
        bar_audit = pv.audit_spec(bar_spec)
        assert not bar_audit["valid"], "负向测试失败：截断柱状图基线未被拒绝！"
        print("[PASS] 负向拦截 C：jet 彩虹色标与截断柱基线均被硬拦截")

        # 10. SQLite 只读安全测试 + 全链路出图核验
        db_path = in_dir / "synthetic.sqlite"
        _make_synthetic_sqlite(db_path)
        try:
            vc.validate_readonly_sql("DROP TABLE measurements;")
            raise AssertionError("SQLite 写操作未被拦截！")
        except ValueError:
            pass
        try:
            vc.validate_readonly_sql("SELECT * FROM measurements; DELETE FROM measurements;")
            raise AssertionError("SQLite 多语句注入未被拦截！")
        except ValueError:
            pass
        assert vc.validate_readonly_sql("SELECT species, x_val, y_val FROM measurements")
        sql_out = root / "sql_output"
        sql_out.mkdir()
        sql_spec = {
            "schema_version": "1.0",
            "figure_id": "fig_sqlite_test",
            "title": "SQLite 只读查询示例图",
            "source": {
                "path": str(db_path),
                "format": "sqlite",
                "table": "measurements",
                "sql": "SELECT species, x_val, y_val, z_val FROM measurements WHERE x_val > 0",
                "expected_sha256": vc.sha256_file(db_path),
            },
            "journal": "science",
            "column_layout": "double",
            "palette": "tol_bright",
            "formats": ["svg"],
            "dpi": 300,
            "statistical_notes": {"error_bar": "sd", "multiple_testing": "bh_fdr", "alpha_level": 0.05},
            "panels": [
                {"panel_id": "A", "chart_type": "scatter_regression", "title": "x 与 y 回归", "x": "x_val", "y": "y_val", "hue": "species", "x_label": "X", "y_label": "Y", "x_unit": "mm", "y_unit": "MPa"},
                {"panel_id": "B", "chart_type": "corr_heatmap", "title": "相关系数矩阵", "columns": ["x_val", "y_val", "z_val"]},
            ],
        }
        sql_spec_path = work_dir / "sql_spec.json"
        vc.save_json(sql_spec_path, sql_spec)
        r = _run([py, "-B", str(SCRIPTS_DIR / "render_viz.py"), "--spec", str(sql_spec_path), "--out-dir", str(sql_out), "--force-stdlib"])
        assert r.returncode == 0, f"SQLite 渲染失败: {r.stderr}"
        ver_sql = vv.verify_outputs(sql_out)
        assert ver_sql["overall_passed"], f"SQLite 核验失败: {ver_sql}"
        print("[PASS] SQLite 只读安全拦截与全链路可视化核验通过")

        # 11. 色盲/灰度定量审计测试
        palettes, _ = vc.load_references()
        ok_aud = vc.audit_categorical_palette(palettes["categorical"]["okabe_ito"]["colors"], n_used=4)
        assert ok_aud["min_delta_e_protan"] > 10 and ok_aud["min_delta_e_deutan"] > 10, f"Okabe-Ito CVD 分数异常: {ok_aud}"
        print(f"[PASS] Okabe-Ito 前 4 色 CVD 定量审计通过（protan ΔE={ok_aud['min_delta_e_protan']}, deutan ΔE={ok_aud['min_delta_e_deutan']}）")

    print("\nALL SELF-TESTS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
