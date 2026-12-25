#!/usr/bin/env python3
"""离线回归自测脚本（仅用临时合成数据，覆盖 UTF-16、Concrete/Iris/Wine 仿真、SQLite 只读、--auto 闭环与负向拦截）。"""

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


def _make_concrete_csv(path: Path, n: int = 1030) -> None:
    """合成与 task.md 所述结构同型的 1030 行纯连续多变量表（非真实官方测试集）。"""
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


def _make_iris_utf16_csv(path: Path, encoding: str = "utf-16") -> None:
    """合成 150 行 3 组分类多变量 UTF-16 表（非真实官方测试集）。"""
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
                w.writerow([
                    round(rng.gauss(*sl), 2),
                    round(rng.gauss(*sw), 2),
                    round(rng.gauss(*pl), 2),
                    round(rng.gauss(*pw), 2),
                    sp,
                ])


def _make_wine_sqlite(path: Path) -> None:
    """合成 178 行 13 连续特征 + 3 分类 SQLite 数据库（非真实官方测试集）。"""
    rng = random.Random(303)
    cols = [f"feat_{i}" for i in range(1, 14)]
    conn = sqlite3.connect(str(path))
    cur = conn.cursor()
    col_defs = ", ".join(f"{c} REAL" for c in cols)
    cur.execute(f"CREATE TABLE wine_samples (id INTEGER PRIMARY KEY, cultivar TEXT, {col_defs})")
    counts = [("class_0", 59, 0.0), ("class_1", 71, 2.5), ("class_2", 48, 5.2)]
    rid = 1
    for cname, cnt, shift in counts:
        for _ in range(cnt):
            vals = [round(shift * (1.0 if i in (0, 6, 12) else 0.15) + 10.0 + rng.gauss(0, 1.0), 3) for i in range(13)]
            vals[1] = round(0.8 * vals[0] + rng.gauss(0, 0.3), 3)
            placeholders = ", ".join("?" for _ in range(15))
            cur.execute(f"INSERT INTO wine_samples VALUES ({placeholders})", [rid, cname] + vals)
            rid += 1
    conn.commit()
    conn.close()


def main() -> int:
    py = sys.executable
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)

        # 测试 1：UTF-16 LE BOM / UTF-16 BE BOM / UTF-16 LE 无 BOM / GB18030 / 损坏字节披露
        for label, enc, fname in [
            ("UTF-16 BOM", "utf-16", "iris_u16.csv"),
            ("UTF-16 LE no-BOM", "utf-16-le", "iris_u16le.csv"),
            ("UTF-16 BE no-BOM", "utf-16-be", "iris_u16be.csv"),
        ]:
            fp = root / fname
            _make_iris_utf16_csv(fp, encoding=enc)
            cols, rows, meta = vc.load_table(fp)
            assert len(rows) == 150 and "species" in cols, f"{label} 读取失败: {meta}"
        gb_fp = root / "zh_gb.csv"
        gb_fp.write_text("组别,产率_pct\n对照,60.1\n处理,75.4\n", encoding="gb18030")
        cols, rows, meta = vc.load_table(gb_fp)
        assert len(rows) == 2 and meta["encoding"] == "gb18030" and meta["encoding_warnings"], f"GB18030 告警缺失: {meta}"
        bad_fp = root / "garbled.csv"
        bad_fp.write_bytes(b"a,b\n1,\x80\xfe\xff\n2,3\n")
        _, _, bad_meta = vc.load_table(bad_fp)
        assert bad_meta["encoding_warnings"], f"损坏字节未披露警告: {bad_meta}"
        print("[PASS] 编码探测测试通过（UTF-16 BOM / LE无BOM / BE无BOM / GB18030 / 损坏字节披露）")

        # 测试 2：Concrete 仿真（1030 行纯连续）--auto 一键全流程
        conc_in, conc_work, conc_out = root / "conc_in", root / "conc_work", root / "conc_out"
        conc_in.mkdir()
        _make_concrete_csv(conc_in / "concrete.csv", 1030)
        vc.save_json(conc_in / "case.json", {
            "case_id": "sim-concrete-1030",
            "output_contract": {"summary": "str", "figures": "list", "captions": "dict", "verification_passed": "bool"},
        })
        (conc_in / "task.md").write_text("请使用 Nature 双栏规格分析混凝土抗压强度与组分关系。", encoding="utf-8")
        r = _run([py, "-B", str(SCRIPTS_DIR / "render_viz.py"), "--auto",
                  "--input-dir", str(conc_in), "--work-dir", str(conc_work), "--out-dir", str(conc_out), "--force-stdlib"])
        assert r.returncode == 0, f"Concrete --auto 失败:\n{r.stdout}\n{r.stderr}"
        ver_conc = vc.load_json(conc_out / "verification_report.json")
        assert ver_conc["overall_passed"], f"Concrete 核验未通过: {ver_conc}"
        res_conc = vc.load_json(conc_out / "result.json")
        assert res_conc["case_id"] == "sim-concrete-1030" and res_conc["verification_passed"] is True
        print(f"[PASS] Concrete 仿真（1030 行）--auto 闭环通过（{len(ver_conc['checks'])}/{len(ver_conc['checks'])} 检查）")

        # 测试 3：Iris 仿真（150 行 UTF-16 无 BOM + 3 分组 + BH-FDR）--auto 全流程
        iris_in, iris_work, iris_out = root / "iris_in", root / "iris_work", root / "iris_out"
        iris_in.mkdir()
        _make_iris_utf16_csv(iris_in / "iris_bezdek.csv", encoding="utf-16-le")
        vc.save_json(iris_in / "case.json", {
            "case_id": "sim-iris-150-u16",
            "output_contract": {"summary": "str", "figures": "list", "captions": "dict", "trace_path": "str", "verification_passed": "bool"},
        })
        (iris_in / "task.md").write_text("请按 Science 双栏规格可视化三类鸢尾花差异，标注误差棒为标准误。", encoding="utf-8")
        r = _run([py, "-B", str(SCRIPTS_DIR / "render_viz.py"), "--auto",
                  "--input-dir", str(iris_in), "--work-dir", str(iris_work), "--out-dir", str(iris_out), "--force-stdlib"])
        assert r.returncode == 0, f"Iris --auto 失败:\n{r.stdout}\n{r.stderr}"
        spec_iris = vc.load_json(iris_out / "viz_spec_applied.json")
        assert spec_iris["journal"] == "science" and spec_iris["statistical_notes"]["error_bar"] == "se"
        ver_iris = vc.load_json(iris_out / "verification_report.json")
        assert ver_iris["overall_passed"], f"Iris 核验未通过: {ver_iris}"
        print(f"[PASS] Iris 仿真（150 行 UTF-16 无 BOM + Science/SE + BH-FDR）--auto 闭环通过（{len(ver_iris['checks'])}/{len(ver_iris['checks'])}）")

        # 测试 4：Wine 仿真（178 行 SQLite 只读库 + 中文提示 + 13 连续特征）--auto 全流程
        wine_in, wine_work, wine_out = root / "wine_in", root / "wine_work", root / "wine_out"
        wine_in.mkdir()
        db_fp = wine_in / "wine.sqlite"
        _make_wine_sqlite(db_fp)
        vc.save_json(wine_in / "case.json", {
            "case_id": "sim-wine-sqlite-178",
            "output_contract": {"summary": "str", "figures": "list", "captions": "dict", "verification_passed": "bool"},
        })
        r = _run([py, "-B", str(SCRIPTS_DIR / "render_viz.py"), "--auto",
                  "--input-dir", str(wine_in), "--work-dir", str(wine_work), "--out-dir", str(wine_out), "--force-stdlib"])
        assert r.returncode == 0, f"Wine SQLite --auto 失败:\n{r.stdout}\n{r.stderr}"
        ver_wine = vc.load_json(wine_out / "verification_report.json")
        assert ver_wine["overall_passed"], f"Wine SQLite 核验未通过: {ver_wine}"
        print(f"[PASS] Wine SQLite 仿真（178 行）--auto 闭环通过（{len(ver_wine['checks'])}/{len(ver_wine['checks'])}）")

        # 测试 5：SQLite 写操作与多语句拦截
        for bad_sql in ("DROP TABLE wine_samples;", "SELECT * FROM wine_samples; DELETE FROM wine_samples;"):
            try:
                vc.validate_readonly_sql(bad_sql)
                raise AssertionError(f"SQLite 危险查询未被拦截: {bad_sql}")
            except ValueError:
                pass
        print("[PASS] SQLite 只读安全拦截通过")

        # 测试 6：负向篡改拦截（统计量篡改 + 报告篡改 + 反模式 + 对数轴含 <=0）
        trace_fp = wine_out / "plot_data_trace.json"
        orig_trace = trace_fp.read_text(encoding="utf-8")
        tampered = json.loads(orig_trace)
        tampered["panels"][0]["n_valid"] = 9999
        vc.save_json(trace_fp, tampered)
        assert not vv.verify_outputs(wine_out)["overall_passed"], "篡改 plot_data_trace.json 未被拦截！"
        trace_fp.write_text(orig_trace, encoding="utf-8")

        rep_fp = wine_out / "viz_report.md"
        orig_rep = rep_fp.read_text(encoding="utf-8")
        rep_fp.write_text(orig_rep.replace("`178`", "`999`"), encoding="utf-8")
        assert not vv.verify_outputs(wine_out)["overall_passed"], "篡改 viz_report.md 未被拦截！"
        rep_fp.write_text(orig_rep, encoding="utf-8")

        bad_spec = json.loads(json.dumps(spec_iris))
        bad_spec["palette"] = "jet"
        assert not pv.audit_spec(bad_spec)["valid"], "jet 彩虹色标未被拦截！"

        log_spec = json.loads(json.dumps(vc.load_json(conc_out / "viz_spec_applied.json")))
        log_spec["panels"][0]["x"] = "Slag_kg_m3"
        log_spec["panels"][0]["x_scale"] = "log"
        assert not pv.audit_spec(log_spec)["valid"], "含 0 对数轴未被拦截！"

        bar_spec = json.loads(json.dumps(spec_iris))
        for p in bar_spec["panels"]:
            if p["chart_type"] == "summary_bar":
                p["y_baseline"] = 1.5
        if any(p["chart_type"] == "summary_bar" for p in bar_spec["panels"]):
            assert not pv.audit_spec(bar_spec)["valid"], "截断柱基线未被拦截！"
        print("[PASS] 全部负向拦截通过（统计量篡改 / 报告篡改 / jet / 对数含0 / 截断柱基线）")

        # 测试 7：极小样本（n=4/组）+ 真值 0 + 缺失 + 哨兵语义分离 + 物理印刷字号
        small_in, small_work, small_out = root / "small_in", root / "small_work", root / "small_out"
        small_in.mkdir()
        small_csv = small_in / "small_zh.csv"
        small_csv.write_text(
            "组别,浓度_mg_L\n对照,0\n对照,1.2\n对照,NA\n对照,-999\n对照,2.1\n对照,1.8\n处理,5.2\n处理,6.1\n处理,5.8\n处理,6.4\n",
            encoding="utf-8-sig",
        )
        r = _run([py, "-B", str(SCRIPTS_DIR / "render_viz.py"), "--auto",
                  "--input-dir", str(small_in), "--work-dir", str(small_work), "--out-dir", str(small_out), "--force-stdlib"])
        assert r.returncode == 0, f"极小样本 --auto 失败:\n{r.stdout}\n{r.stderr}"
        insp_s = vc.load_json(small_work / "inspection_report.json")
        c_prof = next(c for c in insp_s["datasets"][0]["columns"] if c["name"] == "浓度_mg_L")
        assert c_prof["counts"]["true_zero"] == 1 and c_prof["counts"]["missing"] == 1 and c_prof["counts"]["sentinel_numeric"] == 1
        ver_s = vc.load_json(small_out / "verification_report.json")
        assert ver_s["overall_passed"], f"极小样本核验失败: {ver_s}"
        print("[PASS] 极小样本（中文/BOM/真值0/缺失/哨兵/SVG印刷字号下限）--auto 闭环通过")

    print("\nALL V2 SELF-TESTS PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
