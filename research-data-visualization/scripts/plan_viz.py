#!/usr/bin/env python3
"""阶段 2：声明式 viz_spec.json 生成、图表反模式拦截与色盲/灰度定量审计。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import viz_common as vc

VALID_CHART_TYPES = {
    "scatter",
    "scatter_regression",
    "box_jitter",
    "histogram",
    "summary_bar",
    "line_trend",
    "corr_heatmap",
}
VALID_REG_MODES = {"none", "pooled", "per_group", "both"}
VALID_ERROR_BARS = {"ci95", "sd", "se", "iqr", "none"}


def build_spec_from_inspection(
    inspection: Dict[str, Any],
    dataset_index: int = 0,
    journal: str = "nature",
    column_layout: str = "double",
    palette: str = "okabe_ito",
    error_bar: str = "ci95",
    max_panels: int = 4,
) -> Dict[str, Any]:
    datasets = inspection.get("datasets", [])
    if not datasets:
        raise ValueError("inspection_report.json 中未发现可用数据表。")
    if dataset_index < 0 or dataset_index >= len(datasets):
        raise IndexError(f"dataset_index={dataset_index} 越界（共 {len(datasets)} 个表）。")
    ds = datasets[dataset_index]
    src = ds["source"]
    recs = ds.get("recommended_charts", [])[:max_panels]

    panels: List[Dict[str, Any]] = []
    letters = "ABCDEFGH"
    for i, rec in enumerate(recs):
        pid = letters[i] if i < len(letters) else f"P{i + 1}"
        ct = rec["chart_type"]
        panel: Dict[str, Any] = {
            "panel_id": pid,
            "chart_type": ct,
            "title": {
                "line_trend": f"{rec.get('y')} 随 {rec.get('x')} 的变化趋势",
                "scatter_regression": f"{rec.get('x')} 与 {rec.get('y')} 的线性关系",
                "box_jitter": f"不同 {rec.get('x')} 组间的 {rec.get('y')} 分布",
                "corr_heatmap": "多变量 Pearson 相关系数矩阵",
                "histogram": f"{rec.get('x')} 分布直方图与密度估计",
            }.get(ct, f"面板 {pid}"),
            "rationale": rec.get("rationale", ""),
            "rejected_alternatives": rec.get("rejected_alternatives", []),
        }
        if ct == "corr_heatmap":
            panel["columns"] = rec["columns"]
            panel["x_label"] = ""
            panel["y_label"] = ""
            panel["x_unit"] = ""
            panel["y_unit"] = ""
        elif ct == "histogram":
            panel["x"] = rec["x"]
            panel["x_label"] = rec["x"]
            panel["y_label"] = "频数 / 密度"
            panel["x_unit"] = rec.get("x_unit") or vc.infer_unit_from_colname(rec["x"])
            panel["y_unit"] = "count"
            panel["x_scale"] = "linear"
            panel["y_scale"] = "linear"
        else:
            panel["x"] = rec["x"]
            panel["y"] = rec["y"]
            if rec.get("hue"):
                panel["hue"] = rec["hue"]
            panel["x_label"] = rec["x"]
            panel["y_label"] = rec["y"]
            panel["x_unit"] = rec.get("x_unit") or vc.infer_unit_from_colname(rec["x"])
            panel["y_unit"] = rec.get("y_unit") or vc.infer_unit_from_colname(rec["y"])
            panel["x_scale"] = "linear"
            panel["y_scale"] = "linear"
            if ct in ("scatter", "scatter_regression"):
                panel["regression_mode"] = "pooled"
            if ct == "summary_bar":
                panel["y_baseline"] = 0
                panel["error_bar"] = error_bar
        panels.append(panel)

    src_name = Path(src["path"]).stem
    if src.get("table"):
        src_name = f"{src_name}_{src['table']}"

    spec = {
        "schema_version": "1.0",
        "figure_id": f"fig_{src_name}",
        "title": f"科研数据可视化：{src_name}",
        "subtitle": "",
        "language": "zh-en",
        "source": {
            "path": src["path"],
            "format": src.get("format", "auto"),
            "table": src.get("table"),
            "sql": None,
            "expected_sha256": src.get("sha256"),
            "missing_tokens": sorted(vc.DEFAULT_MISSING_TOKENS),
            "units": {},
        },
        "journal": journal,
        "column_layout": column_layout,
        "palette": palette,
        "diverging_palette": "rdbu_cvd",
        "sequential_palette": "viridis",
        "formats": ["svg", "png", "pdf"],
        "dpi": 300,
        "panel_labels": len(panels) > 1,
        "show_grid": True,
        "alpha": 0.78,
        "font_family": "auto",
        "statistical_notes": {
            "error_bar": error_bar,
            "multiple_testing": "bh_fdr",
            "alpha_level": 0.05,
        },
        "panels": panels,
        "notes": {
            "data_provenance": f"源文件：{src['path']}（编码：{src.get('encoding', 'sqlite')}，SHA256: {src.get('sha256', '')[:12]}...）",
            "limitations": list(src.get("encoding_warnings", [])),
        },
    }
    return spec


def parse_task_hints(input_dir: Path) -> Dict[str, Any]:
    """从 /input/case.json 与 task.md 读取期刊/栏宽/误差棒提示（仅作配置偏好，绝不猜数据）。"""
    hints: Dict[str, Any] = {"journal": "nature", "layout": "double", "error_bar": "ci95", "palette": "okabe_ito"}
    texts: List[str] = []
    for fname in ("case.json", "task.md"):
        fp = input_dir / fname
        if fp.exists():
            try:
                t, _ = vc.decode_text_safe(fp)
                texts.append(t)
            except Exception:
                continue
    blob = "\n".join(texts).lower()
    import re
    for jkey, pattern in (
        ("science", r"\bscience\b(?!\s+(?:playground|benchmark|visualization|data|analysis))|aaas"),
        ("cell", r"\bcell\s+(?:press|journal|format|单栏|双栏)|\bcell\b(?=\s*期刊)"),
        ("pnas", r"\bpnas\b"),
        ("acs", r"\bacs\b|american chemical society"),
        ("ieee", r"\bieee\b"),
        ("cn_core", r"中文核心|中文期刊|国标"),
    ):
        if re.search(pattern, blob):
            hints["journal"] = jkey
            break
    if "单栏" in blob or "single column" in blob or "single-column" in blob:
        hints["layout"] = "single"
    if "standard error" in blob or "标准误" in blob:
        hints["error_bar"] = "se"
    elif "standard deviation" in blob or "标准差" in blob:
        hints["error_bar"] = "sd"
    elif "interquartile" in blob or "四分位距" in blob:
        hints["error_bar"] = "iqr"
    return hints


def audit_spec(spec: Dict[str, Any], skill_dir: Optional[Path] = None) -> Dict[str, Any]:
    """对 viz_spec.json 执行硬性反模式拦截、期刊规格审查与色盲/灰度定量审计。"""
    palettes, journals = vc.load_references(skill_dir)
    errors: List[str] = []
    warnings: List[str] = []

    jkey = spec.get("journal", "nature")
    jmap = journals.get("journals", {})
    if jkey not in jmap:
        errors.append(f"未知期刊预设 '{jkey}'，可选：{list(jmap.keys())}")
        jspec = jmap.get("nature", {})
    else:
        jspec = jmap[jkey]

    layout = spec.get("column_layout", "double")
    if layout not in jspec.get("widths_mm", {"single": 89, "medium": 136, "double": 183}):
        errors.append(f"未知栏宽布局 '{layout}'，可选：single / medium / double")

    dpi = int(spec.get("dpi", 300))
    if dpi < jspec.get("min_dpi_color", 300):
        errors.append(f"目标 DPI={dpi} 低于 {jspec.get('name')} 最低要求 {jspec.get('min_dpi_color')}。")

    # 配色审核
    pal_name = str(spec.get("palette", "okabe_ito")).lower()
    banned = {b.lower() for b in palettes.get("banned", [])}
    if pal_name in banned:
        errors.append(f"禁用彩虹色标 '{pal_name}'，请改用 okabe_ito / tol_bright / tol_muted。")
        cat_colors = palettes["categorical"]["okabe_ito"]["colors"]
    elif pal_name not in palettes.get("categorical", {}):
        errors.append(f"未知分类色板 '{pal_name}'，可选：{list(palettes['categorical'].keys())}")
        cat_colors = palettes["categorical"]["okabe_ito"]["colors"]
    else:
        cat_colors = palettes["categorical"][pal_name]["colors"]

    div_name = str(spec.get("diverging_palette", "rdbu_cvd")).lower()
    if div_name in banned:
        errors.append(f"禁用发散彩虹色标 '{div_name}'，请改用 rdbu_cvd 或 puor_cvd。")
    seq_name = str(spec.get("sequential_palette", "viridis")).lower()
    if seq_name in banned:
        errors.append(f"禁用顺序彩虹色标 '{seq_name}'，请改用 viridis 或 cividis。")

    # 统计误差棒说明审核
    global_eb = str(spec.get("statistical_notes", {}).get("error_bar", "")).lower()
    if global_eb not in VALID_ERROR_BARS:
        errors.append(f"必须显式声明 error_bar（可选：{sorted(VALID_ERROR_BARS)}），当前为 '{global_eb}'。")

    # 读取真实数据做字段、基数、极小样本与对数轴检查
    src_cfg = spec.get("source", {})
    src_path = Path(src_cfg.get("path", ""))
    columns: List[str] = []
    rows: List[Dict[str, Any]] = []
    if src_path.exists():
        columns, rows, meta = vc.load_table(
            src_path,
            fmt=src_cfg.get("format", "auto"),
            table=src_cfg.get("table"),
            sql=src_cfg.get("sql"),
        )
        exp_sha = src_cfg.get("expected_sha256")
        if exp_sha and meta["sha256"] != exp_sha:
            errors.append(f"源文件 SHA256 不一致：期望 {exp_sha[:12]}，实际 {meta['sha256'][:12]}。")
    else:
        warnings.append(f"数据源文件暂不存在（仅完成静态规格审查）：{src_path}")

    max_hue_groups = 1
    panels = spec.get("panels", [])
    if not panels:
        errors.append("panels 不能为空，至少需要 1 个图表面板。")

    missing_tokens = src_cfg.get("missing_tokens", vc.DEFAULT_MISSING_TOKENS)
    for p in panels:
        pid = p.get("panel_id", "?")
        ct = p.get("chart_type")
        if ct not in VALID_CHART_TYPES:
            errors.append(f"面板 {pid}: 不支持的 chart_type='{ct}'。")
            continue
        if ct in ("scatter", "scatter_regression"):
            rmode = str(p.get("regression_mode", "pooled")).lower()
            if rmode not in VALID_REG_MODES:
                errors.append(f"面板 {pid}: 不支持的 regression_mode='{rmode}'，可选：{sorted(VALID_REG_MODES)}。")
        if ct == "summary_bar":
            baseline = p.get("y_baseline", 0)
            if baseline != 0:
                errors.append(f"面板 {pid}: 柱状图基线必须为 0（检测到 y_baseline={baseline}），禁止截断纵轴。")
            eb = str(p.get("error_bar", global_eb)).lower()
            if eb not in VALID_ERROR_BARS or eb == "none":
                warnings.append(f"面板 {pid}: summary_bar 建议显式开启误差棒（ci95/sd/se/iqr）并写清定义。")
        if p.get("x_scale") == "log" or p.get("y_scale") == "log":
            for axis_k, scale_k in (("x", "x_scale"), ("y", "y_scale")):
                if p.get(scale_k) == "log" and rows and p.get(axis_k) in columns:
                    vals, _ = vc.extract_numeric_column(rows, p[axis_k], missing_tokens)
                    if any(v <= 0 for v in vals):
                        errors.append(f"面板 {pid}: {axis_k} 轴设置为 log 但列 `{p[axis_k]}` 含 <=0 值，拒绝直接取对数。")

        # 检查缺少单位提醒
        if ct not in ("corr_heatmap",):
            if not p.get("x_unit") and ct in ("scatter_regression", "histogram"):
                warnings.append(f"面板 {pid}: X 轴 `{p.get('x')}` 未指定单位 x_unit（如为无量纲请填写 dimensionless）。")
            if not p.get("y_unit") and ct in ("scatter_regression", "box_jitter", "summary_bar", "line_trend"):
                warnings.append(f"面板 {pid}: Y 轴 `{p.get('y')}` 未指定单位 y_unit（如为无量纲请填写 dimensionless）。")

        if columns:
            if ct == "corr_heatmap":
                req = p.get("columns", [])
                bad = [c for c in req if c not in columns]
                if bad:
                    errors.append(f"面板 {pid}: corr_heatmap 引用了不存在的列 {bad}。")
                if len(req) < 2:
                    errors.append(f"面板 {pid}: corr_heatmap 至少需要 2 个数值列。")
            elif ct == "histogram":
                if p.get("x") not in columns:
                    errors.append(f"面板 {pid}: 列 `{p.get('x')}` 不存在。")
            else:
                for k in ("x", "y"):
                    if p.get(k) not in columns:
                        errors.append(f"面板 {pid}: 列 `{p.get(k)}` 不存在。")
                if p.get("hue") and p["hue"] not in columns:
                    errors.append(f"面板 {pid}: 分组列 `{p.get('hue')}` 不存在。")

                # 检查高基数与极小样本（NULL/空值不计作伪分组）
                group_col = p.get("hue") if p.get("hue") else (p.get("x") if ct in ("box_jitter", "summary_bar") else None)
                if group_col and group_col in columns:
                    groups: Dict[str, int] = {}
                    for r in rows:
                        raw_g = r.get(group_col)
                        if vc.is_missing_group_value(raw_g, missing_tokens):
                            continue
                        gval = str(raw_g).strip()
                        groups[gval] = groups.get(gval, 0) + 1
                    n_groups = len(groups)
                    max_hue_groups = max(max_hue_groups, n_groups)
                    if n_groups > len(cat_colors):
                        warnings.append(f"面板 {pid}: 分组 `{group_col}` 含 {n_groups} 类，超过色板容量 {len(cat_colors)}，建议 Top-K 聚合或分面。")
                    if groups and min(groups.values()) < 10 and ct == "box_jitter":
                        warnings.append(f"面板 {pid}: 最小分组 n={min(groups.values())} < 10，箱线图四分位数不稳定，渲染器将自动突出全部个体数据点。")
                if ct == "scatter_regression" and len(rows) > 500:
                    warnings.append(f"面板 {pid}: 样本数 n={len(rows)} > 500，散点可能重叠，已建议降低 alpha 至 <= 0.55。")

    palette_audit = vc.audit_categorical_palette(cat_colors, n_used=min(len(cat_colors), max(2, max_hue_groups)))
    seq_stops = palettes.get("sequential", {}).get(seq_name, {}).get("stops", ["#440154", "#FDE725"])
    seq_audit = vc.audit_sequential_palette(seq_stops)
    warnings.extend(palette_audit.get("warnings", []))

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "journal_spec": jspec,
        "palette_audit": palette_audit,
        "sequential_palette_audit": seq_audit,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="生成或校验声明式 viz_spec.json")
    ap.add_argument("--inspection", help="阶段 1 生成的 inspection_report.json")
    ap.add_argument("--dataset-index", type=int, default=0, help="多表时选择的数据表索引（默认 0）")
    ap.add_argument("--out", help="输出 viz_spec.json 路径")
    ap.add_argument("--validate", help="只校验已有 viz_spec.json")
    ap.add_argument("--audit-out", help="可选：保存审计报告 JSON")
    ap.add_argument("--journal", default="nature", help="期刊规格预设（默认 nature）")
    ap.add_argument("--layout", default="double", choices=["single", "medium", "double"], help="栏宽布局")
    ap.add_argument("--palette", default="okabe_ito", help="分类色板（默认 okabe_ito）")
    ap.add_argument("--error-bar", default="ci95", choices=sorted(VALID_ERROR_BARS), help="误差棒定义")
    ap.add_argument("--max-panels", type=int, default=4, help="自动生成最大面板数")
    args = ap.parse_args()

    if args.validate:
        spec = vc.load_json(Path(args.validate))
        audit = audit_spec(spec)
        if args.audit_out:
            vc.save_json(Path(args.audit_out), audit)
        if not audit["valid"]:
            print(f"[FAIL] 规格校验失败：{audit['errors']}", file=sys.stderr)
            return 1
        print(f"[OK] 规格校验通过（{len(audit['warnings'])} 条提示）；CVD 审计={audit['palette_audit']['status']}")
        for w in audit["warnings"]:
            print(f"  [WARN] {w}")
        return 0

    if not args.inspection or not args.out:
        print("[ERROR] 请提供 --inspection 与 --out，或使用 --validate。", file=sys.stderr)
        return 2

    inspection = vc.load_json(Path(args.inspection))
    spec = build_spec_from_inspection(
        inspection,
        dataset_index=args.dataset_index,
        journal=args.journal,
        column_layout=args.layout,
        palette=args.palette,
        error_bar=args.error_bar,
        max_panels=args.max_panels,
    )
    audit = audit_spec(spec)
    vc.save_json(Path(args.out), spec)
    if args.audit_out:
        vc.save_json(Path(args.audit_out), audit)
    print(f"[OK] 已生成 {args.out}（{len(spec['panels'])} 个面板，valid={audit['valid']}，warnings={len(audit['warnings'])}）")
    for w in audit["warnings"]:
        print(f"  [WARN] {w}")
    return 0 if audit["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
