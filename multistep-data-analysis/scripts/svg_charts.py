"""纯 Python 3 标准库矢量 SVG 图表渲染器（零第三方依赖）。

所有图表均直接从底层清洗后的数据与统计结果同源绘制，
显式标注坐标轴、样本量 n、聚合层级与误差定义（SD / SE / IQR）。
"""
from __future__ import annotations

import html
import math
from pathlib import Path
from typing import Any, Sequence

import stat_math

PALETTE = ("#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#0891b2", "#be123c", "#4d7c0f")


def _esc(s: Any) -> str:
    return html.escape(str(s), quote=True)


def _fmt_tick(v: float) -> str:
    if v == 0.0:
        return "0"
    av = abs(v)
    if av >= 10000 or av < 0.01:
        return f"{v:.2g}"
    if av >= 100:
        return f"{v:.0f}"
    if av >= 10:
        return f"{v:.1f}"
    return f"{v:.2f}"


def _nice_ticks(lo: float, hi: float, n_ticks: int = 5) -> list[float]:
    if not (math.isfinite(lo) and math.isfinite(hi)):
        return [0.0, 1.0]
    if lo == hi:
        return [lo - 1.0, lo, lo + 1.0]
    step = (hi - lo) / max(1, n_ticks - 1)
    return [lo + i * step for i in range(n_ticks)]


def _svg_header(width: int, height: int, title: str, subtitle: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="DejaVu Sans, Arial, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{width / 2:.1f}" y="28" text-anchor="middle" font-size="16" font-weight="bold" fill="#111827">{_esc(title)}</text>',
        f'<text x="{width / 2:.1f}" y="47" text-anchor="middle" font-size="11" fill="#4b5563">{_esc(subtitle)}</text>',
    ]


def render_histogram(values: Sequence[float], col_name: str, out_path: Path, bins: int | None = None) -> dict[str, Any]:
    clean = [float(v) for v in values if stat_math.is_finite_number(v)]
    if not clean:
        return {"skipped": True, "reason": "no_finite_values"}
    n = len(clean)
    lo, hi = min(clean), max(clean)
    if bins is None:
        bins = max(5, min(25, int(round(math.sqrt(n)))))
    if lo == hi:
        counts = [n]
        edges = [lo - 0.5, hi + 0.5]
    else:
        bw = (hi - lo) / bins
        edges = [lo + i * bw for i in range(bins + 1)]
        counts = [0] * bins
        for v in clean:
            idx = int((v - lo) / bw)
            if idx >= bins:
                idx = bins - 1
            counts[idx] += 1

    w, h = 720, 440
    pl, pr, pt, pb = 68, 28, 68, 66
    pw, ph = w - pl - pr, h - pt - pb
    max_c = max(counts) if counts else 1
    desc = stat_math.describe(clean)
    sd_txt = _fmt_tick(desc["sd"]) if desc["sd"] is not None else "NA"
    subtitle = f"n={n} | mean={_fmt_tick(desc['mean'])} | median={_fmt_tick(desc['median'])} | SD={sd_txt}"
    lines = _svg_header(w, h, f"Distribution: {col_name}", subtitle)
    lines.append(f'<line x1="{pl}" y1="{pt + ph}" x2="{pl + pw}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')
    lines.append(f'<line x1="{pl}" y1="{pt}" x2="{pl}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')

    for tv in _nice_ticks(0.0, float(max_c), 5):
        y = pt + ph - (tv / max_c) * ph
        lines.append(f'<line x1="{pl}" y1="{y:.1f}" x2="{pl + pw}" y2="{y:.1f}" stroke="#e5e7eb" stroke-width="0.8"/>')
        lines.append(f'<text x="{pl - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="10" fill="#374151">{_fmt_tick(tv)}</text>')

    bar_w = pw / len(counts)
    for i, c in enumerate(counts):
        bh = (c / max_c) * ph
        x = pl + i * bar_w
        y = pt + ph - bh
        lines.append(f'<rect x="{x + 1:.1f}" y="{y:.1f}" width="{max(1.0, bar_w - 2):.1f}" height="{bh:.1f}" fill="{PALETTE[0]}" fill-opacity="0.82" stroke="#1e40af" stroke-width="0.6"/>')

    for tv in _nice_ticks(edges[0], edges[-1], 6):
        x = pl + ((tv - edges[0]) / (edges[-1] - edges[0])) * pw
        lines.append(f'<text x="{x:.1f}" y="{pt + ph + 18}" text-anchor="middle" font-size="10" fill="#374151">{_fmt_tick(tv)}</text>')

    lines.append(f'<text x="{pl + pw / 2:.1f}" y="{h - 18}" text-anchor="middle" font-size="12" fill="#111827">{_esc(col_name)}</text>')
    lines.append(f'<text x="18" y="{pt + ph / 2:.1f}" text-anchor="middle" font-size="12" fill="#111827" transform="rotate(-90 18 {pt + ph / 2:.1f})">Count</text>')
    lines.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"skipped": False, "path": str(out_path), "chart_type": "histogram", "n": n, "bins": len(counts)}


def render_grouped_boxplot(
    groups: list[tuple[str, Sequence[float]]],
    value_col: str,
    group_col: str,
    out_path: Path,
) -> dict[str, Any]:
    clean_groups = [(name, sorted(float(v) for v in vals if stat_math.is_finite_number(v))) for name, vals in groups]
    clean_groups = [(name, vals) for name, vals in clean_groups if vals]
    if not clean_groups:
        return {"skipped": True, "reason": "no_nonempty_groups"}
    all_v = [v for _, vals in clean_groups for v in vals]
    lo, hi = min(all_v), max(all_v)
    pad = (hi - lo) * 0.08 if hi > lo else 1.0
    ylo, yhi = lo - pad, hi + pad

    w, h = 760, 460
    pl, pr, pt, pb = 72, 28, 68, 78
    pw, ph = w - pl - pr, h - pt - pb
    total_n = len(all_v)
    subtitle = f"n_total={total_n} | groups={len(clean_groups)} | Box=IQR (Q1-Q3), Line=Median, Whisker=1.5*IQR, Dots=Outliers"
    lines = _svg_header(w, h, f"{value_col} by {group_col}", subtitle)
    lines.append(f'<line x1="{pl}" y1="{pt + ph}" x2="{pl + pw}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')
    lines.append(f'<line x1="{pl}" y1="{pt}" x2="{pl}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')

    def ymap(v: float) -> float:
        return pt + ph - ((v - ylo) / (yhi - ylo)) * ph

    for tv in _nice_ticks(ylo, yhi, 5):
        y = ymap(tv)
        lines.append(f'<line x1="{pl}" y1="{y:.1f}" x2="{pl + pw}" y2="{y:.1f}" stroke="#e5e7eb" stroke-width="0.8"/>')
        lines.append(f'<text x="{pl - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="10" fill="#374151">{_fmt_tick(tv)}</text>')

    slot_w = pw / len(clean_groups)
    box_w = min(56.0, slot_w * 0.52)
    for i, (gname, vals) in enumerate(clean_groups):
        cx = pl + (i + 0.5) * slot_w
        color = PALETTE[i % len(PALETTE)]
        q1 = stat_math.quantile_linear(vals, 0.25)
        med = stat_math.quantile_linear(vals, 0.5)
        q3 = stat_math.quantile_linear(vals, 0.75)
        assert q1 is not None and med is not None and q3 is not None
        iqr = q3 - q1
        w_lo_bound = q1 - 1.5 * iqr
        w_hi_bound = q3 + 1.5 * iqr
        inliers = [v for v in vals if w_lo_bound <= v <= w_hi_bound]
        whisk_lo = min(inliers) if inliers else vals[0]
        whisk_hi = max(inliers) if inliers else vals[-1]
        outliers = [v for v in vals if v < w_lo_bound or v > w_hi_bound]

        lines.append(f'<line x1="{cx:.1f}" y1="{ymap(whisk_lo):.1f}" x2="{cx:.1f}" y2="{ymap(whisk_hi):.1f}" stroke="#374151" stroke-width="1.2"/>')
        lines.append(f'<line x1="{cx - box_w * 0.28:.1f}" y1="{ymap(whisk_lo):.1f}" x2="{cx + box_w * 0.28:.1f}" y2="{ymap(whisk_lo):.1f}" stroke="#374151" stroke-width="1.2"/>')
        lines.append(f'<line x1="{cx - box_w * 0.28:.1f}" y1="{ymap(whisk_hi):.1f}" x2="{cx + box_w * 0.28:.1f}" y2="{ymap(whisk_hi):.1f}" stroke="#374151" stroke-width="1.2"/>')
        by = ymap(q3)
        bh = max(1.0, ymap(q1) - by)
        lines.append(f'<rect x="{cx - box_w / 2:.1f}" y="{by:.1f}" width="{box_w:.1f}" height="{bh:.1f}" fill="{color}" fill-opacity="0.35" stroke="{color}" stroke-width="1.6"/>')
        lines.append(f'<line x1="{cx - box_w / 2:.1f}" y1="{ymap(med):.1f}" x2="{cx + box_w / 2:.1f}" y2="{ymap(med):.1f}" stroke="#111827" stroke-width="2.0"/>')
        for ov in outliers[:60]:
            lines.append(f'<circle cx="{cx:.1f}" cy="{ymap(ov):.1f}" r="2.8" fill="none" stroke="{color}" stroke-width="1.1"/>')
        label = gname[:16] + ("..." if len(gname) > 16 else "")
        lines.append(f'<text x="{cx:.1f}" y="{pt + ph + 18}" text-anchor="middle" font-size="10.5" fill="#111827">{_esc(label)}</text>')
        lines.append(f'<text x="{cx:.1f}" y="{pt + ph + 33}" text-anchor="middle" font-size="9.5" fill="#6b7280">n={len(vals)}</text>')

    lines.append(f'<text x="{pl + pw / 2:.1f}" y="{h - 16}" text-anchor="middle" font-size="12" fill="#111827">{_esc(group_col)}</text>')
    lines.append(f'<text x="18" y="{pt + ph / 2:.1f}" text-anchor="middle" font-size="12" fill="#111827" transform="rotate(-90 18 {pt + ph / 2:.1f})">{_esc(value_col)}</text>')
    lines.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"skipped": False, "path": str(out_path), "chart_type": "grouped_boxplot", "n": total_n, "groups": len(clean_groups)}


def render_scatter_regression(
    xs: Sequence[float],
    ys: Sequence[float],
    x_name: str,
    y_name: str,
    out_path: Path,
) -> dict[str, Any]:
    pairs = [(float(x), float(y)) for x, y in zip(xs, ys) if stat_math.is_finite_number(x) and stat_math.is_finite_number(y)]
    if len(pairs) < 3:
        return {"skipped": True, "reason": "fewer_than_3_valid_pairs"}
    xvals = [p[0] for p in pairs]
    yvals = [p[1] for p in pairs]
    corr = stat_math.correlation_pair(xvals, yvals)
    ols = stat_math.ols_regression(yvals, [(x_name, xvals)])
    xlo, xhi = min(xvals), max(xvals)
    ylo, yhi = min(yvals), max(yvals)
    xpad = (xhi - xlo) * 0.06 if xhi > xlo else 1.0
    ypad = (yhi - ylo) * 0.08 if yhi > ylo else 1.0
    xlo, xhi = xlo - xpad, xhi + xpad
    ylo, yhi = ylo - ypad, yhi + ypad

    w, h = 720, 460
    pl, pr, pt, pb = 72, 28, 68, 64
    pw, ph = w - pl - pr, h - pt - pb

    def xmap(v: float) -> float:
        return pl + ((v - xlo) / (xhi - xlo)) * pw

    def ymap(v: float) -> float:
        return pt + ph - ((v - ylo) / (yhi - ylo)) * ph

    r_str = _fmt_tick(corr["pearson_r"]) if corr["pearson_r"] is not None else "NA"
    rho_str = _fmt_tick(corr["spearman_rho"]) if corr["spearman_rho"] is not None else "NA"
    r2_str = _fmt_tick(ols["r_squared"]) if ols.get("r_squared") is not None else "NA"
    subtitle = f"n={len(pairs)} | Pearson r={r_str} | Spearman rho={rho_str} | OLS R2={r2_str}"
    lines = _svg_header(w, h, f"{y_name} vs {x_name}", subtitle)
    lines.append(f'<line x1="{pl}" y1="{pt + ph}" x2="{pl + pw}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')
    lines.append(f'<line x1="{pl}" y1="{pt}" x2="{pl}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')

    for tv in _nice_ticks(ylo, yhi, 5):
        y = ymap(tv)
        lines.append(f'<line x1="{pl}" y1="{y:.1f}" x2="{pl + pw}" y2="{y:.1f}" stroke="#e5e7eb" stroke-width="0.8"/>')
        lines.append(f'<text x="{pl - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="10" fill="#374151">{_fmt_tick(tv)}</text>')
    for tv in _nice_ticks(xlo, xhi, 5):
        x = xmap(tv)
        lines.append(f'<text x="{x:.1f}" y="{pt + ph + 18}" text-anchor="middle" font-size="10" fill="#374151">{_fmt_tick(tv)}</text>')

    step = max(1, len(pairs) // 1500)
    for x, y in pairs[::step]:
        lines.append(f'<circle cx="{xmap(x):.1f}" cy="{ymap(y):.1f}" r="2.6" fill="{PALETTE[0]}" fill-opacity="0.58"/>')

    if "coefficients" in ols and len(ols["coefficients"]) == 2:
        b0 = ols["coefficients"][0]["coef"]
        b1 = ols["coefficients"][1]["coef"]
        if b0 is not None and b1 is not None:
            lx1, lx2 = min(xvals), max(xvals)
            ly1, ly2 = b0 + b1 * lx1, b0 + b1 * lx2
            lines.append(f'<line x1="{xmap(lx1):.1f}" y1="{ymap(ly1):.1f}" x2="{xmap(lx2):.1f}" y2="{ymap(ly2):.1f}" stroke="{PALETTE[1]}" stroke-width="2.0" stroke-dasharray="6,3"/>')

    lines.append(f'<text x="{pl + pw / 2:.1f}" y="{h - 16}" text-anchor="middle" font-size="12" fill="#111827">{_esc(x_name)}</text>')
    lines.append(f'<text x="18" y="{pt + ph / 2:.1f}" text-anchor="middle" font-size="12" fill="#111827" transform="rotate(-90 18 {pt + ph / 2:.1f})">{_esc(y_name)}</text>')
    lines.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"skipped": False, "path": str(out_path), "chart_type": "scatter_ols", "n": len(pairs), "plotted_points": len(pairs[::step])}


def _corr_color(r: float | None) -> str:
    if r is None or not math.isfinite(r):
        return "#f3f4f6"
    r = max(-1.0, min(1.0, r))
    if r >= 0.0:
        t = r
        red = int(round(255 - t * (255 - 37)))
        green = int(round(255 - t * (255 - 99)))
        blue = int(round(255 - t * (255 - 235)))
    else:
        t = -r
        red = int(round(255 - t * (255 - 220)))
        green = int(round(255 - t * (255 - 38)))
        blue = int(round(255 - t * (255 - 38)))
    return f"rgb({red},{green},{blue})"


def render_corr_heatmap(cols: list[str], matrix: list[list[float | None]], out_path: Path, method_label: str = "Pearson r") -> dict[str, Any]:
    k = len(cols)
    if k < 2:
        return {"skipped": True, "reason": "fewer_than_2_columns"}
    cell = max(38, min(68, int(520 / k)))
    pl, pt, pr, pb = 138, 76, 36, 126
    w = pl + k * cell + pr
    h = pt + k * cell + pb
    lines = _svg_header(w, h, f"Correlation Heatmap ({method_label})", f"k={k} numeric variables | Blue=+1, White=0, Red=-1")

    for i in range(k):
        for j in range(k):
            val = matrix[i][j]
            x = pl + j * cell
            y = pt + i * cell
            fill = _corr_color(val)
            txt_color = "#ffffff" if (val is not None and abs(val) > 0.62) else "#111827"
            lines.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" fill="{fill}" stroke="#ffffff" stroke-width="1"/>')
            txt = f"{val:.2f}" if (val is not None and math.isfinite(val)) else "NA"
            lines.append(f'<text x="{x + cell / 2:.1f}" y="{y + cell / 2 + 4:.1f}" text-anchor="middle" font-size="{9 if k > 10 else 10}" fill="{txt_color}">{txt}</text>')

    for i, name in enumerate(cols):
        short = name[:18] + ("..." if len(name) > 18 else "")
        y = pt + (i + 0.5) * cell + 4
        lines.append(f'<text x="{pl - 8}" y="{y:.1f}" text-anchor="end" font-size="10" fill="#111827">{_esc(short)}</text>')
        x = pl + (i + 0.5) * cell
        yb = pt + k * cell + 12
        lines.append(f'<text x="{x:.1f}" y="{yb}" text-anchor="end" font-size="10" fill="#111827" transform="rotate(-40 {x:.1f} {yb})">{_esc(short)}</text>')

    lines.append("</svg>")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"skipped": False, "path": str(out_path), "chart_type": "correlation_heatmap", "k": k}
