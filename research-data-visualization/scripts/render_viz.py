#!/usr/bin/env python3
"""阶段 3：双后端科研数据可视化渲染引擎（matplotlib + 纯标准库矢量 SVG 兜底）。"""

from __future__ import annotations

import argparse
import html
import importlib.util
import json
import math
import random
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plan_viz as pv
import viz_common as vc

ERROR_BAR_LABELS = {
    "ci95": ("95% 置信区间（t 分布）", "95% confidence interval (t-distribution)"),
    "sd": ("标准差（SD, ddof=1）", "standard deviation (SD, ddof=1)"),
    "se": ("标准误（SE = SD/√n）", "standard error of the mean (SE = SD/√n)"),
    "iqr": ("四分位距（IQR, Q1–Q3）", "interquartile range (IQR, Q1–Q3)"),
    "none": ("无误差棒", "none"),
}

SHAPES = ["circle", "square", "triangle", "diamond", "cross", "plus"]


def _axis_title(label: str, unit: str) -> str:
    if not unit:
        return label
    if unit.lower() == "dimensionless":
        return f"{label} (dimensionless)"
    return f"{label} ({unit})"


def _svg_esc(s: Any) -> str:
    return html.escape(str(s), quote=True)


def _compute_panel_data(
    panel: Dict[str, Any],
    rows: Sequence[Dict[str, Any]],
    missing_tokens: Sequence[str],
    global_error_bar: str,
    alpha_level: float,
) -> Dict[str, Any]:
    """基于源数据严格计算每个面板所需的所有统计量与绘制数据（唯一事实来源）。"""
    ct = panel["chart_type"]
    pid = panel["panel_id"]
    out: Dict[str, Any] = {
        "panel_id": pid,
        "chart_type": ct,
        "title": panel.get("title", f"Panel {pid}"),
        "x_label": _axis_title(panel.get("x_label", panel.get("x", "")), panel.get("x_unit", "")),
        "y_label": _axis_title(panel.get("y_label", panel.get("y", "")), panel.get("y_unit", "")),
        "x_unit": panel.get("x_unit", ""),
        "y_unit": panel.get("y_unit", ""),
        "x_scale": panel.get("x_scale", "linear"),
        "y_scale": panel.get("y_scale", "linear"),
        "rationale": panel.get("rationale", ""),
        "rejected_alternatives": panel.get("rejected_alternatives", []),
        "error_bar": str(panel.get("error_bar", global_error_bar)).lower(),
        "excluded_missing": 0,
        "excluded_sentinel": 0,
        "warnings": [],
    }

    if ct in ("scatter", "scatter_regression"):
        xc, yc, hc = panel["x"], panel["y"], panel.get("hue")
        reg_mode = str(panel.get("regression_mode", "pooled")).lower()
        points = []
        xs, ys = [], []
        groups: Dict[str, List[Tuple[float, float]]] = {}
        tz_x = tz_y = 0
        mb = {"empty_or_na": 0, "not_detected": 0, "below_detection": 0, "sentinel_numeric": 0, "non_numeric_text": 0}
        for r in rows:
            xk, xv = vc.classify_value(r.get(xc), missing_tokens)
            yk, yv = vc.classify_value(r.get(yc), missing_tokens)
            if xk == "sentinel_numeric" or yk == "sentinel_numeric":
                out["excluded_sentinel"] += 1
                mb["sentinel_numeric"] += 1
                continue
            if xk not in ("numeric", "true_zero") or yk not in ("numeric", "true_zero"):
                out["excluded_missing"] += 1
                if xk == "not_detected" or yk == "not_detected":
                    mb["not_detected"] += 1
                elif xk == "below_detection" or yk == "below_detection":
                    mb["below_detection"] += 1
                elif xk == "text" or yk == "text":
                    mb["non_numeric_text"] += 1
                else:
                    mb["empty_or_na"] += 1
                continue
            assert xv is not None and yv is not None
            if xk == "true_zero":
                tz_x += 1
            if yk == "true_zero":
                tz_y += 1
            if hc:
                raw_g = r.get(hc)
                grp = "(missing)" if vc.is_missing_group_value(raw_g, missing_tokens) else str(raw_g).strip()
            else:
                grp = "All"
            points.append({"x": xv, "y": yv, "group": grp})
            xs.append(xv)
            ys.append(yv)
            groups.setdefault(grp, []).append((xv, yv))
        reg = vc.ols_regression(xs, ys) if reg_mode in ("pooled", "both") else {"n": len(xs), "valid": False, "ci_band_status": "skipped (regression_mode=none/per_group)"}
        reg_by_group: Dict[str, Any] = {}
        if reg_mode in ("per_group", "both"):
            for gname, gpts in groups.items():
                gx = [pt[0] for pt in gpts]
                gy = [pt[1] for pt in gpts]
                gp = vc.pearson_corr(gx, gy)
                gr = vc.ols_regression(gx, gy)
                reg_by_group[gname] = {
                    "n": len(gx),
                    "r": gp.get("r"),
                    "p_corr": gp.get("p"),
                    "slope": gr.get("slope"),
                    "intercept": gr.get("intercept"),
                    "r2": gr.get("r2"),
                    "p_slope": gr.get("p_slope"),
                    "valid": gr.get("valid", False),
                    "ci_band_status": gr.get("ci_band_status", "undefined"),
                }
        pear = vc.pearson_corr(xs, ys)
        spear = vc.spearman_corr(xs, ys)
        out.update({
            "chart_type": "scatter_regression",
            "regression_mode": reg_mode,
            "n_valid": len(xs),
            "true_zero_count": tz_x + tz_y,
            "true_zero_x": tz_x,
            "true_zero_y": tz_y,
            "missing_breakdown": mb,
            "x_col": xc,
            "y_col": yc,
            "hue_col": hc,
            "groups": list(groups.keys()),
            "points": points,
            "regression": reg,
            "regression_by_group": reg_by_group,
            "pearson": pear,
            "spearman": spear,
            "x_stats": vc.descriptive_stats(xs),
            "y_stats": vc.descriptive_stats(ys),
        })
        if len(xs) > 500:
            out["warnings"].append(f"样本量 n={len(xs)} 较大，已自动下调散点透明度避免过密遮挡。")

    elif ct in ("box_jitter", "summary_bar"):
        xc, yc = panel["x"], panel["y"]
        grouped: Dict[str, List[float]] = {}
        seen_groups: List[str] = []
        tz_by_group: Dict[str, int] = {}
        tz_total = 0
        mb = {"empty_or_na": 0, "not_detected": 0, "below_detection": 0, "sentinel_numeric": 0, "non_numeric_text": 0, "missing_group_key": 0}
        for r in rows:
            raw_g = r.get(xc)
            if vc.is_missing_group_value(raw_g, missing_tokens):
                out["excluded_missing"] += 1
                mb["missing_group_key"] += 1
                continue
            gval = str(raw_g).strip()
            if gval not in seen_groups:
                seen_groups.append(gval)
            yk, yv = vc.classify_value(r.get(yc), missing_tokens)
            if yk == "sentinel_numeric":
                out["excluded_sentinel"] += 1
                mb["sentinel_numeric"] += 1
                continue
            if yk not in ("numeric", "true_zero"):
                out["excluded_missing"] += 1
                if yk == "not_detected":
                    mb["not_detected"] += 1
                elif yk == "below_detection":
                    mb["below_detection"] += 1
                elif yk == "text":
                    mb["non_numeric_text"] += 1
                else:
                    mb["empty_or_na"] += 1
                continue
            assert yv is not None
            grouped.setdefault(gval, []).append(yv)
            if yk == "true_zero":
                tz_total += 1
                tz_by_group[gval] = tz_by_group.get(gval, 0) + 1
        empty_only_missing = [g for g in seen_groups if g not in grouped]
        group_names = list(grouped.keys())
        group_stats = {}
        raw_groups = []
        small_n_groups = []
        for g in group_names:
            vals = grouped[g]
            st = vc.descriptive_stats(vals)
            st["true_zero_count"] = tz_by_group.get(g, 0)
            group_stats[g] = st
            raw_groups.append(vals)
            if st["n"] < 10:
                small_n_groups.append(f"{g}(n={st['n']})")
        if len(group_names) == 2:
            test_res = vc.welch_t_test(raw_groups[0], raw_groups[1])
        elif len(group_names) > 2:
            test_res = vc.one_way_anova(raw_groups)
        else:
            test_res = {"valid": False, "reason": "仅含 1 个有效分组，不执行组间显著性检验。"}
        kw_res = vc.kruskal_wallis(raw_groups) if len(group_names) >= 2 else {"valid": False, "reason": "有效分组不足 2 组"}
        pairwise_tests = vc.pairwise_welch_fdr(grouped) if len(group_names) >= 2 else []
        dunn_tests = vc.dunn_pairwise_holm(grouped) if len(group_names) >= 2 else []
        if small_n_groups and ct == "box_jitter":
            out["warnings"].append(f"以下分组样本量 n < 10：{', '.join(small_n_groups)}；已突出全部个体数据点。")
        if empty_only_missing:
            out["warnings"].append(f"分组 {empty_only_missing} 的全部数值均为缺失/ND/哨兵（未转成 0，已显式保留记录）。")
        out.update({
            "n_valid": sum(len(v) for v in raw_groups),
            "true_zero_count": tz_total,
            "missing_breakdown": mb,
            "empty_groups_with_only_missing": empty_only_missing,
            "x_col": xc,
            "y_col": yc,
            "groups": group_names,
            "group_values": grouped,
            "group_stats": group_stats,
            "test_result": test_res,
            "kruskal_wallis": kw_res,
            "pairwise_tests": pairwise_tests,
            "dunn_pairwise_holm": dunn_tests,
            "y_baseline": 0.0 if ct == "summary_bar" else None,
        })

    elif ct == "histogram":
        xc = panel["x"]
        vals, counts = vc.extract_numeric_column(rows, xc, missing_tokens)
        out["excluded_missing"] = counts["missing"] + counts["not_detected"] + counts["below_detection"] + counts["non_numeric_text"]
        out["excluded_sentinel"] = counts["sentinel_numeric"]
        out["true_zero_count"] = counts["true_zero"]
        out["missing_breakdown"] = {
            "empty_or_na": counts["missing"],
            "not_detected": counts["not_detected"],
            "below_detection": counts["below_detection"],
            "sentinel_numeric": counts["sentinel_numeric"],
            "non_numeric_text": counts["non_numeric_text"],
        }
        st = vc.descriptive_stats(vals)
        bins: List[Dict[str, Any]] = []
        kde_curve: List[Tuple[float, float]] = []
        if vals:
            vmin, vmax = min(vals), max(vals)
            if vmin == vmax:
                bins = [{"x0": vmin - 0.5, "x1": vmax + 0.5, "count": len(vals), "density": 1.0}]
            else:
                iqr = st.get("iqr", 0.0)
                if iqr > 0 and len(vals) >= 4:
                    h_fd = 2.0 * iqr / (len(vals) ** (1.0 / 3.0))
                    k = int(math.ceil((vmax - vmin) / h_fd)) if h_fd > 0 else 10
                    k = max(5, min(30, k))
                else:
                    k = max(5, min(25, int(math.ceil(math.log2(len(vals)) + 1))))
                width = (vmax - vmin) / k
                bcounts = [0] * k
                for v in vals:
                    idx = min(int((v - vmin) / width), k - 1)
                    bcounts[idx] += 1
                for i in range(k):
                    x0 = vmin + i * width
                    x1 = x0 + width
                    bins.append({
                        "x0": round(x0, 6),
                        "x1": round(x1, 6),
                        "count": bcounts[i],
                        "density": round(bcounts[i] / (len(vals) * width), 6),
                    })
                # 高斯核密度估计（Silverman 带宽）
                sd = st.get("sd", 0.0)
                if sd > 0 and len(vals) >= 5:
                    bw = 1.06 * sd * (len(vals) ** (-0.2))
                    if bw > 0:
                        steps = 60
                        for i in range(steps + 1):
                            gx = vmin + (vmax - vmin) * i / steps
                            dens = sum(math.exp(-0.5 * ((gx - v) / bw) ** 2) for v in vals) / (len(vals) * bw * math.sqrt(2.0 * math.pi))
                            kde_curve.append((round(gx, 6), round(dens, 6)))
        out.update({
            "n_valid": len(vals),
            "x_col": xc,
            "stats": st,
            "bins": bins,
            "kde_curve": kde_curve,
            "value_counts": counts,
        })

    elif ct == "line_trend":
        xc, yc, hc = panel["x"], panel["y"], panel.get("hue")
        series: Dict[str, List[Tuple[str, Optional[float], float]]] = {}
        x_order: List[str] = []
        x_seen = set()
        tz_total = 0
        mb = {"empty_or_na": 0, "not_detected": 0, "below_detection": 0, "sentinel_numeric": 0, "non_numeric_text": 0}
        for r in rows:
            raw_x = r.get(xc)
            yk, yv = vc.classify_value(r.get(yc), missing_tokens)
            if yk == "sentinel_numeric":
                out["excluded_sentinel"] += 1
                mb["sentinel_numeric"] += 1
                continue
            if vc.is_missing_group_value(raw_x, missing_tokens) or yk not in ("numeric", "true_zero"):
                out["excluded_missing"] += 1
                if yk == "not_detected":
                    mb["not_detected"] += 1
                elif yk == "below_detection":
                    mb["below_detection"] += 1
                elif yk == "text":
                    mb["non_numeric_text"] += 1
                else:
                    mb["empty_or_na"] += 1
                continue
            assert yv is not None
            if yk == "true_zero":
                tz_total += 1
            xlabel = str(raw_x).strip()
            xk, xv = vc.classify_value(raw_x, missing_tokens)
            xnum = xv if xk in ("numeric", "true_zero") else None
            if xlabel not in x_seen:
                x_seen.add(xlabel)
                x_order.append(xlabel)
            if hc:
                raw_g = r.get(hc)
                grp = "(missing)" if vc.is_missing_group_value(raw_g, missing_tokens) else str(raw_g).strip()
            else:
                grp = "All"
            series.setdefault(grp, []).append((xlabel, xnum, yv))
        # 对每个分组按 X 聚合均值与 CI95
        aggregated: Dict[str, List[Dict[str, Any]]] = {}
        for grp, pts in series.items():
            by_x: Dict[str, Tuple[Optional[float], List[float]]] = {}
            for xl, xn, yv in pts:
                if xl not in by_x:
                    by_x[xl] = (xn, [])
                by_x[xl][1].append(yv)
            items = []
            for xl, (xn, yvals) in by_x.items():
                st = vc.descriptive_stats(yvals)
                items.append({
                    "x_label": xl,
                    "x_num": xn,
                    "n": st["n"],
                    "mean": st["mean"],
                    "sd": st["sd"],
                    "se": st["se"],
                    "ci95_low": st["ci95_low"],
                    "ci95_high": st["ci95_high"],
                })
            if all(it["x_num"] is not None for it in items):
                items.sort(key=lambda it: it["x_num"])
            else:
                items.sort(key=lambda it: it["x_label"])
            aggregated[grp] = items
        out.update({
            "n_valid": sum(len(pts) for pts in series.values()),
            "true_zero_count": tz_total,
            "missing_breakdown": mb,
            "x_col": xc,
            "y_col": yc,
            "hue_col": hc,
            "groups": list(aggregated.keys()),
            "series": aggregated,
        })

    elif ct == "corr_heatmap":
        cols = list(panel["columns"])
        n_cols = len(cols)
        tz_counts: Dict[str, int] = {}
        miss_counts: Dict[str, int] = {}
        for c in cols:
            _, cc = vc.extract_numeric_column(rows, c, missing_tokens)
            tz_counts[c] = cc["true_zero"]
            miss_counts[c] = cc["missing"] + cc["not_detected"] + cc["below_detection"] + cc["sentinel_numeric"] + cc["non_numeric_text"]
        complete_n = 0
        for r in rows:
            if all(vc.classify_value(r.get(c), missing_tokens)[0] in ("numeric", "true_zero") for c in cols):
                complete_n += 1
        matrix_r: List[List[Optional[float]]] = []
        matrix_p: List[List[Optional[float]]] = []
        matrix_n: List[List[int]] = []
        for i, c1 in enumerate(cols):
            rr, rp, rn = [], [], []
            for j, c2 in enumerate(cols):
                xs, ys = [], []
                for r in rows:
                    k1, v1 = vc.classify_value(r.get(c1), missing_tokens)
                    k2, v2 = vc.classify_value(r.get(c2), missing_tokens)
                    if k1 in ("numeric", "true_zero") and k2 in ("numeric", "true_zero"):
                        assert v1 is not None and v2 is not None
                        xs.append(v1)
                        ys.append(v2)
                if i == j:
                    rr.append(1.0)
                    rp.append(0.0)
                    rn.append(len(xs))
                else:
                    res = vc.pearson_corr(xs, ys)
                    rr.append(res["r"])
                    rp.append(res["p"])
                    rn.append(res["n"])
            matrix_r.append(rr)
            matrix_p.append(rp)
            matrix_n.append(rn)
        # BH-FDR 对上三角 p 值校正
        tri_idx = []
        tri_p = []
        for i in range(n_cols):
            for j in range(i + 1, n_cols):
                if matrix_p[i][j] is not None:
                    tri_idx.append((i, j))
                    tri_p.append(matrix_p[i][j])
        tri_q = vc.bh_fdr(tri_p)
        matrix_q: List[List[Optional[float]]] = [[None] * n_cols for _ in range(n_cols)]
        for (i, j), q in zip(tri_idx, tri_q):
            matrix_q[i][j] = q
            matrix_q[j][i] = q
        all_pair_n = [matrix_n[i][j] for i in range(n_cols) for j in range(i + 1, n_cols)]
        out.update({
            "n_valid": complete_n,
            "total_rows": len(rows),
            "complete_case_n": complete_n,
            "min_pair_n": min(all_pair_n) if all_pair_n else complete_n,
            "max_pair_n": max(all_pair_n) if all_pair_n else complete_n,
            "true_zero_count": sum(tz_counts.values()),
            "true_zero_counts": tz_counts,
            "missing_counts_by_col": miss_counts,
            "excluded_missing": len(rows) - complete_n,
            "columns": cols,
            "matrix_r": matrix_r,
            "matrix_p": matrix_p,
            "matrix_q_fdr": matrix_q,
            "matrix_n": matrix_n,
            "color_range": [-1.0, 1.0],
        })

    return out


# =====================================================================
# 纯标准库矢量 SVG 渲染引擎（零依赖，发表级排版）
# =====================================================================

def _svg_marker(shape: str, cx: float, cy: float, r: float, fill: str, opacity: float, stroke: str = "#FFFFFF") -> str:
    if shape == "square":
        return f'<rect x="{cx-r:.2f}" y="{cy-r:.2f}" width="{2*r:.2f}" height="{2*r:.2f}" fill="{fill}" fill-opacity="{opacity:.2f}" stroke="{stroke}" stroke-width="0.6"/>'
    if shape == "triangle":
        pts = f"{cx:.2f},{cy-r*1.15:.2f} {cx-r*1.05:.2f},{cy+r*0.85:.2f} {cx+r*1.05:.2f},{cy+r*0.85:.2f}"
        return f'<polygon points="{pts}" fill="{fill}" fill-opacity="{opacity:.2f}" stroke="{stroke}" stroke-width="0.6"/>'
    if shape == "diamond":
        pts = f"{cx:.2f},{cy-r*1.2:.2f} {cx+r*1.1:.2f},{cy:.2f} {cx:.2f},{cy+r*1.2:.2f} {cx-r*1.1:.2f},{cy:.2f}"
        return f'<polygon points="{pts}" fill="{fill}" fill-opacity="{opacity:.2f}" stroke="{stroke}" stroke-width="0.6"/>'
    if shape == "cross":
        return (
            f'<g stroke="{fill}" stroke-width="1.4" stroke-opacity="{min(1.0, opacity+0.1):.2f}">'
            f'<line x1="{cx-r:.2f}" y1="{cy-r:.2f}" x2="{cx+r:.2f}" y2="{cy+r:.2f}"/>'
            f'<line x1="{cx-r:.2f}" y1="{cy+r:.2f}" x2="{cx+r:.2f}" y2="{cy-r:.2f}"/></g>'
        )
    return f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="{fill}" fill-opacity="{opacity:.2f}" stroke="{stroke}" stroke-width="0.5"/>'


def _short_label(text: str, max_len: int = 16) -> str:
    s = str(text)
    return s if len(s) <= max_len else s[:max_len - 1] + "…"


def render_svg_figure(
    spec: Dict[str, Any],
    computed_panels: List[Dict[str, Any]],
    jspec: Dict[str, Any],
    cat_colors: Sequence[str],
    div_stops: Sequence[str],
    out_svg: Path,
) -> Dict[str, Any]:
    """用纯 Python 标准库生成发表级矢量 SVG 组合图。"""
    n_panels = len(computed_panels)
    ncols = 1 if n_panels == 1 else 2
    nrows = int(math.ceil(n_panels / ncols))
    panel_w = 500.0 if ncols == 2 else 680.0
    panel_h = 370.0
    header_h = 62.0
    footer_h = 34.0
    total_w = ncols * panel_w + 24.0
    total_h = header_h + nrows * panel_h + footer_h

    font_stack = "Noto Sans CJK SC, Microsoft YaHei, SimHei, PingFang SC, WenQuanYi Zen Hei, Helvetica, Arial, DejaVu Sans, sans-serif"
    width_mm = jspec.get("widths_mm", {}).get(spec.get("column_layout", "double"), 183)
    height_mm = round(width_mm * (total_h / total_w), 2)
    base_alpha = float(spec.get("alpha", 0.78))
    show_grid = bool(spec.get("show_grid", True))

    jname = jspec.get("name", "Journal")
    clayout = spec.get("column_layout", "double")
    pal_label = spec.get("palette", "okabe_ito")
    eb_label = spec.get("statistical_notes", {}).get("error_bar", "ci95").upper()
    default_sub = f"Journal spec: {jname} ({clayout} = {width_mm} mm)  |  Palette: {pal_label} (CVD-audited)  |  Error bar: {eb_label}"
    svg: List[str] = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width_mm}mm" height="{height_mm}mm" viewBox="0 0 {total_w:.0f} {total_h:.0f}">',
        f'<defs><style>text {{ font-family: {font_stack}; fill: #1F2937; }}</style></defs>',
        f'<rect x="0" y="0" width="{total_w:.0f}" height="{total_h:.0f}" fill="#FFFFFF"/>',
        f'<text x="20" y="28" font-size="16" font-weight="700">{_svg_esc(spec.get("title", "Research Figure"))}</text>',
        f'<text x="20" y="48" font-size="10.5" fill="#4B5563">{_svg_esc(spec.get("subtitle") or default_sub)}</text>',
    ]

    for idx, pd in enumerate(computed_panels):
        row = idx // ncols
        col = idx % ncols
        ox = 12.0 + col * panel_w
        oy = header_h + row * panel_h
        ct = pd["chart_type"]
        pid = pd["panel_id"]

        # 留出坐标轴边距
        ml, mr, mt, mb = (98.0, 62.0, 48.0, 74.0) if ct == "corr_heatmap" else (68.0, 26.0, 46.0, 62.0)
        pw = panel_w - ml - mr
        ph = panel_h - mt - mb
        px0, py0 = ox + ml, oy + mt

        # 面板背景与标题
        svg.append(f'<g id="panel-{_svg_esc(pid)}">')
        if spec.get("panel_labels", True) or n_panels > 1:
            svg.append(f'<text x="{ox+12:.1f}" y="{oy+22:.1f}" font-size="14" font-weight="700">{_svg_esc(pid)}</text>')
            title_x = ox + 30.0
        else:
            title_x = ox + 14.0
        svg.append(f'<text x="{title_x:.1f}" y="{oy+22:.1f}" font-size="12" font-weight="600">{_svg_esc(_short_label(pd["title"], 44))}</text>')

        if ct == "scatter_regression":
            pts = pd["points"]
            if pts:
                xs = [p["x"] for p in pts]
                ys = [p["y"] for p in pts]
                x_ticks = vc.make_nice_ticks(min(xs), max(xs), 5)
                y_ticks = vc.make_nice_ticks(min(ys), max(ys), 5)
                xmin, xmax = x_ticks[0], x_ticks[-1]
                ymin, ymax = y_ticks[0], y_ticks[-1]
                sx = lambda v: px0 + (v - xmin) / (xmax - xmin) * pw if xmax > xmin else px0 + pw / 2
                sy = lambda v: py0 + ph - (v - ymin) / (ymax - ymin) * ph if ymax > ymin else py0 + ph / 2

                # 网格与坐标轴
                if show_grid:
                    for t in y_ticks:
                        svg.append(f'<line x1="{px0:.1f}" y1="{sy(t):.1f}" x2="{px0+pw:.1f}" y2="{sy(t):.1f}" stroke="#E5E7EB" stroke-width="0.8"/>')
                    for t in x_ticks:
                        svg.append(f'<line x1="{sx(t):.1f}" y1="{py0:.1f}" x2="{sx(t):.1f}" y2="{py0+ph:.1f}" stroke="#E5E7EB" stroke-width="0.8"/>')

                # 散点回归模式：默认 pooled 叠加 OLS 拟合线与 95% 置信带，支持显式设 none/per_group/both
                reg_mode = pd.get("regression_mode", "pooled")
                reg = pd["regression"]
                if reg_mode in ("pooled", "both") and reg.get("valid"):
                    if reg.get("ci_band_status") == "ok":
                        band_pts_hi, band_pts_lo = [], []
                        steps = 30
                        for i in range(steps + 1):
                            xv = min(xs) + (max(xs) - min(xs)) * i / steps
                            yh = reg["intercept"] + reg["slope"] * xv
                            se_fit = reg["s_err"] * math.sqrt(1.0 / reg["n"] + ((xv - reg["x_mean"]) ** 2) / reg["sxx"])
                            band = reg["t_crit_95"] * se_fit
                            band_pts_hi.append(f"{sx(xv):.1f},{sy(yh+band):.1f}")
                            band_pts_lo.append(f"{sx(xv):.1f},{sy(yh-band):.1f}")
                        poly = " ".join(band_pts_hi + list(reversed(band_pts_lo)))
                        svg.append(f'<polygon points="{poly}" fill="#6B7280" fill-opacity="0.16" stroke="none"/>')
                    y_l = reg["intercept"] + reg["slope"] * min(xs)
                    y_r = reg["intercept"] + reg["slope"] * max(xs)
                    svg.append(f'<line x1="{sx(min(xs)):.1f}" y1="{sy(y_l):.1f}" x2="{sx(max(xs)):.1f}" y2="{sy(y_r):.1f}" stroke="#111827" stroke-width="1.6" stroke-dasharray="5,3"/>')
                if reg_mode in ("per_group", "both"):
                    for gi, g in enumerate(pd["groups"]):
                        gr = pd.get("regression_by_group", {}).get(g, {})
                        if not gr.get("valid"):
                            continue
                        gxs = [p["x"] for p in pts if p["group"] == g]
                        if len(gxs) < 3:
                            continue
                        gx0, gx1 = min(gxs), max(gxs)
                        gy0 = gr["intercept"] + gr["slope"] * gx0
                        gy1 = gr["intercept"] + gr["slope"] * gx1
                        gcol = cat_colors[gi % len(cat_colors)]
                        svg.append(f'<line x1="{sx(gx0):.1f}" y1="{sy(gy0):.1f}" x2="{sx(gx1):.1f}" y2="{sy(gy1):.1f}" stroke="{gcol}" stroke-width="1.5" stroke-dasharray="4,2"/>')

                # 散点（颜色+形状双通道编码）
                eff_alpha = min(base_alpha, 0.52) if len(pts) > 500 else base_alpha
                r_pt = 2.6 if len(pts) > 300 else 3.6
                glist = pd["groups"]
                g_color = {g: cat_colors[i % len(cat_colors)] for i, g in enumerate(glist)}
                g_shape = {g: SHAPES[i % len(SHAPES)] for i, g in enumerate(glist)}
                for p in pts:
                    svg.append(_svg_marker(g_shape[p["group"]], sx(p["x"]), sy(p["y"]), r_pt, g_color[p["group"]], eff_alpha))

                # 刻度与轴线
                svg.append(f'<line x1="{px0:.1f}" y1="{py0+ph:.1f}" x2="{px0+pw:.1f}" y2="{py0+ph:.1f}" stroke="#1F2937" stroke-width="1.1"/>')
                svg.append(f'<line x1="{px0:.1f}" y1="{py0:.1f}" x2="{px0:.1f}" y2="{py0+ph:.1f}" stroke="#1F2937" stroke-width="1.1"/>')
                for t in x_ticks:
                    svg.append(f'<line x1="{sx(t):.1f}" y1="{py0+ph:.1f}" x2="{sx(t):.1f}" y2="{py0+ph+4:.1f}" stroke="#1F2937" stroke-width="1.0"/>')
                    svg.append(f'<text x="{sx(t):.1f}" y="{py0+ph+16:.1f}" font-size="9" text-anchor="middle">{vc.format_tick(t)}</text>')
                for t in y_ticks:
                    svg.append(f'<line x1="{px0-4:.1f}" y1="{sy(t):.1f}" x2="{px0:.1f}" y2="{sy(t):.1f}" stroke="#1F2937" stroke-width="1.0"/>')
                    svg.append(f'<text x="{px0-7:.1f}" y="{sy(t)+3:.1f}" font-size="9" text-anchor="end">{vc.format_tick(t)}</text>')

                # 统计角标
                pear = pd["pearson"]
                stat_txt = f"n = {pd['n_valid']}"
                if pear.get("r") is not None:
                    stat_txt += f" | r = {pear['r']:.3f} | {vc.format_p_value(pear['p'])}"
                if reg.get("valid"):
                    stat_txt += f" | R² = {reg['r2']:.3f}"
                svg.append(f'<text x="{px0+6:.1f}" y="{oy+36:.1f}" font-size="8.8" fill="#374151">{_svg_esc(stat_txt)}</text>')

                # 分组图例
                if len(glist) > 1 and len(glist) <= 8:
                    lx = px0 + pw - 6
                    ly = py0 + 12
                    for gi, g in enumerate(glist):
                        y_item = ly + gi * 14
                        svg.append(_svg_marker(g_shape[g], lx - 66, y_item - 3, 3.2, g_color[g], 0.92))
                        svg.append(f'<text x="{lx-58:.1f}" y="{y_item:.1f}" font-size="8.5">{_svg_esc(_short_label(g, 11))}</text>')
            else:
                svg.append(f'<text x="{px0+pw/2:.1f}" y="{py0+ph/2:.1f}" font-size="11" text-anchor="middle" fill="#9CA3AF">无有效成对数据</text>')

            svg.append(f'<text x="{px0+pw/2:.1f}" y="{oy+panel_h-16:.1f}" font-size="10.2" font-weight="600" text-anchor="middle">{_svg_esc(pd["x_label"])}</text>')
            svg.append(f'<text transform="translate({ox+18:.1f},{py0+ph/2:.1f}) rotate(-90)" font-size="10.2" font-weight="600" text-anchor="middle">{_svg_esc(pd["y_label"])}</text>')

        elif ct in ("box_jitter", "summary_bar"):
            gnames = pd["groups"]
            if gnames:
                all_y = [v for vals in pd["group_values"].values() for v in vals]
                if ct == "summary_bar":
                    eb = pd["error_bar"]
                    tops = []
                    for g in gnames:
                        st = pd["group_stats"][g]
                        if eb == "sd":
                            tops.append(st["mean"] + st["sd"])
                        elif eb == "se":
                            tops.append(st["mean"] + st["se"])
                        elif eb == "iqr":
                            tops.append(st["q3"])
                        else:
                            tops.append(st["ci95_high"])
                    ymin_raw = min(0.0, min(all_y))
                    ymax_raw = max(0.0, max(tops)) * 1.12
                else:
                    ymin_raw, ymax_raw = min(all_y), max(all_y)
                y_ticks = vc.make_nice_ticks(ymin_raw, ymax_raw, 5)
                ymin, ymax = y_ticks[0], y_ticks[-1]
                if ct == "summary_bar" and ymin > 0:
                    ymin = 0.0
                    y_ticks = vc.make_nice_ticks(0.0, ymax_raw, 5)
                    ymax = y_ticks[-1]
                sy = lambda v: py0 + ph - (v - ymin) / (ymax - ymin) * ph if ymax > ymin else py0 + ph / 2
                if show_grid:
                    for t in y_ticks:
                        svg.append(f'<line x1="{px0:.1f}" y1="{sy(t):.1f}" x2="{px0+pw:.1f}" y2="{sy(t):.1f}" stroke="#E5E7EB" stroke-width="0.8"/>')

                slot_w = pw / len(gnames)
                rng = random.Random(42)
                for gi, g in enumerate(gnames):
                    cx = px0 + (gi + 0.5) * slot_w
                    col_hex = cat_colors[gi % len(cat_colors)]
                    st = pd["group_stats"][g]
                    vals = pd["group_values"][g]
                    if ct == "summary_bar":
                        bw = min(56.0, slot_w * 0.55)
                        y_zero = sy(0.0)
                        y_val = sy(st["mean"])
                        top_y = min(y_zero, y_val)
                        bh = abs(y_zero - y_val)
                        svg.append(f'<rect x="{cx-bw/2:.1f}" y="{top_y:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="{col_hex}" fill-opacity="0.82" stroke="#1F2937" stroke-width="0.8"/>')
                        eb = pd["error_bar"]
                        if eb != "none" and st["n"] >= 2:
                            if eb == "sd":
                                lo, hi = st["mean"] - st["sd"], st["mean"] + st["sd"]
                            elif eb == "se":
                                lo, hi = st["mean"] - st["se"], st["mean"] + st["se"]
                            elif eb == "iqr":
                                lo, hi = st["q1"], st["q3"]
                            else:
                                lo, hi = st["ci95_low"], st["ci95_high"]
                            svg.append(f'<line x1="{cx:.1f}" y1="{sy(lo):.1f}" x2="{cx:.1f}" y2="{sy(hi):.1f}" stroke="#111827" stroke-width="1.3"/>')
                            svg.append(f'<line x1="{cx-6:.1f}" y1="{sy(lo):.1f}" x2="{cx+6:.1f}" y2="{sy(lo):.1f}" stroke="#111827" stroke-width="1.3"/>')
                            svg.append(f'<line x1="{cx-6:.1f}" y1="{sy(hi):.1f}" x2="{cx+6:.1f}" y2="{sy(hi):.1f}" stroke="#111827" stroke-width="1.3"/>')
                    else:
                        # 箱线图 + 个体抖动散点
                        bw = min(46.0, slot_w * 0.46)
                        if st["n"] >= 4:
                            svg.append(f'<line x1="{cx:.1f}" y1="{sy(st["iqr_lower_fence"] if st["min"] < st["iqr_lower_fence"] else st["min"]):.1f}" x2="{cx:.1f}" y2="{sy(st["iqr_upper_fence"] if st["max"] > st["iqr_upper_fence"] else st["max"]):.1f}" stroke="#374151" stroke-width="1.0"/>')
                            y_q3, y_q1 = sy(st["q3"]), sy(st["q1"])
                            svg.append(f'<rect x="{cx-bw/2:.1f}" y="{y_q3:.1f}" width="{bw:.1f}" height="{max(1.0, y_q1-y_q3):.1f}" fill="{col_hex}" fill-opacity="0.32" stroke="{col_hex}" stroke-width="1.3"/>')
                            svg.append(f'<line x1="{cx-bw/2:.1f}" y1="{sy(st["median"]):.1f}" x2="{cx+bw/2:.1f}" y2="{sy(st["median"]):.1f}" stroke="#111827" stroke-width="2.0"/>')
                        # 抖动个体点（极小样本全部突出显示）
                        show_vals = vals if len(vals) <= 120 else rng.sample(vals, 120)
                        j_span = bw * 0.72
                        pt_r = 3.2 if st["n"] < 15 else 2.2
                        for v in show_vals:
                            jx = cx + (rng.random() - 0.5) * j_span
                            svg.append(f'<circle cx="{jx:.1f}" cy="{sy(v):.1f}" r="{pt_r:.1f}" fill="{col_hex}" fill-opacity="0.65" stroke="#FFFFFF" stroke-width="0.4"/>')
                    svg.append(f'<text x="{cx:.1f}" y="{py0+ph+15:.1f}" font-size="8.8" text-anchor="middle">{_svg_esc(_short_label(g, 12))}</text>')
                    svg.append(f'<text x="{cx:.1f}" y="{py0+ph+27:.1f}" font-size="7.8" fill="#6B7280" text-anchor="middle">n={st["n"]}</text>')

                svg.append(f'<line x1="{px0:.1f}" y1="{py0+ph:.1f}" x2="{px0+pw:.1f}" y2="{py0+ph:.1f}" stroke="#1F2937" stroke-width="1.1"/>')
                svg.append(f'<line x1="{px0:.1f}" y1="{py0:.1f}" x2="{px0:.1f}" y2="{py0+ph:.1f}" stroke="#1F2937" stroke-width="1.1"/>')
                for t in y_ticks:
                    svg.append(f'<line x1="{px0-4:.1f}" y1="{sy(t):.1f}" x2="{px0:.1f}" y2="{sy(t):.1f}" stroke="#1F2937" stroke-width="1.0"/>')
                    svg.append(f'<text x="{px0-7:.1f}" y="{sy(t)+3:.1f}" font-size="9" text-anchor="end">{vc.format_tick(t)}</text>')

                tr = pd.get("test_result", {})
                if tr.get("valid"):
                    t_txt = f"{tr['test']}: {vc.format_p_value(tr['p'])} ({vc.sig_stars(tr['p'])})"
                else:
                    t_txt = f"n = {pd['n_valid']}"
                if ct == "summary_bar":
                    t_txt += f" | Error bar: {pd['error_bar'].upper()} | Baseline = 0"
                svg.append(f'<text x="{px0+6:.1f}" y="{oy+36:.1f}" font-size="8.6" fill="#374151">{_svg_esc(t_txt)}</text>')

            svg.append(f'<text x="{px0+pw/2:.1f}" y="{oy+panel_h-14:.1f}" font-size="10.2" font-weight="600" text-anchor="middle">{_svg_esc(pd["x_label"])}</text>')
            svg.append(f'<text transform="translate({ox+18:.1f},{py0+ph/2:.1f}) rotate(-90)" font-size="10.2" font-weight="600" text-anchor="middle">{_svg_esc(pd["y_label"])}</text>')

        elif ct == "histogram":
            bins = pd["bins"]
            st = pd["stats"]
            if bins:
                xmin, xmax = bins[0]["x0"], bins[-1]["x1"]
                max_c = max(b["count"] for b in bins)
                x_ticks = vc.make_nice_ticks(xmin, xmax, 5)
                y_ticks = vc.make_nice_ticks(0.0, max_c * 1.12, 5)
                ymin, ymax = 0.0, y_ticks[-1]
                sx = lambda v: px0 + (v - xmin) / (xmax - xmin) * pw if xmax > xmin else px0 + pw / 2
                sy = lambda v: py0 + ph - (v - ymin) / (ymax - ymin) * ph if ymax > ymin else py0 + ph
                if show_grid:
                    for t in y_ticks:
                        svg.append(f'<line x1="{px0:.1f}" y1="{sy(t):.1f}" x2="{px0+pw:.1f}" y2="{sy(t):.1f}" stroke="#E5E7EB" stroke-width="0.8"/>')
                bar_col = cat_colors[0]
                for b in bins:
                    bx0, bx1 = sx(b["x0"]), sx(b["x1"])
                    by = sy(b["count"])
                    svg.append(f'<rect x="{bx0:.1f}" y="{by:.1f}" width="{max(1.0, bx1-bx0-0.8):.1f}" height="{max(0.0, sy(0)-by):.1f}" fill="{bar_col}" fill-opacity="0.72" stroke="#FFFFFF" stroke-width="0.8"/>')
                # 叠加 KDE 曲线（按频数面积缩放）
                kde = pd.get("kde_curve", [])
                if kde:
                    bw_hist = bins[0]["x1"] - bins[0]["x0"]
                    scale_f = pd["n_valid"] * bw_hist
                    d_pts = " ".join(f"{sx(gx):.1f},{sy(gd*scale_f):.1f}" for gx, gd in kde)
                    svg.append(f'<polyline points="{d_pts}" fill="none" stroke="#111827" stroke-width="1.6"/>')
                # 均值与中位数参考线
                if st.get("n", 0) > 0:
                    xm = sx(st["mean"])
                    xmed = sx(st["median"])
                    svg.append(f'<line x1="{xm:.1f}" y1="{py0:.1f}" x2="{xm:.1f}" y2="{py0+ph:.1f}" stroke="#D55E00" stroke-width="1.4" stroke-dasharray="4,3"/>')
                    svg.append(f'<line x1="{xmed:.1f}" y1="{py0:.1f}" x2="{xmed:.1f}" y2="{py0+ph:.1f}" stroke="#009E73" stroke-width="1.4"/>')
                svg.append(f'<line x1="{px0:.1f}" y1="{py0+ph:.1f}" x2="{px0+pw:.1f}" y2="{py0+ph:.1f}" stroke="#1F2937" stroke-width="1.1"/>')
                svg.append(f'<line x1="{px0:.1f}" y1="{py0:.1f}" x2="{px0:.1f}" y2="{py0+ph:.1f}" stroke="#1F2937" stroke-width="1.1"/>')
                for t in x_ticks:
                    if xmin <= t <= xmax:
                        svg.append(f'<text x="{sx(t):.1f}" y="{py0+ph+16:.1f}" font-size="9" text-anchor="middle">{vc.format_tick(t)}</text>')
                for t in y_ticks:
                    svg.append(f'<text x="{px0-7:.1f}" y="{sy(t)+3:.1f}" font-size="9" text-anchor="end">{vc.format_tick(t)}</text>')
                stat_txt = f"n={st['n']} | Mean={st['mean']:.2f} (dashed) | Median={st['median']:.2f} (solid) | IQR outliers={st['outlier_count_iqr']}"
                svg.append(f'<text x="{px0+6:.1f}" y="{oy+36:.1f}" font-size="8.4" fill="#374151">{_svg_esc(stat_txt)}</text>')
            svg.append(f'<text x="{px0+pw/2:.1f}" y="{oy+panel_h-16:.1f}" font-size="10.2" font-weight="600" text-anchor="middle">{_svg_esc(pd["x_label"])}</text>')
            svg.append(f'<text transform="translate({ox+18:.1f},{py0+ph/2:.1f}) rotate(-90)" font-size="10.2" font-weight="600" text-anchor="middle">频数 (Count)</text>')

        elif ct == "line_trend":
            ser = pd["series"]
            if ser:
                all_items = [it for lst in ser.values() for it in lst]
                x_labels_all = list(dict.fromkeys([it["x_label"] for it in all_items]))
                all_y = [it["ci95_low"] for it in all_items] + [it["ci95_high"] for it in all_items]
                y_ticks = vc.make_nice_ticks(min(all_y), max(all_y), 5)
                ymin, ymax = y_ticks[0], y_ticks[-1]
                sx_idx = lambda i: px0 + (i / max(1, len(x_labels_all) - 1)) * pw
                sy = lambda v: py0 + ph - (v - ymin) / (ymax - ymin) * ph if ymax > ymin else py0 + ph / 2
                if show_grid:
                    for t in y_ticks:
                        svg.append(f'<line x1="{px0:.1f}" y1="{sy(t):.1f}" x2="{px0+pw:.1f}" y2="{sy(t):.1f}" stroke="#E5E7EB" stroke-width="0.8"/>')
                x_pos_map = {xl: sx_idx(i) for i, xl in enumerate(x_labels_all)}
                for gi, (grp, items) in enumerate(ser.items()):
                    col_hex = cat_colors[gi % len(cat_colors)]
                    shape = SHAPES[gi % len(SHAPES)]
                    pts_str = " ".join(f"{x_pos_map[it['x_label']]:.1f},{sy(it['mean']):.1f}" for it in items)
                    svg.append(f'<polyline points="{pts_str}" fill="none" stroke="{col_hex}" stroke-width="2.0"/>')
                    for it in items:
                        cx = x_pos_map[it["x_label"]]
                        if it["n"] >= 2:
                            svg.append(f'<line x1="{cx:.1f}" y1="{sy(it["ci95_low"]):.1f}" x2="{cx:.1f}" y2="{sy(it["ci95_high"]):.1f}" stroke="{col_hex}" stroke-width="1.1"/>')
                        svg.append(_svg_marker(shape, cx, sy(it["mean"]), 3.5, col_hex, 0.95))
                svg.append(f'<line x1="{px0:.1f}" y1="{py0+ph:.1f}" x2="{px0+pw:.1f}" y2="{py0+ph:.1f}" stroke="#1F2937" stroke-width="1.1"/>')
                svg.append(f'<line x1="{px0:.1f}" y1="{py0:.1f}" x2="{px0:.1f}" y2="{py0+ph:.1f}" stroke="#1F2937" stroke-width="1.1"/>')
                step_lbl = max(1, int(math.ceil(len(x_labels_all) / 7)))
                for i, xl in enumerate(x_labels_all):
                    if i % step_lbl == 0 or i == len(x_labels_all) - 1:
                        svg.append(f'<text x="{sx_idx(i):.1f}" y="{py0+ph+16:.1f}" font-size="8.6" text-anchor="middle">{_svg_esc(_short_label(xl, 12))}</text>')
                for t in y_ticks:
                    svg.append(f'<text x="{px0-7:.1f}" y="{sy(t)+3:.1f}" font-size="9" text-anchor="end">{vc.format_tick(t)}</text>')
                svg.append(f'<text x="{px0+6:.1f}" y="{oy+36:.1f}" font-size="8.6" fill="#374151">n = {pd["n_valid"]} | 误差棒表示 95% CI（重复测量时）</text>')
                if len(ser) > 1:
                    for gi, grp in enumerate(ser.keys()):
                        ly = py0 + 14 + gi * 14
                        svg.append(_svg_marker(SHAPES[gi % len(SHAPES)], px0 + pw - 74, ly - 3, 3.2, cat_colors[gi % len(cat_colors)], 0.95))
                        svg.append(f'<text x="{px0+pw-66:.1f}" y="{ly:.1f}" font-size="8.5">{_svg_esc(_short_label(grp, 12))}</text>')
            svg.append(f'<text x="{px0+pw/2:.1f}" y="{oy+panel_h-16:.1f}" font-size="10.2" font-weight="600" text-anchor="middle">{_svg_esc(pd["x_label"])}</text>')
            svg.append(f'<text transform="translate({ox+18:.1f},{py0+ph/2:.1f}) rotate(-90)" font-size="10.2" font-weight="600" text-anchor="middle">{_svg_esc(pd["y_label"])}</text>')

        elif ct == "corr_heatmap":
            cols = pd["columns"]
            m_r = pd["matrix_r"]
            nc = len(cols)
            cw = pw / nc
            ch = ph / nc
            for i in range(nc):
                for j in range(nc):
                    rv = m_r[i][j]
                    if rv is None:
                        fill = "#E5E7EB"
                        lbl = "NA"
                        tcol = "#6B7280"
                    else:
                        t_norm = (rv + 1.0) / 2.0
                        fill = vc.interpolate_colormap(div_stops, t_norm)
                        lbl = f"{rv:.2f}"
                        tcol = "#FFFFFF" if vc.relative_luminance(fill) < 0.32 else "#111827"
                    rx, ry = px0 + j * cw, py0 + i * ch
                    svg.append(f'<rect x="{rx:.1f}" y="{ry:.1f}" width="{cw:.1f}" height="{ch:.1f}" fill="{fill}" stroke="#FFFFFF" stroke-width="1.0"/>')
                    fsize = 8.8 if nc <= 6 else 7.2
                    svg.append(f'<text x="{rx+cw/2:.1f}" y="{ry+ch/2+3:.1f}" font-size="{fsize:.1f}" fill="{tcol}" font-weight="600" text-anchor="middle">{lbl}</text>')
            for i, cname in enumerate(cols):
                svg.append(f'<text x="{px0-6:.1f}" y="{py0+(i+0.5)*ch+3:.1f}" font-size="8.4" text-anchor="end">{_svg_esc(_short_label(cname, 13))}</text>')
                tx = px0 + (i + 0.5) * cw
                ty = py0 + ph + 10
                svg.append(f'<text transform="translate({tx:.1f},{ty:.1f}) rotate(-35)" font-size="8.2" text-anchor="end">{_svg_esc(_short_label(cname, 12))}</text>')
            # 色标条（-1.0 到 +1.0）
            cbx = px0 + pw + 12
            cbw = 12
            n_grad = 20
            for gi in range(n_grad):
                t_val = 1.0 - gi / (n_grad - 1)
                c_hex = vc.interpolate_colormap(div_stops, t_val)
                svg.append(f'<rect x="{cbx:.1f}" y="{py0 + gi*(ph/n_grad):.1f}" width="{cbw}" height="{ph/n_grad+0.6:.1f}" fill="{c_hex}"/>')
            svg.append(f'<rect x="{cbx:.1f}" y="{py0:.1f}" width="{cbw}" height="{ph:.1f}" fill="none" stroke="#374151" stroke-width="0.7"/>')
            for val, frac in (("+1.0", 0.0), ("0.0", 0.5), ("-1.0", 1.0)):
                svg.append(f'<text x="{cbx+cbw+4:.1f}" y="{py0+frac*ph+3:.1f}" font-size="8">{val}</text>')
            svg.append(f'<text x="{px0+6:.1f}" y="{oy+36:.1f}" font-size="8.5" fill="#374151">Pearson r | 颜色范围 [-1, +1] | N = {pd["n_valid"]}</text>')

        svg.append("</g>")

    # 页脚溯源标识
    src_sha = spec.get("source", {}).get("expected_sha256") or ""
    footer_txt = f"Source: {Path(spec['source']['path']).name}  |  SHA256: {src_sha[:12]}  |  Generated by research-data-visualization (stdlib SVG)"
    svg.append(f'<text x="20" y="{total_h-12:.1f}" font-size="10.5" fill="#6B7280">{_svg_esc(footer_txt)}</text>')
    svg.append("</svg>")

    svg_text = "\n".join(svg) + "\n"
    # 按目标期刊物理栏宽（mm）强制提升低于印刷下限的字号（pt）
    min_pt_floor = float(jspec.get("min_font_pt", 5.0))
    pt_per_unit = (float(width_mm) * 72.0 / 25.4) / float(total_w)
    if pt_per_unit > 0:
        min_unit_fs = (min_pt_floor + 0.15) / pt_per_unit
        def _bump_fs(m: re.Match[str]) -> str:
            cur = float(m.group(1))
            if cur < min_unit_fs:
                return f'font-size="{min_unit_fs:.2f}"'
            return m.group(0)
        svg_text = re.sub(r'font-size="([\d.]+)"', _bump_fs, svg_text)

    svg_font_audit = vc.audit_svg_font_sizes(svg_text, float(width_mm), min_pt_floor)
    out_svg.parent.mkdir(parents=True, exist_ok=True)
    out_svg.write_text(svg_text, encoding="utf-8")
    return {
        "backend": "stdlib_svg",
        "path": str(out_svg),
        "width_mm": width_mm,
        "height_mm": height_mm,
        "viewbox": [int(total_w), int(total_h)],
        "svg_font_audit": svg_font_audit,
    }


def render_matplotlib_outputs(
    spec: Dict[str, Any],
    computed_panels: List[Dict[str, Any]],
    jspec: Dict[str, Any],
    cat_colors: Sequence[str],
    div_stops: Sequence[str],
    fig_dir: Path,
) -> Dict[str, Any]:
    """当环境已安装 matplotlib 时导出发表级 PNG (300+ dpi)、PDF (Type42) 与 SVG。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import LinearSegmentedColormap

    plt.rcParams["pdf.fonttype"] = 42
    plt.rcParams["ps.fonttype"] = 42
    plt.rcParams["svg.fonttype"] = "none"
    plt.rcParams["axes.unicode_minus"] = False
    fprobe = vc.probe_fonts()
    # 排除缺乏粗体或常规 ASCII/上标字形的衬线/楷体/Light 变体，优先无衬线现代 CJK 字体，并追加 DejaVu Sans 兜底数学符号
    cjk_pref = [
        f for f in fprobe.get("detected_cjk_fonts", [])
        if not any(bad in f.lower() for bad in ("kaiti", "light", "serif", "fangsong"))
    ]
    pref_fonts = cjk_pref + [
        "Noto Sans CJK SC", "Microsoft YaHei", "SimHei", "WenQuanYi Zen Hei", "DejaVu Sans", "Arial"
    ]
    if "DejaVu Sans" not in pref_fonts:
        pref_fonts.append("DejaVu Sans")
    plt.rcParams["font.sans-serif"] = list(dict.fromkeys(pref_fonts))
    plt.rcParams["axes.spines.top"] = False
    plt.rcParams["axes.spines.right"] = False

    n_panels = len(computed_panels)
    ncols = 1 if n_panels == 1 else 2
    nrows = int(math.ceil(n_panels / ncols))
    width_mm = jspec.get("widths_mm", {}).get(spec.get("column_layout", "double"), 183)
    width_in = width_mm / 25.4
    height_in = min(jspec.get("max_height_mm", 240) / 25.4, width_in * (0.64 if nrows == 1 else 0.86))
    dpi = int(spec.get("dpi", 300))

    fig, axes = plt.subplots(nrows, ncols, figsize=(width_in, height_in), squeeze=False)
    flat_axes = [axes[r][c] for r in range(nrows) for c in range(ncols)]
    cmap_div = LinearSegmentedColormap.from_list("rdbu_cvd", list(div_stops))

    for idx, pd in enumerate(computed_panels):
        ax = flat_axes[idx]
        ct = pd["chart_type"]
        pid = pd["panel_id"]
        ax.set_title(f"{pid}. {pd['title']}", fontsize=7.8, fontweight="bold", loc="left", pad=6)

        if ct == "scatter_regression":
            pts = pd["points"]
            glist = pd["groups"]
            markers = ["o", "s", "^", "D", "x", "+"]
            for gi, g in enumerate(glist):
                gp = [p for p in pts if p["group"] == g]
                ax.scatter([p["x"] for p in gp], [p["y"] for p in gp], s=14 if len(pts) > 300 else 22,
                           alpha=min(float(spec.get("alpha", 0.78)), 0.55) if len(pts) > 500 else float(spec.get("alpha", 0.78)),
                           color=cat_colors[gi % len(cat_colors)], marker=markers[gi % len(markers)],
                           label=g if len(glist) > 1 else None, edgecolors="white", linewidths=0.3)
            reg_mode = pd.get("regression_mode", "pooled")
            reg = pd["regression"]
            if reg_mode in ("pooled", "both") and reg.get("valid") and pts:
                xs = [p["x"] for p in pts]
                xlo, xhi = min(xs), max(xs)
                grid_x = [xlo + (xhi - xlo) * i / 40 for i in range(41)]
                grid_y = [reg["intercept"] + reg["slope"] * xv for xv in grid_x]
                if reg.get("ci_band_status") == "ok" and reg.get("sxx", 0) > 0:
                    bands = [
                        reg["t_crit_95"] * reg["s_err"] * math.sqrt(1.0 / reg["n"] + ((xv - reg["x_mean"]) ** 2) / reg["sxx"])
                        for xv in grid_x
                    ]
                    ax.fill_between(grid_x, [y - b for y, b in zip(grid_y, bands)], [y + b for y, b in zip(grid_y, bands)],
                                    color="#6B7280", alpha=0.18, linewidth=0, label="95% CI")
                ax.plot(grid_x, grid_y, color="#111827", linestyle="--", linewidth=1.1, label=f"OLS (R²={reg['r2']:.2f})")
            if reg_mode in ("per_group", "both"):
                for gi, g in enumerate(glist):
                    gr = pd.get("regression_by_group", {}).get(g, {})
                    gxs = [p["x"] for p in pts if p["group"] == g]
                    if not gr.get("valid") or len(gxs) < 3:
                        continue
                    gx0, gx1 = min(gxs), max(gxs)
                    ax.plot([gx0, gx1], [gr["intercept"] + gr["slope"] * gx0, gr["intercept"] + gr["slope"] * gx1],
                            color=cat_colors[gi % len(cat_colors)], linestyle=":", linewidth=1.1,
                            label=f"{g} OLS (n={gr['n']}, R²={gr['r2']:.2f})")
            ax.set_xlabel(pd["x_label"], fontsize=7.5)
            ax.set_ylabel(pd["y_label"], fontsize=7.5)
            pear = pd["pearson"]
            badge = f"n={pd['n_valid']}"
            if pear.get("r") is not None:
                badge += f", r={pear['r']:.3f}, {vc.format_p_value(pear['p'])}"
            if reg.get("valid"):
                badge += f", R²={reg['r2']:.3f}"
            ax.text(0.03, 0.96, badge, transform=ax.transAxes, va="top", ha="left", fontsize=5.8,
                    bbox={"boxstyle": "round,pad=0.22", "facecolor": "white", "alpha": 0.82, "edgecolor": "#D1D5DB", "linewidth": 0.5})
            if len(glist) > 1 and len(glist) <= 8:
                ax.legend(fontsize=6.0, frameon=True, framealpha=0.82, edgecolor="#E5E7EB", loc="lower right")
            elif reg_mode in ("pooled", "both") and reg.get("valid"):
                ax.legend(fontsize=6.0, frameon=False, loc="lower right")
            ax.grid(True, linestyle=":", linewidth=0.5, alpha=0.6)

        elif ct in ("box_jitter", "summary_bar"):
            gnames = pd["groups"]
            vals_list = [pd["group_values"][g] for g in gnames]
            x_pos = list(range(len(gnames)))
            if ct == "summary_bar":
                means = [pd["group_stats"][g]["mean"] for g in gnames]
                eb = pd["error_bar"]
                errs = []
                for g in gnames:
                    st = pd["group_stats"][g]
                    errs.append(st["sd"] if eb == "sd" else (st["se"] if eb == "se" else (st["ci95_half"] if eb == "ci95" else 0.0)))
                ax.bar(x_pos, means, yerr=errs if eb != "none" else None, capsize=3,
                       color=[cat_colors[i % len(cat_colors)] for i in range(len(gnames))], edgecolor="#1F2937", linewidth=0.6)
                if means:
                    ax.set_ylim(bottom=min(0.0, min(means) - 0.1 * abs(min(means))))
            else:
                if vals_list:
                    bp = ax.boxplot(vals_list, positions=x_pos, widths=0.5, patch_artist=True, showfliers=False)
                    for i, patch in enumerate(bp["boxes"]):
                        patch.set_facecolor(cat_colors[i % len(cat_colors)])
                        patch.set_alpha(0.35)
                    rng = random.Random(42)
                    for i, vals in enumerate(vals_list):
                        samp = vals if len(vals) <= 120 else rng.sample(vals, 120)
                        ax.scatter([i + (rng.random() - 0.5) * 0.25 for _ in samp], samp, s=8, alpha=0.65,
                                   color=cat_colors[i % len(cat_colors)], edgecolors="none")
            ax.set_xticks(x_pos)
            ax.set_xticklabels([f"{g}\n(n={pd['group_stats'][g]['n']})" for g in gnames], fontsize=6.5)
            ax.set_ylabel(pd["y_label"], fontsize=7.5)
            ax.grid(True, axis="y", linestyle=":", linewidth=0.5, alpha=0.6)

        elif ct == "histogram":
            bins = pd["bins"]
            if bins:
                ax.bar([b["x0"] for b in bins], [b["count"] for b in bins],
                       width=[b["x1"] - b["x0"] for b in bins], align="edge",
                       color=cat_colors[0], alpha=0.72, edgecolor="white", linewidth=0.5)
                kde_pts = pd.get("kde_curve") or []
                if kde_pts:
                    ax_kde = ax.twinx()
                    ax_kde.plot([p[0] for p in kde_pts], [p[1] for p in kde_pts], color="#111827", linewidth=1.0, alpha=0.85)
                    ax_kde.set_yticks([])
                    ax_kde.spines["top"].set_visible(False)
                    ax_kde.spines["right"].set_visible(False)
                st = pd["stats"]
                ax.axvline(st["mean"], color="#D55E00", linestyle="--", linewidth=1.0, label=f"Mean={st['mean']:.2f}")
                ax.axvline(st["median"], color="#009E73", linestyle="-", linewidth=1.0, label=f"Median={st['median']:.2f}")
                ax.legend(fontsize=6.2, frameon=False)
            ax.set_xlabel(pd["x_label"], fontsize=7.5)
            ax.set_ylabel("Count", fontsize=7.5)

        elif ct == "line_trend":
            for gi, (grp, items) in enumerate(pd["series"].items()):
                xs = list(range(len(items)))
                ys = [it["mean"] for it in items]
                errs = [it["ci95_high"] - it["mean"] for it in items]
                ax.errorbar(xs, ys, yerr=errs, marker="o", markersize=3.5, linewidth=1.2, capsize=2.5,
                            color=cat_colors[gi % len(cat_colors)], label=grp)
                ax.set_xticks(xs)
                ax.set_xticklabels([it["x_label"] for it in items], fontsize=6.5, rotation=20)
            ax.set_xlabel(pd["x_label"], fontsize=7.5)
            ax.set_ylabel(pd["y_label"], fontsize=7.5)
            if len(pd["series"]) > 1:
                ax.legend(fontsize=6.5, frameon=False)
            ax.grid(True, linestyle=":", linewidth=0.5, alpha=0.6)

        elif ct == "corr_heatmap":
            cols = pd["columns"]
            # 缺失相关性使用 NaN 掩码着色，绝不误填为 0.0
            mat = [[(float("nan") if v is None else float(v)) for v in row] for row in pd["matrix_r"]]
            cmap_nan = cmap_div.copy()
            cmap_nan.set_bad(color="#E5E7EB")
            im = ax.imshow(mat, vmin=-1.0, vmax=1.0, cmap=cmap_nan)
            ax.set_xticks(range(len(cols)))
            ax.set_yticks(range(len(cols)))
            ax.set_xticklabels(cols, fontsize=6.0, rotation=35, ha="right")
            ax.set_yticklabels(cols, fontsize=6.0)
            cell_fs = 5.0 if len(cols) >= 7 else 5.8
            for i in range(len(cols)):
                for j in range(len(cols)):
                    rv = pd["matrix_r"][i][j]
                    ax.text(j, i, "NA" if rv is None else f"{rv:.2f}", ha="center", va="center", fontsize=cell_fs,
                            color="white" if rv is not None and abs(rv) > 0.55 else "#111827")
            cbar = fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
            cbar.ax.tick_params(labelsize=6.0)

        ax.tick_params(labelsize=6.5)

    for extra_ax in flat_axes[n_panels:]:
        extra_ax.set_visible(False)

    fig.suptitle(spec.get("title", "Research Figure"), fontsize=9.5, fontweight="bold")
    fig.tight_layout(rect=[0, 0, 1, 0.94])

    fig_id = spec["figure_id"]
    exported: Dict[str, str] = {}
    for fmt in spec.get("formats", ["svg", "png", "pdf"]):
        if fmt not in ("svg", "png", "pdf"):
            continue
        target = fig_dir / f"{fig_id}.{fmt}"
        fig.savefig(target, dpi=dpi if fmt == "png" else None)
        exported[fmt] = str(target)
    plt.close(fig)
    return {"backend": "matplotlib", "dpi": dpi, "width_mm": width_mm, "height_mm": round(height_in * 25.4, 2), "files": exported}


def build_captions(spec: Dict[str, Any], computed_panels: List[Dict[str, Any]], meta: Dict[str, Any], audit: Dict[str, Any]) -> Dict[str, Any]:
    eb_key = str(spec.get("statistical_notes", {}).get("error_bar", "ci95")).lower()
    eb_zh, eb_en = ERROR_BAR_LABELS.get(eb_key, (eb_key, eb_key))
    zh_parts = []
    en_parts = []
    for pd in computed_panels:
        pid, ct = pd["panel_id"], pd["chart_type"]
        if ct == "scatter_regression":
            r = pd["pearson"].get("r")
            p = pd["pearson"].get("p")
            r2 = pd["regression"].get("r2")
            r_str = f"r = {r:.3f}" if r is not None else "r = NA"
            rmode = pd.get("regression_mode", "pooled")
            fit_zh = f"（未叠加拟合线，regression_mode={rmode}）" if rmode == "none" else (f"及 OLS 拟合（R² = {r2:.3f}）" if r2 is not None else "（按分组拟合）")
            fit_en = f" (raw points only, regression_mode={rmode})" if rmode == "none" else (f" with OLS fit (R² = {r2:.3f})" if r2 is not None else " (per-group OLS)")
            if pd.get("regression_by_group"):
                grp_parts_zh = [f"{g}: n={gr['n']}, r={gr['r']}, slope={gr['slope']}, int={gr['intercept']}, R²={gr['r2']}" for g, gr in pd["regression_by_group"].items()]
                fit_zh += "；分组拟合：" + "；".join(grp_parts_zh)
                fit_en += "; per-group: " + "; ".join(grp_parts_zh)
            tz_note_zh = f"，真值0={pd.get('true_zero_count',0)}，缺失剔除={pd.get('excluded_missing',0)}"
            tz_note_en = f", true_zeros={pd.get('true_zero_count',0)}, missing_excluded={pd.get('excluded_missing',0)}"
            zh_parts.append(f"({pid}) {pd['x_label']} 与 {pd['y_label']} 散点{fit_zh}（n = {pd['n_valid']}，{r_str}，{vc.format_p_value(p)}{tz_note_zh}）。")
            en_parts.append(f"({pid}) Scatter plot between {pd['x_label']} and {pd['y_label']}{fit_en} (n = {pd['n_valid']}, {r_str}, {vc.format_p_value(p)}{tz_note_en}).")
        elif ct in ("box_jitter", "summary_bar"):
            tr = pd.get("test_result", {})
            kw = pd.get("kruskal_wallis", {})
            tr_zh = f"{tr['test']} {vc.format_p_value(tr['p'])}" if tr.get("valid") else "未执行参数检验"
            tr_en = f"{tr['test']} {vc.format_p_value(tr['p'])}" if tr.get("valid") else "descriptive only"
            if kw.get("valid"):
                tr_zh += f"；{kw['test']} {vc.format_p_value(kw['p'])}"
                tr_en += f"; {kw['test']} {vc.format_p_value(kw['p'])}"
            pws = pd.get("pairwise_tests", [])
            if pws:
                sig_cnt = sum(1 for item in pws if item.get("q_fdr", 1.0) < 0.05)
                holm_cnt = sum(1 for item in pws if item.get("p_holm", 1.0) < 0.05)
                tr_zh += f"；两两 Welch t 共 {len(pws)} 对（BH-FDR {sig_cnt} 对 q<0.05，Holm {holm_cnt} 对 p_adj<0.05）"
                tr_en += f"; pairwise Welch t ({len(pws)} pairs): BH-FDR {sig_cnt} q<0.05, Holm {holm_cnt} p_adj<0.05"
            eg_miss = pd.get("empty_groups_with_only_missing", [])
            miss_grp_zh = f"；全缺失分组={eg_miss}" if eg_miss else ""
            miss_grp_en = f"; all-missing groups={eg_miss}" if eg_miss else ""
            tz_zh = f"，真值0={pd.get('true_zero_count',0)}，缺失剔除={pd.get('excluded_missing',0)}"
            tz_en = f", true_zeros={pd.get('true_zero_count',0)}, missing_excluded={pd.get('excluded_missing',0)}"
            kind_zh = "箱线图叠加个体抖动点" if ct == "box_jitter" else "分组均值柱状图（基线=0）"
            kind_en = "Box plot with jittered individual observations" if ct == "box_jitter" else "Grouped bar chart (zero baseline)"
            zh_parts.append(f"({pid}) {pd['x_label']} 各组 {pd['y_label']} 的{kind_zh}（总 n = {pd['n_valid']}{tz_zh}；{tr_zh}{miss_grp_zh}）。")
            en_parts.append(f"({pid}) {kind_en} of {pd['y_label']} across {pd['x_label']} (total n = {pd['n_valid']}{tz_en}; {tr_en}{miss_grp_en}).")
        elif ct == "histogram":
            st = pd["stats"]
            zh_parts.append(f"({pid}) {pd['x_label']} 分布直方图与核密度曲线（n = {st.get('n',0)}，真值0 = {pd.get('true_zero_count',0)}，缺失剔除 = {pd.get('excluded_missing',0)}，均值 = {st.get('mean','NA')}，中位数 = {st.get('median','NA')}，IQR 异常候选值 = {st.get('outlier_count_iqr',0)}）。")
            en_parts.append(f"({pid}) Histogram and KDE of {pd['x_label']} (n = {st.get('n',0)}, true_zeros = {pd.get('true_zero_count',0)}, missing_excluded = {pd.get('excluded_missing',0)}, mean = {st.get('mean','NA')}, median = {st.get('median','NA')}, IQR outliers = {st.get('outlier_count_iqr',0)}).")
        elif ct == "line_trend":
            zh_parts.append(f"({pid}) {pd['y_label']} 随 {pd['x_label']} 的变化趋势（n = {pd['n_valid']}，真值0 = {pd.get('true_zero_count',0)}，缺失剔除 = {pd.get('excluded_missing',0)}）。")
            en_parts.append(f"({pid}) Trend of {pd['y_label']} over {pd['x_label']} (n = {pd['n_valid']}, true_zeros = {pd.get('true_zero_count',0)}, missing_excluded = {pd.get('excluded_missing',0)}).")
        elif ct == "corr_heatmap":
            zh_parts.append(f"({pid}) {len(pd['columns'])} 个连续变量的 Pearson 相关系数矩阵（完整行 N = {pd['n_valid']} / 总行 {pd.get('total_rows', pd['n_valid'])}，成对有效 n={pd.get('min_pair_n', pd['n_valid'])}–{pd.get('max_pair_n', pd['n_valid'])}，真值0计数合计={pd.get('true_zero_count',0)}，色标范围 [-1, +1]，采用色盲友好发散色板 {spec.get('diverging_palette','rdbu_cvd')}）。")
            en_parts.append(f"({pid}) Pearson correlation heatmap across {len(pd['columns'])} continuous variables (complete-case N = {pd['n_valid']}/{pd.get('total_rows', pd['n_valid'])}, pairwise n={pd.get('min_pair_n', pd['n_valid'])}–{pd.get('max_pair_n', pd['n_valid'])}, true_zeros={pd.get('true_zero_count',0)}, scale [-1, +1], colorblind-safe diverging palette {spec.get('diverging_palette','rdbu_cvd')}).")

    sha_short = meta["sha256"][:12]
    src_name = Path(meta["path"]).name + (f" [table: {meta['table']}]" if meta.get("table") else "")
    zh_full = (
        f"**图 1 | {spec.get('title', '科研数据可视化')}。** " + " ".join(zh_parts)
        + f" 误差棒定义：{eb_zh}。缺失值与哨兵值未做填补，Tukey 1.5×IQR 异常值默认保留标记。"
        + f" 配色方案：{spec.get('palette', 'okabe_ito')}（CVD/灰度审计：{audit['palette_audit']['status']}）。"
        + f" 数据来源：`{src_name}`（SHA256 前 12 位：`{sha_short}`）。"
    )
    en_full = (
        f"**Figure 1 | {spec.get('title', 'Research Figure')}.** " + " ".join(en_parts)
        + f" Error bars represent {eb_en}. Missing and sentinel values were not imputed; Tukey 1.5×IQR outliers were retained and flagged."
        + f" Palette: {spec.get('palette', 'okabe_ito')} (CVD/grayscale audit: {audit['palette_audit']['status']})."
        + f" Data source: `{src_name}` (SHA256 prefix: `{sha_short}`)."
    )
    return {
        "figure_id": spec["figure_id"],
        "error_bar_zh": eb_zh,
        "error_bar_en": eb_en,
        "caption_zh": zh_full,
        "caption_en": en_full,
    }


def write_reproduce_script(spec_path: Path, out_dir: Path, spec: Dict[str, Any]) -> Path:
    repro_path = out_dir / "reproduce_plot.py"
    code = f'''#!/usr/bin/env python3
"""独立复跑绘图脚本（由 research-data-visualization 自动生成）。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

def main() -> int:
    here = Path(__file__).resolve().parent
    spec_file = here / "viz_spec_applied.json"
    # 自动探测 Skill 目录中的 render_viz.py
    candidates = [
        Path("/skills/weekly-skill/scripts/render_viz.py"),
        Path("/app/submission/scripts/render_viz.py"),
        here.parent / "submission" / "scripts" / "render_viz.py",
    ]
    renderer = next((p for p in candidates if p.exists()), None)
    if renderer is None:
        print("[ERROR] 未找到 render_viz.py，请通过 --renderer 或将本 Skill 安装到 /skills/weekly-skill。", file=sys.stderr)
        return 2
    cmd = [sys.executable, "-B", str(renderer), "--spec", str(spec_file), "--out-dir", str(here)]
    print("[RUN]", " ".join(cmd))
    return subprocess.call(cmd)

if __name__ == "__main__":
    raise SystemExit(main())
'''
    repro_path.write_text(code, encoding="utf-8")
    return repro_path


def render_report_md(report: Dict[str, Any]) -> str:
    """严格由 viz_report.json 程序化渲染 Markdown 报告，禁止手工抄写数字。"""
    lines = [
        f"# 科研数据可视化报告 — `{report['figure_id']}`",
        "",
        "## 1. 数据来源与渲染状态",
        "",
        f"- 源文件：`{report['source']['path']}`" + (f"（表：`{report['source']['table']}`）" if report['source'].get('table') else ""),
        f"- 源文件 SHA256：`{report['source']['sha256']}`",
        f"- 源记录总数：`{report['source']['row_count']}`",
        f"- 渲染后端：`{report['render_backend']}`",
        f"- 目标期刊规格：`{report['journal_name']}`（`{report['column_layout']}` = `{report['width_mm']}` mm，目标 DPI = `{report['dpi']}`）",
        f"- 导出文件：{', '.join(f'`{Path(p).name}`' for p in report['exported_files'].values())}",
        f"- 编码：`{report['source'].get('encoding', 'sqlite')}`（BOM: `{report['source'].get('has_bom', False)}`）",
        f"- 中文字体探测：`has_cjk_font={report.get('font_probe', {}).get('has_cjk_font')}`（{', '.join(report.get('font_probe', {}).get('detected_cjk_fonts', [])[:3]) or '无本地中文字体'}）",
        f"- SVG 最小印刷字号审计：`{report.get('svg_font_audit', {}).get('status', 'NA')}`（实测最小 `{report.get('svg_font_audit', {}).get('min_font_pt_actual', 'NA')}` pt / 期刊下限 `{report.get('svg_font_audit', {}).get('journal_min_font_pt', 'NA')}` pt）",
        "",
        "## 2. 配色色盲与灰度可读性审计",
        "",
        f"- 分类色板：`{report['palette']}`（审计状态：**{report['palette_audit']['status']}**）",
        f"- 正常视觉最小 ΔE：`{report['palette_audit'].get('min_delta_e_normal')}`",
        f"- 红色盲模拟（Protanopia）最小 ΔE：`{report['palette_audit'].get('min_delta_e_protan')}`",
        f"- 绿色盲模拟（Deuteranopia）最小 ΔE：`{report['palette_audit'].get('min_delta_e_deutan')}`",
        f"- 灰度亮度最小差值：`{report['palette_audit'].get('min_luminance_diff')}`",
        f"- 顺序色标亮度单调性：`{report['sequential_palette_audit']['monotonic']}`",
        "",
        "## 3. 各面板图型选型、统计摘要与拒选理由",
        "",
        "| 面板 | 图型 | 有效样本 `n` | 真值 `0` | 剔除缺失 | 剔除哨兵 | 选型理由 |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :--- |",
    ]
    for p in report["panels"]:
        lines.append(
            f"| {p['panel_id']} | `{p['chart_type']}` | {p['n_valid']} | {p.get('true_zero_count', 0)} | {p['excluded_missing']} | {p['excluded_sentinel']} | {p['rationale']} |"
        )
    lines.extend(["", "### 明确不推荐的替代图型", ""])
    for p in report["panels"]:
        for alt in p.get("rejected_alternatives", []):
            lines.append(f"- 面板 {p['panel_id']} 拒选 `{alt['chart_type']}`：{alt['reason']}")
    lines.extend(["", "## 4. 告警、局限与不确定性", ""])
    if report["limitations"]:
        for item in report["limitations"]:
            lines.append(f"- {item}")
    else:
        lines.append("- 未检测到阻断性告警。")
    return "\n".join(lines) + "\n"


def render_from_spec(spec_path: Path, out_dir: Path, force_stdlib: bool = False) -> Dict[str, Any]:
    """根据声明式 viz_spec.json 执行完整渲染、溯源、图注、报告与清单生成。"""
    fig_dir = out_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    spec = vc.load_json(spec_path)
    audit = pv.audit_spec(spec)
    if not audit["valid"]:
        raise ValueError(f"viz_spec 审计未通过：{audit['errors']}")

    palettes, _ = vc.load_references()
    jspec = audit["journal_spec"]
    cat_colors = palettes["categorical"][spec.get("palette", "okabe_ito")]["colors"]
    div_stops = palettes["diverging"][spec.get("diverging_palette", "rdbu_cvd")]["stops"]

    src_cfg = spec["source"]
    _, rows, meta = vc.load_table(
        Path(src_cfg["path"]),
        fmt=src_cfg.get("format", "auto"),
        table=src_cfg.get("table"),
        sql=src_cfg.get("sql"),
    )
    missing_tokens = src_cfg.get("missing_tokens", list(vc.DEFAULT_MISSING_TOKENS))
    global_eb = str(spec.get("statistical_notes", {}).get("error_bar", "ci95")).lower()
    alpha_level = float(spec.get("statistical_notes", {}).get("alpha_level", 0.05))

    computed_panels = [
        _compute_panel_data(p, rows, missing_tokens, global_eb, alpha_level)
        for p in spec["panels"]
    ]

    font_probe = vc.probe_fonts()
    has_mpl = (not force_stdlib) and (importlib.util.find_spec("matplotlib") is not None)
    fig_id = spec["figure_id"]
    exported_files: Dict[str, str] = {}
    limitations: List[str] = list(audit["warnings"]) + list(meta.get("encoding_warnings", []))
    for p in computed_panels:
        limitations.extend(p.get("warnings", []))

    svg_font_audit: Dict[str, Any] = {}
    if has_mpl:
        try:
            mpl_res = render_matplotlib_outputs(spec, computed_panels, jspec, cat_colors, div_stops, fig_dir)
            exported_files.update(mpl_res["files"])
            render_backend = "matplotlib"
            height_mm = mpl_res["height_mm"]
            width_mm = mpl_res["width_mm"]
            if "svg" in exported_files:
                svg_txt = Path(exported_files["svg"]).read_text(encoding="utf-8")
                svg_font_audit = vc.audit_svg_font_sizes(svg_txt, float(width_mm), float(jspec.get("min_font_pt", 5.0)))
        except Exception as exc:
            limitations.append(f"matplotlib 渲染异常（{exc}），已自动回退纯标准库 SVG 渲染。")
            svg_res = render_svg_figure(spec, computed_panels, jspec, cat_colors, div_stops, fig_dir / f"{fig_id}.svg")
            exported_files["svg"] = svg_res["path"]
            render_backend = "stdlib_svg_fallback"
            height_mm = svg_res["height_mm"]
            width_mm = svg_res["width_mm"]
            svg_font_audit = svg_res.get("svg_font_audit", {})
    else:
        svg_res = render_svg_figure(spec, computed_panels, jspec, cat_colors, div_stops, fig_dir / f"{fig_id}.svg")
        exported_files["svg"] = svg_res["path"]
        render_backend = "stdlib_svg"
        height_mm = svg_res["height_mm"]
        width_mm = svg_res["width_mm"]
        svg_font_audit = svg_res.get("svg_font_audit", {})
        req_fmts = set(spec.get("formats", []))
        if req_fmts & {"png", "pdf"}:
            limitations.append("当前环境未安装 matplotlib，已无缝使用纯标准库导出矢量 SVG；未生成 PNG/PDF 位图（可通过 reproduce_plot.py 在含 matplotlib 的环境一键重跑导出）。")

    if not font_probe.get("has_cjk_font"):
        limitations.append("当前环境未探测到中文字体，SVG 已写入跨平台中文回退字体栈。")

    # 保存生效规格快照（双份兼容：viz_spec_applied.json + viz_spec.json）
    vc.save_json(out_dir / "viz_spec_applied.json", spec)
    vc.save_json(out_dir / "viz_spec.json", spec)

    trace_panels = []
    for p in computed_panels:
        tp = {k: v for k, v in p.items() if k not in ("points", "group_values", "kde_curve")}
        if "points" in p:
            tp["sample_points_head"] = p["points"][:5]
        trace_panels.append(tp)
    plot_trace = {
        "schema_version": "2.0",
        "figure_id": fig_id,
        "source": meta,
        "missing_tokens": missing_tokens,
        "error_bar_definition": ERROR_BAR_LABELS.get(global_eb, (global_eb, global_eb))[0],
        "panels": trace_panels,
    }
    vc.save_json(out_dir / "plot_data_trace.json", plot_trace)

    captions = build_captions(spec, computed_panels, meta, audit)
    vc.save_json(out_dir / "captions.json", captions)
    (out_dir / "captions.md").write_text(
        f"# 图注（`{fig_id}`）\n\n## 中文图注\n\n{captions['caption_zh']}\n\n## English Caption\n\n{captions['caption_en']}\n",
        encoding="utf-8",
    )

    viz_report = {
        "schema_version": "2.0",
        "figure_id": fig_id,
        "source": meta,
        "render_backend": render_backend,
        "font_probe": font_probe,
        "svg_font_audit": svg_font_audit,
        "journal": spec.get("journal", "nature"),
        "journal_name": jspec.get("name"),
        "column_layout": spec.get("column_layout", "double"),
        "width_mm": width_mm,
        "height_mm": height_mm,
        "dpi": int(spec.get("dpi", 300)),
        "palette": spec.get("palette", "okabe_ito"),
        "palette_audit": audit["palette_audit"],
        "sequential_palette_audit": audit["sequential_palette_audit"],
        "exported_files": exported_files,
        "panels": [
            {
                "panel_id": p["panel_id"],
                "chart_type": p["chart_type"],
                "n_valid": p["n_valid"],
                "true_zero_count": p.get("true_zero_count", 0),
                "excluded_missing": p["excluded_missing"],
                "excluded_sentinel": p["excluded_sentinel"],
                "rationale": p["rationale"],
                "rejected_alternatives": p["rejected_alternatives"],
            }
            for p in computed_panels
        ],
        "limitations": limitations,
    }
    vc.save_json(out_dir / "viz_report.json", viz_report)
    (out_dir / "viz_report.md").write_text(render_report_md(viz_report), encoding="utf-8")

    repro_path = write_reproduce_script(spec_path, out_dir, spec)

    excluded_from_manifest = {"run_manifest.json", "result.json", "verification_report.json"}
    output_hashes = {}
    for p in sorted(out_dir.rglob("*")):
        if p.is_file() and p.name not in excluded_from_manifest:
            output_hashes[p.relative_to(out_dir).as_posix()] = vc.sha256_file(p)
    manifest = {
        "schema_version": "2.0",
        "figure_id": fig_id,
        "python_version": sys.version.split()[0],
        "render_backend": render_backend,
        "input_sha256": meta["sha256"],
        "input_path": meta["path"],
        "input_table": meta.get("table"),
        "output_hashes": output_hashes,
        "replay_command": f"python3 -B {repro_path}",
    }
    vc.save_json(out_dir / "run_manifest.json", manifest)
    return {
        "render_backend": render_backend,
        "panel_count": len(computed_panels),
        "exported_files": exported_files,
        "limitations": limitations,
        "captions": captions,
        "viz_report": viz_report,
        "manifest": manifest,
    }


def _populate_contract_result(
    case_json: Optional[Path],
    out_dir: Path,
    inspection: Dict[str, Any],
    render_res: Dict[str, Any],
    ver_res: Dict[str, Any],
) -> Dict[str, Any]:
    """根据 case.json output_contract 自动填充完整、诚实的 result.json。"""
    case_data: Dict[str, Any] = {}
    if case_json and case_json.exists():
        try:
            raw_t, _ = vc.decode_text_safe(case_json)
            case_data = json.loads(raw_t)
        except Exception:
            case_data = {}

    res: Dict[str, Any] = {}
    contract = case_data.get("output_contract")
    rel_figs = [Path(p).relative_to(out_dir).as_posix() for p in render_res["exported_files"].values()]
    summary_text = (
        f"已完成 {render_res['panel_count']} 面板科研可视化（后端={render_res['render_backend']}），"
        f"导出={list(render_res['exported_files'].keys())}，独立核验 overall_passed={ver_res['overall_passed']}。"
    )
    artifact_list = [
        "viz_spec.json",
        "viz_spec_applied.json",
        "plot_data_trace.json",
        "captions.md",
        "captions.json",
        "viz_report.md",
        "viz_report.json",
        "reproduce_plot.py",
        "run_manifest.json",
        "verification_report.json",
    ] + rel_figs

    def _guess_value(k: str, hint: Any) -> Any:
        kl = k.lower()
        hl = str(hint).lower() if not isinstance(hint, (dict, list)) else ""
        if "verif" in kl or "pass" in kl or hl in ("bool", "boolean"):
            return bool(ver_res["overall_passed"])
        if "caption" in kl:
            return render_res["captions"]
        if "figure" in kl or "plot" in kl or "image" in kl or "chart" in kl:
            return rel_figs if ("list" in hl or kl.endswith("s")) else (rel_figs[0] if rel_figs else "")
        if "artifact" in kl or "file" in kl or "output" in kl:
            return artifact_list
        if "report" in kl or "summary" in kl or "analysis" in kl or "conclusion" in kl:
            return summary_text
        if "code" in kl or "script" in kl:
            return "reproduce_plot.py"
        if "rule" in kl or "spec" in kl or "config" in kl:
            return "viz_spec_applied.json"
        if "trace" in kl or "evidence" in kl or "audit" in kl:
            return "plot_data_trace.json"
        if "list" in hl:
            return artifact_list
        if "dict" in hl or "object" in hl:
            return {"summary": summary_text, "verification_passed": ver_res["overall_passed"]}
        return summary_text

    if isinstance(contract, dict):
        for k, hint in contract.items():
            res[k] = _guess_value(k, hint)
    elif isinstance(contract, list):
        for k in contract:
            if isinstance(k, str):
                res[k] = _guess_value(k, "")

    res["case_id"] = case_data.get("case_id", case_data.get("id", "unknown_case"))
    res["status"] = (
        ("completed_with_warnings" if render_res["limitations"] else "completed")
        if ver_res["overall_passed"]
        else "partial"
    )
    res["sources"] = [
        {
            "path": ds["source"]["path"],
            "table": ds["source"].get("table"),
            "encoding": ds["source"].get("encoding"),
            "sha256": ds["source"]["sha256"],
        }
        for ds in inspection.get("datasets", [])
    ]
    res["uncertainty"] = list(render_res["limitations"])
    res["change_records"] = [
        {"stage": "inspect", "datasets": len(inspection.get("datasets", []))},
        {"stage": "render", "backend": render_res["render_backend"], "panels": render_res["panel_count"], "formats": list(render_res["exported_files"].keys())},
        {"stage": "verify", "overall_passed": ver_res["overall_passed"], "checks_passed": f"{sum(c['passed'] for c in ver_res['checks'])}/{len(ver_res['checks'])}"},
    ]
    res["artifacts"] = artifact_list
    vc.save_json(out_dir / "result.json", res)
    return res


def run_auto_pipeline(
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
    journal_override: Optional[str] = None,
    layout_override: Optional[str] = None,
    palette_override: Optional[str] = None,
    error_bar_override: Optional[str] = None,
    force_stdlib: bool = False,
) -> int:
    """一键端到端直跑模式：探查 -> partial 骨架 -> 智能选型 -> 渲染 -> 填充 result.json -> 独立核验。"""
    import inspect_data as idata
    import verify_viz as vv

    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    case_json = input_dir / "case.json"

    # 1. 只读探查并尽早落盘诚实 partial result.json
    inspection = idata.inspect_directory(input_dir)
    vc.save_json(work_dir / "inspection_report.json", inspection)
    idata.init_partial_result(case_json if case_json.exists() else None, out_dir / "result.json", inspection)

    # 选择包含推荐图表且列数/行数最丰富的可用数据表
    candidates = [
        (i, ds) for i, ds in enumerate(inspection.get("datasets", []))
        if ds.get("recommended_charts")
    ]
    if not candidates:
        print("[PARTIAL] 未找到包含可用数值列的数据表，已保留诚实 partial result.json。", file=sys.stderr)
        return 1
    candidates.sort(key=lambda pair: (pair[1]["row_count"] > 0, pair[1]["column_count"], pair[1]["row_count"]), reverse=True)
    best_idx = candidates[0][0]

    # 2. 结合题面提示生成声明式 viz_spec.json
    hints = pv.parse_task_hints(input_dir)
    spec = pv.build_spec_from_inspection(
        inspection,
        dataset_index=best_idx,
        journal=journal_override or hints["journal"],
        column_layout=layout_override or hints["layout"],
        palette=palette_override or hints["palette"],
        error_bar=error_bar_override or hints["error_bar"],
        max_panels=4,
    )
    spec_path = work_dir / "viz_spec.json"
    vc.save_json(spec_path, spec)

    # 3. 执行渲染、图注、溯源与复跑脚本生成（并将探查歧义诚实写入 limitations/uncertainty）
    render_res = render_from_spec(spec_path, out_dir, force_stdlib=force_stdlib)
    ds_amb = inspection["datasets"][best_idx].get("ambiguities", [])
    if ds_amb:
        render_res["limitations"].extend([f"[歧义提示] {a}" for a in ds_amb])

    # 4. 填充完整 result.json 并执行独立核验闭环
    draft_ver = vv.verify_outputs(out_dir, case_json if case_json.exists() else None, None)
    _populate_contract_result(case_json if case_json.exists() else None, out_dir, inspection, render_res, draft_ver)
    final_ver = vv.verify_outputs(out_dir, case_json if case_json.exists() else None, out_dir / "result.json")
    vc.save_json(out_dir / "verification_report.json", final_ver)
    if not final_ver["overall_passed"]:
        # 诚实降级为 partial
        _populate_contract_result(case_json if case_json.exists() else None, out_dir, inspection, render_res, final_ver)

    print(
        f"[{'OK' if final_ver['overall_passed'] else 'FAIL'}] --auto 完成："
        f"后端={render_res['render_backend']}，面板={render_res['panel_count']}，"
        f"导出={list(render_res['exported_files'].keys())}，"
        f"核验={sum(c['passed'] for c in final_ver['checks'])}/{len(final_ver['checks'])}"
    )
    return 0 if final_ver["overall_passed"] else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="双后端科研数据可视化渲染引擎（支持 --auto 一键直跑）")
    ap.add_argument("--auto", action="store_true", help="一键读取 --input-dir 完成探查、智能选型、渲染、result.json 与独立核验")
    ap.add_argument("--input-dir", default="/input", help="--auto 模式的输入目录")
    ap.add_argument("--work-dir", default="/app/work", help="--auto 模式的工作目录")
    ap.add_argument("--spec", default=None, help="常规模式：viz_spec.json 路径")
    ap.add_argument("--out-dir", required=True, help="输出目录（如 /app/output）")
    ap.add_argument("--journal", default=None, help="可选：覆盖期刊预设")
    ap.add_argument("--layout", default=None, choices=["single", "medium", "double"], help="可选：覆盖栏宽布局")
    ap.add_argument("--palette", default=None, help="可选：覆盖分类色板")
    ap.add_argument("--error-bar", default=None, choices=["ci95", "sd", "se", "iqr", "none"], help="可选：覆盖误差棒定义")
    ap.add_argument("--force-stdlib", action="store_true", help="强制使用纯标准库 SVG 引擎（用于测试兜底路径）")
    args = ap.parse_args()

    if args.auto:
        return run_auto_pipeline(
            Path(args.input_dir),
            Path(args.work_dir),
            Path(args.out_dir),
            journal_override=args.journal,
            layout_override=args.layout,
            palette_override=args.palette,
            error_bar_override=args.error_bar,
            force_stdlib=args.force_stdlib,
        )

    if not args.spec:
        print("[ERROR] 请提供 --spec，或使用 --auto 一键直跑模式。", file=sys.stderr)
        return 2

    try:
        res = render_from_spec(Path(args.spec), Path(args.out_dir), force_stdlib=args.force_stdlib)
    except ValueError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        return 1
    print(f"[OK] 渲染完成（后端={res['render_backend']}，面板数={res['panel_count']}，导出={list(res['exported_files'].keys())}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
