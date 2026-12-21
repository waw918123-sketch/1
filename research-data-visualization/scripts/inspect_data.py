#!/usr/bin/env python3
"""阶段 1：只读数据探查、异常画像、图表选型推荐与诚实 partial result.json 初始化。"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import viz_common as vc

SUPPORTED_TABULAR_EXTS = {".csv", ".tsv", ".json", ".db", ".sqlite", ".sqlite3"}
NON_DATA_FILENAMES = {"case.json", "result.json", "task.md", "resources.yaml"}


def probe_environment() -> Dict[str, Any]:
    pkgs = {}
    for name in ("matplotlib", "numpy", "scipy", "pandas", "PIL", "openpyxl", "pdfplumber", "pypdf"):
        pkgs[name] = importlib.util.find_spec(name) is not None
    return {
        "python_version": sys.version.split()[0],
        "packages": pkgs,
        "recommended_backend": "matplotlib" if pkgs["matplotlib"] else "stdlib_svg",
    }


def recommend_charts(columns_profile: List[Dict[str, Any]], row_count: int) -> List[Dict[str, Any]]:
    numeric_cols = [c for c in columns_profile if c["kind"] == "numeric"]
    cat_cols = [c for c in columns_profile if c["kind"] in ("categorical", "numeric_categorical")]
    dt_cols = [c for c in columns_profile if c["kind"] == "datetime"]
    recs: List[Dict[str, Any]] = []

    if dt_cols and numeric_cols:
        recs.append({
            "panel_role": "trend",
            "chart_type": "line_trend",
            "x": dt_cols[0]["name"],
            "y": numeric_cols[0]["name"],
            "hue": cat_cols[0]["name"] if cat_cols else None,
            "rationale": "检测到时间序列列与连续指标，折线图可清晰表达时间趋势与斜率。",
            "rejected_alternatives": [
                {"chart_type": "bar", "reason": "并列柱图会割裂连续时间轴的趋势感知。"},
                {"chart_type": "pie", "reason": "饼图无法表达时序演变。"},
            ],
        })

    if len(numeric_cols) >= 2:
        recs.append({
            "panel_role": "correlation",
            "chart_type": "scatter_regression",
            "x": numeric_cols[0]["name"],
            "y": numeric_cols[1]["name"],
            "hue": cat_cols[0]["name"] if cat_cols else None,
            "rationale": "检测到多个连续变量，散点图叠加 OLS 线性拟合线与 95% 置信带可直观展示协变关系与异常点。",
            "rejected_alternatives": [
                {"chart_type": "bar", "reason": "柱状图丢失配对观测分布与非线性特征。"},
            ],
        })

    if cat_cols and numeric_cols:
        low_cat = [c for c in cat_cols if 2 <= c["unique_count"] <= 8]
        chosen_cat = low_cat[0] if low_cat else cat_cols[0]
        recs.append({
            "panel_role": "group_comparison",
            "chart_type": "box_jitter",
            "x": chosen_cat["name"],
            "y": numeric_cols[0]["name"],
            "hue": None,
            "rationale": "分组连续比较优先采用箱线图叠加个体抖动点，避免柱状图掩盖分布形态与离群点。",
            "rejected_alternatives": [
                {"chart_type": "pie", "reason": "无序分组的数值分布比较不能用饼图。"},
                {"chart_type": "dynamite_bar", "reason": "仅画均值柱+误差棒会隐藏偏态、多峰与极端值。"},
            ],
        })

    if len(numeric_cols) >= 3:
        recs.append({
            "panel_role": "multivariate",
            "chart_type": "corr_heatmap",
            "columns": [c["name"] for c in numeric_cols[:8]],
            "rationale": "检测到 >=3 个连续变量，相关系数热图（发散色盲安全色标 rdbu_cvd）可一屏展示两两线性相关结构。",
            "rejected_alternatives": [
                {"chart_type": "jet_heatmap", "reason": "禁用彩虹/jet 色标，其亮度非单调会制造伪边界。"},
            ],
        })

    if numeric_cols:
        recs.append({
            "panel_role": "distribution",
            "chart_type": "histogram",
            "x": numeric_cols[0]["name"],
            "y": None,
            "hue": None,
            "rationale": "单连续变量分布适合直方图叠加核密度与均值/中位数参考线，帮助检查偏态与多峰。",
            "rejected_alternatives": [
                {"chart_type": "pie", "reason": "连续变量不应强行分箱画饼图。"},
            ],
        })

    if row_count == 0 or not numeric_cols:
        recs = []
    return recs


def profile_dataset(path: Path, table: Optional[str] = None) -> Dict[str, Any]:
    columns, rows, meta = vc.load_table(path, table=table)
    row_count = len(rows)
    col_profiles: List[Dict[str, Any]] = []
    anomalies: List[str] = []

    for col in columns:
        info = vc.infer_column_kind(rows, col)
        entry: Dict[str, Any] = {
            "name": col,
            "kind": info["kind"],
            "unique_count": info["unique_count"],
            "counts": info["counts"],
            "has_cjk": vc.has_cjk(col),
        }
        if info["kind"] in ("numeric", "numeric_categorical"):
            vals, _ = vc.extract_numeric_column(rows, col)
            stats = vc.descriptive_stats(vals)
            entry["stats"] = stats
            entry["has_non_positive"] = info.get("has_non_positive", False)
            if stats.get("outlier_count_iqr", 0) > 0:
                anomalies.append(f"列 `{col}` 检测到 {stats['outlier_count_iqr']} 个 Tukey 1.5×IQR 异常候选值（默认保留标记）。")
            if info["counts"]["missing"] > 0:
                anomalies.append(f"列 `{col}` 含 {info['counts']['missing']} 个缺失值。")
            if info["counts"]["sentinel_numeric"] > 0:
                anomalies.append(f"列 `{col}` 含 {info['counts']['sentinel_numeric']} 个哨兵值（如 -999/-9999）。")
            if info["counts"]["below_detection"] > 0:
                anomalies.append(f"列 `{col}` 含 {info['counts']['below_detection']} 个低于检出限/删失表达式。")
        elif info["kind"] == "categorical" and info["unique_count"] > 8:
            anomalies.append(f"分类列 `{col}` 基数较高（{info['unique_count']} 类 > 8），建议 Top-K 聚合或分面。")
        col_profiles.append(entry)

    # 检测完全重复行
    seen = set()
    dup_count = 0
    for r in rows:
        key = tuple(str(r.get(c, "")) for c in columns)
        if key in seen:
            dup_count += 1
        else:
            seen.add(key)
    if dup_count > 0:
        anomalies.append(f"检测到 {dup_count} 行完全重复记录（探查阶段未自动去重，需按任务口径处理）。")

    if row_count == 0:
        anomalies.append("数据表为空（0 行）。")

    return {
        "source": meta,
        "row_count": row_count,
        "column_count": len(columns),
        "duplicate_rows": dup_count,
        "columns": col_profiles,
        "anomalies": anomalies,
        "recommended_charts": recommend_charts(col_profiles, row_count),
    }


def init_partial_result(case_json_path: Optional[Path], out_path: Path, report: Dict[str, Any]) -> None:
    """尽早写入诚实的 partial result.json 骨架，保留原始 case_id 与全部 output_contract 键。"""
    case_data: Dict[str, Any] = {}
    if case_json_path and case_json_path.exists():
        try:
            case_data = vc.load_json(case_json_path)
        except Exception:
            case_data = {}

    skeleton: Dict[str, Any] = {}
    contract = case_data.get("output_contract")
    if isinstance(contract, dict):
        for k in contract.keys():
            skeleton[k] = None
    elif isinstance(contract, list):
        for k in contract:
            if isinstance(k, str):
                skeleton[k] = None

    skeleton["case_id"] = case_data.get("case_id", case_data.get("id", "unknown_case"))
    skeleton["status"] = "partial"
    skeleton["sources"] = [
        {"path": ds["source"]["path"], "table": ds["source"].get("table"), "sha256": ds["source"]["sha256"]}
        for ds in report.get("datasets", [])
    ]
    skeleton["uncertainty"] = [
        "阶段 1 已完成只读探查，尚未生成最终图件、图注与独立核验报告。",
    ]
    if not report.get("environment", {}).get("packages", {}).get("matplotlib", False):
        skeleton["uncertainty"].append("当前环境未检测到 matplotlib，后续将使用纯标准库 SVG 引擎兜底导出。")
    skeleton["change_records"] = [
        {"stage": "inspect", "action": "read_only_profile", "dataset_count": len(report.get("datasets", []))}
    ]
    vc.save_json(out_path, skeleton)


def main() -> int:
    ap = argparse.ArgumentParser(description="只读探查科研数据与 SQLite 数据库")
    ap.add_argument("--input-dir", required=True, help="输入目录（如 /input）")
    ap.add_argument("--out", required=True, help="输出 inspection_report.json 路径")
    ap.add_argument("--init-result", default=None, help="可选：初始化 partial result.json 路径")
    args = ap.parse_args()

    input_dir = Path(args.input_dir)
    if not input_dir.exists():
        print(f"[ERROR] 输入目录不存在: {input_dir}", file=sys.stderr)
        return 2

    datasets: List[Dict[str, Any]] = []
    other_files: List[Dict[str, Any]] = []
    sqlite_catalog: List[Dict[str, Any]] = []

    for fpath in sorted(p for p in input_dir.rglob("*") if p.is_file()):
        rel = fpath.relative_to(input_dir).as_posix()
        ext = fpath.suffix.lower()
        if fpath.name in NON_DATA_FILENAMES and fpath.parent == input_dir:
            other_files.append({"path": str(fpath), "rel_path": rel, "sha256": vc.sha256_file(fpath), "role": "metadata"})
            continue
        if ext in {".db", ".sqlite", ".sqlite3"}:
            try:
                tables = vc.list_sqlite_tables(fpath)
                sqlite_catalog.append({
                    "path": str(fpath),
                    "rel_path": rel,
                    "sha256": vc.sha256_file(fpath),
                    "tables": tables,
                })
                for t in tables:
                    datasets.append(profile_dataset(fpath, table=t["name"]))
            except Exception as exc:
                other_files.append({"path": str(fpath), "rel_path": rel, "sha256": vc.sha256_file(fpath), "error": str(exc)})
        elif ext in SUPPORTED_TABULAR_EXTS:
            try:
                datasets.append(profile_dataset(fpath))
            except Exception as exc:
                other_files.append({"path": str(fpath), "rel_path": rel, "sha256": vc.sha256_file(fpath), "error": str(exc)})
        else:
            other_files.append({"path": str(fpath), "rel_path": rel, "sha256": vc.sha256_file(fpath), "role": "attachment"})

    case_json = input_dir / "case.json"
    case_summary: Dict[str, Any] = {}
    if case_json.exists():
        try:
            cobj = vc.load_json(case_json)
            case_summary = {
                "case_id": cobj.get("case_id", cobj.get("id")),
                "has_output_contract": "output_contract" in cobj,
                "output_contract_keys": list(cobj["output_contract"].keys()) if isinstance(cobj.get("output_contract"), dict) else (cobj.get("output_contract") if isinstance(cobj.get("output_contract"), list) else []),
            }
        except Exception as exc:
            case_summary = {"error": str(exc)}

    report = {
        "schema_version": "1.0",
        "input_dir": str(input_dir),
        "environment": probe_environment(),
        "case_summary": case_summary,
        "sqlite_catalog": sqlite_catalog,
        "datasets": datasets,
        "other_files": other_files,
    }
    vc.save_json(Path(args.out), report)
    if args.init_result:
        init_partial_result(case_json if case_json.exists() else None, Path(args.init_result), report)

    print(f"[OK] 探查完成：{len(datasets)} 个数据表，{len(sqlite_catalog)} 个 SQLite 库，已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
