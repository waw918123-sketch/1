#!/usr/bin/env python3
"""阶段 1：只读数据探查（支持 UTF-8/UTF-16/GB18030/SQLite）、智能图表选型与 partial result.json 初始化。"""

from __future__ import annotations

import argparse
import importlib.util
import math
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import viz_common as vc

SUPPORTED_TABULAR_EXTS = {".csv", ".tsv", ".json", ".db", ".sqlite", ".sqlite3"}
NON_DATA_FILENAMES = {"case.json", "result.json", "task.md", "resources.yaml"}
TARGET_NAME_HINTS = (
    "strength", "target", "yield", "response", "score", "outcome", "price", "value",
    "强度", "产率", "目标", "得分", "响应", "结果", "浓度",
)


def probe_environment() -> Dict[str, Any]:
    pkgs = {}
    for name in ("matplotlib", "numpy", "scipy", "pandas", "PIL", "openpyxl", "pdfplumber", "pypdf"):
        pkgs[name] = importlib.util.find_spec(name) is not None
    return {
        "python_version": sys.version.split()[0],
        "packages": pkgs,
        "fonts": vc.probe_fonts(),
        "recommended_backend": "matplotlib" if pkgs["matplotlib"] else "stdlib_svg",
    }


def _pick_target_numeric(numeric_cols: List[Dict[str, Any]]) -> Optional[str]:
    if not numeric_cols:
        return None
    for c in reversed(numeric_cols):
        low = c["name"].lower()
        if any(h in low for h in TARGET_NAME_HINTS):
            return c["name"]
    return numeric_cols[-1]["name"]


def _best_corr_pairs(rows: List[Dict[str, Any]], num_names: List[str], target: Optional[str]) -> List[Tuple[str, str, float]]:
    """按 |Pearson r| 自动排序挑选最具科学解释力的变量对（无硬编码列名）。"""
    cache: Dict[str, List[Tuple[bool, float]]] = {}
    for name in num_names:
        seq = []
        for r in rows:
            k, v = vc.classify_value(r.get(name))
            if k in ("numeric", "true_zero") and v is not None:
                seq.append((True, v))
            else:
                seq.append((False, 0.0))
        cache[name] = seq

    def pair_abs_r(a: str, b: str) -> float:
        xs, ys = [], []
        for (ka, va), (kb, vb) in zip(cache[a], cache[b]):
            if ka and kb:
                xs.append(va)
                ys.append(vb)
        res = vc.pearson_corr(xs, ys)
        r = res.get("r")
        return abs(r) if (r is not None and not math.isnan(r)) else -1.0

    pairs: List[Tuple[str, str, float]] = []
    if target and target in num_names:
        for feat in num_names:
            if feat == target:
                continue
            ar = pair_abs_r(feat, target)
            if ar >= 0:
                pairs.append((feat, target, ar))
    else:
        for i in range(len(num_names)):
            for j in range(i + 1, len(num_names)):
                ar = pair_abs_r(num_names[i], num_names[j])
                if ar >= 0:
                    pairs.append((num_names[i], num_names[j], ar))
    pairs.sort(key=lambda t: t[2], reverse=True)
    return pairs


def _rank_anova_features(rows: List[Dict[str, Any]], cat_col: str, num_names: List[str]) -> List[Tuple[str, float]]:
    """按单因素 ANOVA F 值排序数值特征，优先展示组间区分度最强的变量（忽略 NULL/空分组，绝不伪造 'None' 组）。"""
    ranked: List[Tuple[str, float]] = []
    for name in num_names:
        grouped: Dict[str, List[float]] = {}
        for r in rows:
            raw_g = r.get(cat_col)
            if vc.is_missing_group_value(raw_g):
                continue
            g = str(raw_g).strip()
            k, v = vc.classify_value(r.get(name))
            if k in ("numeric", "true_zero") and v is not None:
                grouped.setdefault(g, []).append(v)
        res = vc.one_way_anova(list(grouped.values()))
        score = float(res["f"]) if res.get("valid") else -1.0
        ranked.append((name, score))
    ranked.sort(key=lambda t: t[1], reverse=True)
    return ranked


def detect_ambiguities(columns_profile: List[Dict[str, Any]], rows: List[Dict[str, Any]]) -> List[str]:
    """显式披露多候选目标/多分组/宽表重复测量形态等歧义，防止静默盲猜。"""
    import re
    amb: List[str] = []
    numeric_cols = [c["name"] for c in columns_profile if c["kind"] == "numeric"]
    cat_cols = [c["name"] for c in columns_profile if c["kind"] in ("categorical", "numeric_categorical") and 2 <= c["unique_count"] <= 8]
    if len(cat_cols) > 1:
        amb.append(f"存在多个候选分组列 {cat_cols}，需对照 task.md 显式确认主分组列。")
    hint_targets = [n for n in numeric_cols if any(h in n.lower() for h in TARGET_NAME_HINTS)]
    if len(numeric_cols) >= 3 and len(hint_targets) == 0:
        amb.append(f"存在 {len(numeric_cols)} 个数值列且无显式目标列名关键词，X/Y 选择可能存在歧义；建议核对 task.md 后在 viz_spec.json 明确指定。")
    elif len(hint_targets) > 1:
        amb.append(f"存在多个疑似目标列 {hint_targets}，需核对 task.md 确认因变量。")
    # 宽表检测：3+ 列呈 prefix+数字 模式（如 day_1, day_2, day_3 或 2020, 2021, 2022）
    wide_groups: Dict[str, List[str]] = {}
    for n in numeric_cols:
        m = re.match(r"^([A-Za-z\u4e00-\u9fff_]*?)(\d+)$", n)
        if m:
            wide_groups.setdefault(m.group(1) or "<year_or_num>", []).append(n)
    for pref, cols in wide_groups.items():
        if len(cols) >= 3:
            amb.append(f"检测到疑似宽表重复测量列 {cols[:6]}，如需时序/分组趋势图请先用 viz_common.wide_to_long() 无损转长表。")
    return amb


def recommend_charts(
    columns_profile: List[Dict[str, Any]],
    row_count: int,
    rows: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    numeric_cols = [c for c in columns_profile if c["kind"] == "numeric"]
    cat_cols = [c for c in columns_profile if c["kind"] in ("categorical", "numeric_categorical")]
    dt_cols = [c for c in columns_profile if c["kind"] == "datetime"]
    if row_count == 0 or not numeric_cols:
        return []

    num_names = [c["name"] for c in numeric_cols]
    target = _pick_target_numeric(numeric_cols)
    chosen_cat = None
    if cat_cols:
        low_cat = [c for c in cat_cols if 2 <= c["unique_count"] <= 8]
        chosen_cat = low_cat[0] if low_cat else cat_cols[0]

    best_pairs = _best_corr_pairs(rows, num_names, target) if (rows and len(num_names) >= 2) else []
    anova_ranked = _rank_anova_features(rows, chosen_cat["name"], num_names) if (rows and chosen_cat) else []

    recs: List[Dict[str, Any]] = []

    if dt_cols:
        y_col = target or num_names[0]
        recs.append({
            "panel_role": "trend",
            "chart_type": "line_trend",
            "x": dt_cols[0]["name"],
            "y": y_col,
            "hue": chosen_cat["name"] if chosen_cat else None,
            "x_unit": vc.infer_unit_from_colname(dt_cols[0]["name"]),
            "y_unit": vc.infer_unit_from_colname(y_col),
            "rationale": "检测到时间序列列与连续指标，折线图可清晰表达时间趋势与斜率。",
            "rejected_alternatives": [
                {"chart_type": "grouped_bar", "reason": "并列柱图割裂连续时间轴的趋势感知。"},
                {"chart_type": "pie", "reason": "饼图无法表达时序演变。"},
            ],
        })

    if len(num_names) >= 2:
        x_p, y_p, abs_r = best_pairs[0] if best_pairs else (num_names[0], num_names[1], 0.0)
        recs.append({
            "panel_role": "correlation",
            "chart_type": "scatter_regression",
            "x": x_p,
            "y": y_p,
            "hue": chosen_cat["name"] if chosen_cat else None,
            "x_unit": vc.infer_unit_from_colname(x_p),
            "y_unit": vc.infer_unit_from_colname(y_p),
            "rationale": f"按 |Pearson r|={abs_r:.3f} 自动筛选出关联最强变量对，散点叠加 OLS 拟合线与 95% 置信带可核查线性趋势与离群点。",
            "rejected_alternatives": [
                {"chart_type": "bar", "reason": "柱状图丢失配对观测分布与非线性特征。"},
                {"chart_type": "dual_axis", "reason": "双 Y 轴易人为拉伸比例夸大相关性。"},
            ],
        })

    if chosen_cat:
        best_y = anova_ranked[0][0] if anova_ranked else (target or num_names[0])
        f_hint = f"（ANOVA F={anova_ranked[0][1]:.2f}）" if anova_ranked and anova_ranked[0][1] > 0 else ""
        recs.append({
            "panel_role": "group_comparison",
            "chart_type": "box_jitter",
            "x": chosen_cat["name"],
            "y": best_y,
            "hue": None,
            "x_unit": "",
            "y_unit": vc.infer_unit_from_colname(best_y),
            "rationale": f"分组连续比较优先采用箱线图叠加个体抖动点并附 BH-FDR 校正两两检验；按组间区分度自动选择 `{best_y}`{f_hint}。",
            "rejected_alternatives": [
                {"chart_type": "pie", "reason": "无序分组的数值分布比较禁用饼图。"},
                {"chart_type": "dynamite_bar", "reason": "仅画均值柱+误差棒会隐藏偏态、多峰与极端值。"},
            ],
        })

    if len(num_names) >= 3:
        # 优先保留目标列 + 前 7 个高关联/高方差特征，最多 8 列保证可读性
        heat_cols = list(num_names[:8])
        if target and target not in heat_cols:
            heat_cols = num_names[:7] + [target]
        recs.append({
            "panel_role": "multivariate",
            "chart_type": "corr_heatmap",
            "columns": heat_cols,
            "rationale": f"检测到 {len(num_names)} 个连续变量，精选 {len(heat_cols)} 列生成 Pearson 相关矩阵（发散色盲安全色标 rdbu_cvd，含 BH-FDR）。",
            "rejected_alternatives": [
                {"chart_type": "jet_heatmap", "reason": "禁用彩虹/jet 色标，非单调亮度会制造伪边界。"},
            ],
        })

    # 第 4 面板互补策略：有分组时优先加 summary_bar（基线=0+CI95，次强区分特征），否则加 target 直方图/次强回归
    if chosen_cat and not dt_cols:
        second_y = anova_ranked[1][0] if len(anova_ranked) >= 2 else (anova_ranked[0][0] if anova_ranked else num_names[0])
        recs.append({
            "panel_role": "group_summary",
            "chart_type": "summary_bar",
            "x": chosen_cat["name"],
            "y": second_y,
            "hue": None,
            "x_unit": "",
            "y_unit": vc.infer_unit_from_colname(second_y),
            "rationale": f"补充 `{second_y}` 分组均值±95% CI 柱状图（强制零基线，标注精确 n 与 BH-FDR 显著性），与箱线分布互补。",
            "rejected_alternatives": [
                {"chart_type": "truncated_bar", "reason": "截断柱状图基线会夸大组间相对差异。"},
            ],
        })
    elif target:
        recs.append({
            "panel_role": "distribution",
            "chart_type": "histogram",
            "x": target,
            "y": None,
            "hue": None,
            "x_unit": vc.infer_unit_from_colname(target),
            "y_unit": "count",
            "rationale": f"单变量分布直方图（Freedman-Diaconis 自适应分箱）叠加核密度与均值/中位数线，检查 `{target}` 的偏态与 IQR 异常候选值。",
            "rejected_alternatives": [
                {"chart_type": "pie", "reason": "连续变量不应强行分箱画饼图。"},
            ],
        })

    if not chosen_cat and len(best_pairs) >= 2 and len(recs) < 4:
        x2, y2, r2_abs = best_pairs[1]
        recs.append({
            "panel_role": "correlation_secondary",
            "chart_type": "scatter_regression",
            "x": x2,
            "y": y2,
            "hue": None,
            "x_unit": vc.infer_unit_from_colname(x2),
            "y_unit": vc.infer_unit_from_colname(y2),
            "rationale": f"按次强 |Pearson r|={r2_abs:.3f} 补充变量对 `{x2}` 与 `{y2}` 的回归散点图。",
            "rejected_alternatives": [
                {"chart_type": "bar", "reason": "柱状图无法表达连续双变量关系。"},
            ],
        })

    return recs


def profile_dataset(path: Path, table: Optional[str] = None) -> Dict[str, Any]:
    columns, rows, meta = vc.load_table(path, table=table)
    row_count = len(rows)
    col_profiles: List[Dict[str, Any]] = []
    anomalies: List[str] = list(meta.get("encoding_warnings", []))

    for col in columns:
        info = vc.infer_column_kind(rows, col)
        entry: Dict[str, Any] = {
            "name": col,
            "kind": info["kind"],
            "unique_count": info["unique_count"],
            "counts": info["counts"],
            "has_cjk": vc.has_cjk(col),
            "inferred_unit": vc.infer_unit_from_colname(col),
        }
        if info["kind"] in ("numeric", "numeric_categorical"):
            vals, _ = vc.extract_numeric_column(rows, col)
            stats = vc.descriptive_stats(vals)
            entry["stats"] = stats
            entry["has_non_positive"] = info.get("has_non_positive", False)
            if stats.get("outlier_count_iqr", 0) > 0:
                anomalies.append(f"列 `{col}` 检测到 {stats['outlier_count_iqr']} 个 Tukey 1.5×IQR 异常候选值（默认保留标记）。")
            if info["counts"]["true_zero"] > 0:
                anomalies.append(f"列 `{col}` 含 {info['counts']['true_zero']} 个真实零值（true_zero，已受保护保留，绝不当作缺失）。")
            if info["counts"]["missing"] > 0:
                anomalies.append(f"列 `{col}` 含 {info['counts']['missing']} 个缺失/空单元格（绝不转成 0）。")
            if info["counts"]["not_detected"] > 0:
                anomalies.append(f"列 `{col}` 含 {info['counts']['not_detected']} 个未检出（ND/BDL/LOD）记录。")
            if info["counts"]["sentinel_numeric"] > 0:
                anomalies.append(f"列 `{col}` 含 {info['counts']['sentinel_numeric']} 个哨兵值（如 -999/-9999）。")
            if info["counts"]["below_detection"] > 0:
                anomalies.append(f"列 `{col}` 含 {info['counts']['below_detection']} 个低于检出限/删失表达式。")
        elif info["kind"] == "categorical" and info["unique_count"] > 8:
            anomalies.append(f"分类列 `{col}` 基数较高（{info['unique_count']} 类 > 8），建议 Top-K 聚合或分面。")
        col_profiles.append(entry)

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

    ambiguities = detect_ambiguities(col_profiles, rows)
    return {
        "source": meta,
        "row_count": row_count,
        "column_count": len(columns),
        "duplicate_rows": dup_count,
        "columns": col_profiles,
        "anomalies": anomalies,
        "ambiguities": ambiguities,
        "recommended_charts": recommend_charts(col_profiles, row_count, rows=rows),
    }


def init_partial_result(case_json_path: Optional[Path], out_path: Path, report: Dict[str, Any]) -> None:
    """尽早写入诚实的 partial result.json 骨架，保留原始 case_id 与全部 output_contract 键。"""
    case_data: Dict[str, Any] = {}
    if case_json_path and case_json_path.exists():
        try:
            raw_txt, _ = vc.decode_text_safe(case_json_path)
            case_data = vc.json.loads(raw_txt)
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
        {
            "path": ds["source"]["path"],
            "table": ds["source"].get("table"),
            "encoding": ds["source"].get("encoding"),
            "sha256": ds["source"]["sha256"],
        }
        for ds in report.get("datasets", [])
    ]
    skeleton["uncertainty"] = [
        "阶段 1 已完成只读探查，尚未生成最终图件、图注与独立核验报告。",
    ]
    for ds in report.get("datasets", []):
        for ew in ds["source"].get("encoding_warnings", []):
            skeleton["uncertainty"].append(f"[{Path(ds['source']['path']).name}] {ew}")
    if not report.get("environment", {}).get("packages", {}).get("matplotlib", False):
        skeleton["uncertainty"].append("当前环境未检测到 matplotlib，后续将使用纯标准库 SVG 引擎兜底导出。")
    skeleton["change_records"] = [
        {"stage": "inspect", "action": "read_only_profile", "dataset_count": len(report.get("datasets", []))}
    ]
    vc.save_json(out_path, skeleton)


def inspect_directory(input_dir: Path) -> Dict[str, Any]:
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
            raw_txt, _ = vc.decode_text_safe(case_json)
            cobj = vc.json.loads(raw_txt)
            contract = cobj.get("output_contract")
            ckeys = list(contract.keys()) if isinstance(contract, dict) else (contract if isinstance(contract, list) else [])
            case_summary = {
                "case_id": cobj.get("case_id", cobj.get("id")),
                "has_output_contract": "output_contract" in cobj,
                "output_contract_keys": ckeys,
            }
        except Exception as exc:
            case_summary = {"error": str(exc)}

    return {
        "schema_version": "2.0",
        "input_dir": str(input_dir),
        "environment": probe_environment(),
        "case_summary": case_summary,
        "sqlite_catalog": sqlite_catalog,
        "datasets": datasets,
        "other_files": other_files,
    }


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

    report = inspect_directory(input_dir)
    vc.save_json(Path(args.out), report)
    case_json = input_dir / "case.json"
    if args.init_result:
        init_partial_result(case_json if case_json.exists() else None, Path(args.init_result), report)

    print(f"[OK] 探查完成：{len(report['datasets'])} 个数据表，{len(report['sqlite_catalog'])} 个 SQLite 库，已写入 {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
