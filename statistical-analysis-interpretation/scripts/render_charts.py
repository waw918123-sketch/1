#!/usr/bin/env python3
"""科研统计多格式图表渲染器。

优先检测并使用 matplotlib 输出：
- 300 dpi PNG 预览图
- PDF 矢量图（pdf.fonttype=42, ps.fonttype=42 可编辑 TrueType 字体）
- SVG 矢量图

支持五类图表：直方图（含正态参考线）、分组箱线图（叠散点/异常点）、
Q-Q 正态概率图、散点回归+95%置信带与残差双联图、相关系数热图。

若环境未安装 matplotlib，则自动降级为纯 Python 3 标准库高质量 SVG 矢量图，
并诚实返回 backend="stdlib_svg_fallback" 与限制说明（不伪造 PNG/PDF）。
"""

from __future__ import annotations

import html
import math
import random
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import stats_core as sc

_HAS_MPL = False
_MPL = None
_PLT = None
try:
    import matplotlib as _mpl_mod  # type: ignore
    _mpl_mod.use("Agg")
    import matplotlib.pyplot as _plt_mod  # type: ignore
    _mpl_mod.rcParams["pdf.fonttype"] = 42
    _mpl_mod.rcParams["ps.fonttype"] = 42
    _mpl_mod.rcParams["axes.unicode_minus"] = False
    _mpl_mod.rcParams["font.sans-serif"] = [
        "DejaVu Sans", "Noto Sans CJK SC", "Microsoft YaHei", "SimHei", "Arial"
    ]
    _HAS_MPL = True
    _MPL = _mpl_mod
    _PLT = _plt_mod
except Exception:
    _HAS_MPL = False

_PALETTE = ["#2563eb", "#059669", "#d97706", "#dc2626", "#7c3aed", "#0891b2", "#db2777", "#65a30d"]


def get_chart_backend_info() -> Dict[str, Any]:
    if _HAS_MPL and _MPL is not None:
        return {
            "backend": "matplotlib",
            "matplotlib_version": getattr(_MPL, "__version__", "unknown"),
            "formats": ["png_300dpi", "pdf_type42", "svg"],
            "pdf_fonttype": 42,
            "limitation": "",
        }
    return {
        "backend": "stdlib_svg_fallback",
        "matplotlib_version": None,
        "formats": ["svg"],
        "pdf_fonttype": None,
        "limitation": "当前运行环境未安装 matplotlib，已自动降级为纯标准库 SVG 矢量图；未生成 300dpi PNG/PDF 预览。",
    }


def _fmt(x: Any, digits: int = 3) -> str:
    if x is None:
        return "NA"
    if isinstance(x, (int, float)):
        if math.isnan(x):
            return "NaN"
        if math.isinf(x):
            return "inf" if x > 0 else "-inf"
        if x != 0.0 and abs(x) < 1e-3:
            return f"{x:.2e}"
        return f"{x:.{digits}f}"
    return str(x)


def _save_mpl_figure(fig, stem_path: Path) -> Dict[str, str]:
    stem_path.parent.mkdir(parents=True, exist_ok=True)
    png_p = stem_path.with_suffix(".png")
    pdf_p = stem_path.with_suffix(".pdf")
    svg_p = stem_path.with_suffix(".svg")
    fig.savefig(png_p, dpi=300, bbox_inches="tight")
    fig.savefig(pdf_p, bbox_inches="tight")
    fig.savefig(svg_p, bbox_inches="tight")
    _PLT.close(fig)
    return {"png": str(png_p), "pdf": str(pdf_p), "svg": str(svg_p)}


def _rel_paths(paths: Dict[str, str], base_dir: Path) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for k, v in paths.items():
        try:
            out[k] = str(Path(v).relative_to(base_dir)).replace("\\", "/")
        except ValueError:
            out[k] = str(v).replace("\\", "/")
    return out


def _heat_color(r: float) -> str:
    """将 r ∈ [-1, 1] 映射为蓝-白-红发散色。"""
    t = max(-1.0, min(1.0, r))
    if t >= 0.0:
        rr = int(255 - (255 - 185) * t)
        gg = int(255 - (255 - 28) * t)
        bb = int(255 - (255 - 28) * t)
    else:
        u = -t
        rr = int(255 - (255 - 29) * u)
        gg = int(255 - (255 - 78) * u)
        bb = int(255 - (255 - 216) * u)
    return f"#{rr:02x}{gg:02x}{bb:02x}"


# ---------------------------------------------------------------------------
# 1. 直方图 + 正态拟合曲线 + 均值/中位数线
# ---------------------------------------------------------------------------

def render_histogram(
    stem_path: Path,
    base_dir: Path,
    values: Sequence[float],
    title: str,
    x_label: str,
) -> Dict[str, str]:
    xs = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if len(xs) < 2:
        return {}
    n = len(xs)
    mu = sc.mean_val(xs)
    sd = sc.sd_sample(xs, ddof=1)
    med = sc.quantile(sorted(xs), 0.5)
    vmin, vmax = min(xs), max(xs)
    bins = max(5, min(30, int(round(math.sqrt(n)))))
    if vmax <= vmin:
        vmin -= 0.5
        vmax += 0.5
    bw = (vmax - vmin) / bins

    if _HAS_MPL and _PLT is not None:
        fig, ax = _PLT.subplots(figsize=(6.8, 4.2))
        ax.hist(xs, bins=bins, density=True, color="#3b82f6", alpha=0.55, edgecolor="#1e3a8a", linewidth=0.7)
        if sd > 0:
            grid = [vmin + (vmax - vmin) * i / 120.0 for i in range(121)]
            pdf = [(1.0 / (sd * math.sqrt(2.0 * math.pi))) * math.exp(-0.5 * ((g - mu) / sd) ** 2) for g in grid]
            ax.plot(grid, pdf, color="#dc2626", linewidth=1.8, label="Normal fit")
        ax.axvline(mu, color="#b91c1c", linestyle="--", linewidth=1.3, label=f"Mean={_fmt(mu,2)}")
        ax.axvline(med, color="#047857", linestyle=":", linewidth=1.5, label=f"Median={_fmt(med,2)}")
        ax.set_title(title, fontsize=12, fontweight="bold")
        ax.set_xlabel(x_label)
        ax.set_ylabel("Density")
        ax.legend(fontsize=8, frameon=True)
        ax.grid(axis="y", alpha=0.25)
        return _rel_paths(_save_mpl_figure(fig, stem_path), base_dir)

    # SVG fallback
    counts = [0] * bins
    for v in xs:
        idx = min(bins - 1, max(0, int((v - vmin) / bw)))
        counts[idx] += 1
    dens = [c / (n * bw) for c in counts]
    max_d = max(dens) if dens else 1.0
    if sd > 0:
        max_d = max(max_d, 1.0 / (sd * math.sqrt(2.0 * math.pi)))
    yhi = max_d * 1.15 if max_d > 0 else 1.0
    w, h = 720, 400
    ml, mr, mt, mb = 72, 28, 50, 62
    pw, ph = w - ml - mr, h - mt - mb

    def sx(v: float) -> float:
        return ml + (v - vmin) / (vmax - vmin) * pw

    def sy(d: float) -> float:
        return mt + ph - (d / yhi) * ph

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="28" text-anchor="middle" font-family="sans-serif" font-size="15" font-weight="bold" fill="#1e293b">{html.escape(title)}</text>',
        f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#475569" stroke-width="1.4"/>',
        f'<line x1="{ml}" y1="{mt+ph}" x2="{ml+pw}" y2="{mt+ph}" stroke="#475569" stroke-width="1.4"/>',
    ]
    for i, d in enumerate(dens):
        bx = sx(vmin + i * bw)
        bx2 = sx(vmin + (i + 1) * bw)
        by = sy(d)
        bh = mt + ph - by
        parts.append(f'<rect x="{bx:.1f}" y="{by:.1f}" width="{max(1.0, bx2-bx-1):.1f}" height="{max(0.0, bh):.1f}" fill="#3b82f6" fill-opacity="0.52" stroke="#1e3a8a" stroke-width="0.7"/>')
    if sd > 0:
        pts = []
        for i in range(81):
            gv = vmin + (vmax - vmin) * i / 80.0
            pv = (1.0 / (sd * math.sqrt(2.0 * math.pi))) * math.exp(-0.5 * ((gv - mu) / sd) ** 2)
            pts.append(f"{sx(gv):.1f},{sy(pv):.1f}")
        parts.append(f'<polyline fill="none" stroke="#dc2626" stroke-width="2" points="{" ".join(pts)}"/>')
    parts.append(f'<line x1="{sx(mu):.1f}" y1="{mt}" x2="{sx(mu):.1f}" y2="{mt+ph}" stroke="#b91c1c" stroke-width="1.5" stroke-dasharray="5,3"/>')
    parts.append(f'<line x1="{sx(med):.1f}" y1="{mt}" x2="{sx(med):.1f}" y2="{mt+ph}" stroke="#047857" stroke-width="1.6" stroke-dasharray="2,3"/>')
    for i in range(5):
        xv = vmin + (vmax - vmin) * i / 4.0
        parts.append(f'<text x="{sx(xv):.1f}" y="{mt+ph+18}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#475569">{_fmt(xv,2)}</text>')
    parts.append(f'<text x="{ml+pw/2:.1f}" y="{h-16}" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#334155">{html.escape(x_label)}</text>')
    parts.append(f'<text x="{ml+pw-4}" y="{mt+16}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#334155">n={n} | Mean={_fmt(mu,2)} (red) | Median={_fmt(med,2)} (green)</text>')
    parts.append("</svg>")
    svg_p = stem_path.with_suffix(".svg")
    svg_p.parent.mkdir(parents=True, exist_ok=True)
    svg_p.write_text("\n".join(parts), encoding="utf-8")
    return _rel_paths({"svg": str(svg_p)}, base_dir)


# ---------------------------------------------------------------------------
# 2. 分组箱线图 + 抖动散点叠加 + 离群高亮
# ---------------------------------------------------------------------------

def render_boxplot(
    stem_path: Path,
    base_dir: Path,
    groups: Dict[str, List[float]],
    title: str,
    y_label: str,
    seed: int = 42,
) -> Dict[str, str]:
    names = list(groups.keys())
    all_vals = [v for vals in groups.values() for v in vals]
    if not names or not all_vals:
        return {}
    rng = random.Random(seed)

    if _HAS_MPL and _PLT is not None:
        fig, ax = _PLT.subplots(figsize=(max(6.4, 1.35 * len(names) + 2.5), 4.4))
        data = [groups[nm] for nm in names]
        bp = ax.boxplot(data, patch_artist=True, showfliers=False)
        ax.set_xticks(range(1, len(names) + 1))
        ax.set_xticklabels([f"{nm}\n(n={len(groups[nm])})" for nm in names])
        for i, box in enumerate(bp["boxes"]):
            col = _PALETTE[i % len(_PALETTE)]
            box.set(facecolor=col, alpha=0.25, edgecolor=col, linewidth=1.6)
        for med in bp["medians"]:
            med.set(color="#0f172a", linewidth=2.0)
        for i, nm in enumerate(names, start=1):
            vals = sorted(groups[nm])
            q1, q3 = sc.quantile(vals, 0.25), sc.quantile(vals, 0.75)
            iqr = q3 - q1
            step = max(1, len(vals) // 120)
            for v in vals[::step]:
                is_out = (v < q1 - 1.5 * iqr or v > q3 + 1.5 * iqr)
                jx = i + rng.uniform(-0.18, 0.18)
                ax.scatter([jx], [v], s=18 if is_out else 11, color="#dc2626" if is_out else _PALETTE[(i - 1) % len(_PALETTE)], alpha=0.75 if is_out else 0.42, zorder=3)
        ax.set_title(title, fontsize=12, fontweight="bold")
        ax.set_ylabel(y_label)
        ax.grid(axis="y", alpha=0.25)
        return _rel_paths(_save_mpl_figure(fig, stem_path), base_dir)

    # SVG fallback (boxplot + jittered scatter)
    vmin, vmax = min(all_vals), max(all_vals)
    pad = (vmax - vmin) * 0.1 if vmax > vmin else 1.0
    ylo, yhi = vmin - pad, vmax + pad
    w, h = 760, 420
    ml, mr, mt, mb = 78, 30, 50, 74
    pw, ph = w - ml - mr, h - mt - mb

    def sy(v: float) -> float:
        return mt + ph - (v - ylo) / (yhi - ylo) * ph

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="28" text-anchor="middle" font-family="sans-serif" font-size="15" font-weight="bold" fill="#1e293b">{html.escape(title)}</text>',
        f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#475569" stroke-width="1.5"/>',
        f'<line x1="{ml}" y1="{mt+ph}" x2="{ml+pw}" y2="{mt+ph}" stroke="#475569" stroke-width="1.5"/>',
    ]
    for i in range(6):
        tv = ylo + (yhi - ylo) * i / 5.0
        yy = sy(tv)
        parts.append(f'<line x1="{ml-5}" y1="{yy:.1f}" x2="{ml+pw}" y2="{yy:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        parts.append(f'<text x="{ml-10}" y="{yy+4:.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#475569">{_fmt(tv,2)}</text>')
    parts.append(f'<text x="20" y="{mt + ph/2:.1f}" transform="rotate(-90 20 {mt + ph/2:.1f})" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#334155">{html.escape(y_label)}</text>')
    step = pw / max(1, len(names))
    bw = min(68.0, step * 0.46)
    for idx, nm in enumerate(names):
        vals = sorted(groups[nm])
        if not vals:
            continue
        cx = ml + step * (idx + 0.5)
        q1, med, q3 = sc.quantile(vals, 0.25), sc.quantile(vals, 0.5), sc.quantile(vals, 0.75)
        iqr = q3 - q1
        wlo = min([v for v in vals if v >= q1 - 1.5 * iqr] or [vals[0]])
        whi = max([v for v in vals if v <= q3 + 1.5 * iqr] or [vals[-1]])
        col = _PALETTE[idx % len(_PALETTE)]
        parts.append(f'<line x1="{cx:.1f}" y1="{sy(wlo):.1f}" x2="{cx:.1f}" y2="{sy(whi):.1f}" stroke="{col}" stroke-width="1.6"/>')
        parts.append(f'<line x1="{cx-bw*0.26:.1f}" y1="{sy(wlo):.1f}" x2="{cx+bw*0.26:.1f}" y2="{sy(wlo):.1f}" stroke="{col}" stroke-width="1.6"/>')
        parts.append(f'<line x1="{cx-bw*0.26:.1f}" y1="{sy(whi):.1f}" x2="{cx+bw*0.26:.1f}" y2="{sy(whi):.1f}" stroke="{col}" stroke-width="1.6"/>')
        parts.append(f'<rect x="{cx-bw/2:.1f}" y="{sy(q3):.1f}" width="{bw:.1f}" height="{max(1.5, sy(q1)-sy(q3)):.1f}" fill="{col}" fill-opacity="0.2" stroke="{col}" stroke-width="1.7"/>')
        parts.append(f'<line x1="{cx-bw/2:.1f}" y1="{sy(med):.1f}" x2="{cx+bw/2:.1f}" y2="{sy(med):.1f}" stroke="#0f172a" stroke-width="2.2"/>')
        stride = max(1, len(vals) // 100)
        for v in vals[::stride]:
            is_out = (v < q1 - 1.5 * iqr or v > q3 + 1.5 * iqr)
            jx = cx + rng.uniform(-bw * 0.34, bw * 0.34)
            parts.append(f'<circle cx="{jx:.1f}" cy="{sy(v):.1f}" r="{3.2 if is_out else 2.2}" fill="{"#dc2626" if is_out else col}" fill-opacity="{0.82 if is_out else 0.42}"/>')
        parts.append(f'<text x="{cx:.1f}" y="{mt+ph+22}" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#1e293b">{html.escape(str(nm)[:18])}</text>')
        parts.append(f'<text x="{cx:.1f}" y="{mt+ph+38}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="#64748b">n={len(vals)}</text>')
    parts.append("</svg>")
    svg_p = stem_path.with_suffix(".svg")
    svg_p.parent.mkdir(parents=True, exist_ok=True)
    svg_p.write_text("\n".join(parts), encoding="utf-8")
    return _rel_paths({"svg": str(svg_p)}, base_dir)


# ---------------------------------------------------------------------------
# 3. Q-Q 正态概率图
# ---------------------------------------------------------------------------

def render_qq(
    stem_path: Path,
    base_dir: Path,
    values: Sequence[float],
    title: str,
    sw_result: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    xs = sorted(float(v) for v in values if v is not None and math.isfinite(float(v)))
    n = len(xs)
    if n < 3:
        return {}
    theo = [sc.norm_ppf((i + 1 - 0.375) / (n + 0.25)) for i in range(n)]
    # 参考线通过 Q1/Q3
    yq1, yq3 = sc.quantile(xs, 0.25), sc.quantile(xs, 0.75)
    xq1, xq3 = sc.norm_ppf(0.25), sc.norm_ppf(0.75)
    slope = (yq3 - yq1) / (xq3 - xq1) if (xq3 - xq1) != 0 else 1.0
    intercept = yq1 - slope * xq1
    badge = ""
    if sw_result and sw_result.get("W") is not None:
        badge = f"Shapiro-Wilk W={_fmt(sw_result['W'],3)}, p={_fmt(sw_result.get('p_value'),3)}"

    if _HAS_MPL and _PLT is not None:
        fig, ax = _PLT.subplots(figsize=(5.6, 4.4))
        ax.scatter(theo, xs, s=16, alpha=0.65, color="#2563eb")
        lx = [theo[0], theo[-1]]
        ax.plot(lx, [intercept + slope * t for t in lx], color="#dc2626", linewidth=1.6, linestyle="--", label="Q1-Q3 ref line")
        if badge:
            ax.text(0.04, 0.92, badge, transform=ax.transAxes, fontsize=8.5, bbox=dict(boxstyle="round", facecolor="#f8fafc", edgecolor="#cbd5e1"))
        ax.set_title(title, fontsize=12, fontweight="bold")
        ax.set_xlabel("Theoretical Normal Quantiles")
        ax.set_ylabel("Sample Quantiles")
        ax.grid(alpha=0.25)
        ax.legend(loc="lower right", fontsize=8)
        return _rel_paths(_save_mpl_figure(fig, stem_path), base_dir)

    xlo, xhi = min(theo) - 0.2, max(theo) + 0.2
    ylo, yhi = min(xs), max(xs)
    pad = (yhi - ylo) * 0.1 if yhi > ylo else 1.0
    ylo -= pad
    yhi += pad
    w, h = 620, 420
    ml, mr, mt, mb = 72, 26, 50, 56
    pw, ph = w - ml - mr, h - mt - mb

    def sx(v: float) -> float:
        return ml + (v - xlo) / (xhi - xlo) * pw

    def sy(v: float) -> float:
        return mt + ph - (v - ylo) / (yhi - ylo) * ph

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="28" text-anchor="middle" font-family="sans-serif" font-size="15" font-weight="bold" fill="#1e293b">{html.escape(title)}</text>',
        f'<line x1="{ml}" y1="{mt}" x2="{ml}" y2="{mt+ph}" stroke="#475569" stroke-width="1.4"/>',
        f'<line x1="{ml}" y1="{mt+ph}" x2="{ml+pw}" y2="{mt+ph}" stroke="#475569" stroke-width="1.4"/>',
        f'<line x1="{sx(theo[0]):.1f}" y1="{sy(intercept + slope * theo[0]):.1f}" x2="{sx(theo[-1]):.1f}" y2="{sy(intercept + slope * theo[-1]):.1f}" stroke="#dc2626" stroke-width="1.7" stroke-dasharray="5,3"/>',
    ]
    stride = max(1, n // 400)
    for tx, yv in zip(theo[::stride], xs[::stride]):
        parts.append(f'<circle cx="{sx(tx):.1f}" cy="{sy(yv):.1f}" r="2.8" fill="#2563eb" fill-opacity="0.65"/>')
    if badge:
        parts.append(f'<text x="{ml+10}" y="{mt+20}" font-family="sans-serif" font-size="11" fill="#0f172a">{html.escape(badge)}</text>')
    parts.append(f'<text x="{ml+pw/2:.1f}" y="{h-14}" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#334155">Theoretical Normal Quantiles</text>')
    parts.append(f'<text x="20" y="{mt+ph/2:.1f}" transform="rotate(-90 20 {mt+ph/2:.1f})" text-anchor="middle" font-family="sans-serif" font-size="12" fill="#334155">Sample Quantiles</text>')
    parts.append("</svg>")
    svg_p = stem_path.with_suffix(".svg")
    svg_p.parent.mkdir(parents=True, exist_ok=True)
    svg_p.write_text("\n".join(parts), encoding="utf-8")
    return _rel_paths({"svg": str(svg_p)}, base_dir)


# ---------------------------------------------------------------------------
# 4. 散点回归 + 95% 置信带 + 残差图（双联图）
# ---------------------------------------------------------------------------

def render_scatter_residual(
    stem_path: Path,
    base_dir: Path,
    xs: Sequence[float],
    ys: Sequence[float],
    title: str,
    x_label: str,
    y_label: str,
    slope: Optional[float] = None,
    intercept: Optional[float] = None,
    r_val: Optional[float] = None,
) -> Dict[str, str]:
    pairs = [(float(a), float(b)) for a, b in zip(xs, ys) if a is not None and b is not None and math.isfinite(float(a)) and math.isfinite(float(b))]
    if len(pairs) < 3:
        return {}
    px = [a for a, _ in pairs]
    py = [b for _, b in pairs]
    n = len(pairs)
    if slope is None or intercept is None:
        ols = sc.ols_regression([[a] for a in px], py, [x_label])
        if ols.get("status") == "ok":
            intercept = ols["coefficients"][0]["estimate"]
            slope = ols["coefficients"][1]["estimate"]
    fitted = [(intercept + slope * a) if (slope is not None and intercept is not None) else a for a in px]
    resids = [b - f for b, f in zip(py, fitted)]
    mx = sc.mean_val(px)
    sxx = math.fsum((a - mx) ** 2 for a in px)
    mse = math.fsum(e * e for e in resids) / max(1, n - 2)
    t_crit = sc.t_ppf(0.975, float(max(1, n - 2)))

    if _HAS_MPL and _PLT is not None:
        fig, (ax1, ax2) = _PLT.subplots(1, 2, figsize=(10.2, 4.2))
        ax1.scatter(px, py, s=16, alpha=0.55, color="#2563eb")
        if slope is not None and intercept is not None and sxx > 0:
            grid = [min(px) + (max(px) - min(px)) * i / 80.0 for i in range(81)]
            yhat = [intercept + slope * g for g in grid]
            band = [t_crit * math.sqrt(mse * (1.0 / n + ((g - mx) ** 2) / sxx)) for g in grid]
            ax1.plot(grid, yhat, color="#dc2626", linewidth=1.8, label="OLS fit")
            ax1.fill_between(grid, [y - b for y, b in zip(yhat, band)], [y + b for y, b in zip(yhat, band)], color="#dc2626", alpha=0.14, label="95% mean CI")
            ax1.legend(fontsize=8)
        sub_t = f"{title}" + (f" (r={_fmt(r_val,3)})" if r_val is not None else "")
        ax1.set_title(sub_t, fontsize=11, fontweight="bold")
        ax1.set_xlabel(x_label)
        ax1.set_ylabel(y_label)
        ax1.grid(alpha=0.25)

        ax2.scatter(fitted, resids, s=16, alpha=0.55, color="#059669")
        ax2.axhline(0.0, color="#dc2626", linestyle="--", linewidth=1.4)
        ax2.set_title("Residuals vs Fitted", fontsize=11, fontweight="bold")
        ax2.set_xlabel("Fitted values")
        ax2.set_ylabel("Residuals")
        ax2.grid(alpha=0.25)
        fig.tight_layout()
        return _rel_paths(_save_mpl_figure(fig, stem_path), base_dir)

    # Pure SVG 2-panel
    w, h = 960, 410
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="26" text-anchor="middle" font-family="sans-serif" font-size="15" font-weight="bold" fill="#1e293b">{html.escape(title)} (OLS + Residuals)</text>',
    ]
    # Left panel: x=68..455
    lml, lpw, mt, ph = 68, 385, 52, 290
    xlo, xhi = min(px), max(px)
    ylo, yhi = min(py), max(py)
    pxp = (xhi - xlo) * 0.08 if xhi > xlo else 1.0
    pyp = (yhi - ylo) * 0.08 if yhi > ylo else 1.0
    xlo -= pxp; xhi += pxp; ylo -= pyp; yhi += pyp
    sx1 = lambda v: lml + (v - xlo) / (xhi - xlo) * lpw
    sy1 = lambda v: mt + ph - (v - ylo) / (yhi - ylo) * ph
    parts.append(f'<line x1="{lml}" y1="{mt}" x2="{lml}" y2="{mt+ph}" stroke="#475569" stroke-width="1.3"/>')
    parts.append(f'<line x1="{lml}" y1="{mt+ph}" x2="{lml+lpw}" y2="{mt+ph}" stroke="#475569" stroke-width="1.3"/>')
    stride = max(1, n // 450)
    for a, b in zip(px[::stride], py[::stride]):
        parts.append(f'<circle cx="{sx1(a):.1f}" cy="{sy1(b):.1f}" r="2.6" fill="#2563eb" fill-opacity="0.52"/>')
    if slope is not None and intercept is not None:
        parts.append(f'<line x1="{sx1(min(px)):.1f}" y1="{sy1(intercept+slope*min(px)):.1f}" x2="{sx1(max(px)):.1f}" y2="{sy1(intercept+slope*max(px)):.1f}" stroke="#dc2626" stroke-width="1.9"/>')
    parts.append(f'<text x="{lml+lpw/2:.1f}" y="{h-22}" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#334155">{html.escape(x_label)}</text>')
    parts.append(f'<text x="{lml+lpw-4}" y="{mt+15}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#1e293b">r={_fmt(r_val,3)} | n={n}</text>')

    # Right panel: residuals vs fitted
    rml, rpw = 538, 385
    fxlo, fxhi = min(fitted), max(fitted)
    fpad = (fxhi - fxlo) * 0.08 if fxhi > fxlo else 1.0
    fxlo -= fpad; fxhi += fpad
    rmax = max(abs(e) for e in resids) * 1.15 if resids else 1.0
    if rmax <= 0:
        rmax = 1.0
    sx2 = lambda v: rml + (v - fxlo) / (fxhi - fxlo) * rpw
    sy2 = lambda v: mt + ph - (v + rmax) / (2.0 * rmax) * ph
    parts.append(f'<line x1="{rml}" y1="{mt}" x2="{rml}" y2="{mt+ph}" stroke="#475569" stroke-width="1.3"/>')
    parts.append(f'<line x1="{rml}" y1="{mt+ph}" x2="{rml+rpw}" y2="{mt+ph}" stroke="#475569" stroke-width="1.3"/>')
    parts.append(f'<line x1="{rml}" y1="{sy2(0.0):.1f}" x2="{rml+rpw}" y2="{sy2(0.0):.1f}" stroke="#dc2626" stroke-width="1.4" stroke-dasharray="5,3"/>')
    for f, e in zip(fitted[::stride], resids[::stride]):
        parts.append(f'<circle cx="{sx2(f):.1f}" cy="{sy2(e):.1f}" r="2.6" fill="#059669" fill-opacity="0.52"/>')
    parts.append(f'<text x="{rml+rpw/2:.1f}" y="{h-22}" text-anchor="middle" font-family="sans-serif" font-size="11" fill="#334155">Fitted values (Residuals vs Fitted)</text>')
    parts.append("</svg>")
    svg_p = stem_path.with_suffix(".svg")
    svg_p.parent.mkdir(parents=True, exist_ok=True)
    svg_p.write_text("\n".join(parts), encoding="utf-8")
    return _rel_paths({"svg": str(svg_p)}, base_dir)


# ---------------------------------------------------------------------------
# 5. 相关系数热图
# ---------------------------------------------------------------------------

def render_corr_heatmap(
    stem_path: Path,
    base_dir: Path,
    corr_mat: Dict[str, Any],
    title: str = "Pearson Correlation Heatmap",
) -> Dict[str, str]:
    labels = corr_mat.get("labels") or []
    mat = corr_mat.get("pearson_r") or []
    k = len(labels)
    if k < 2:
        return {}
    clean_mat = [[0.0 if (mat[i][j] is None or not math.isfinite(mat[i][j])) else float(mat[i][j]) for j in range(k)] for i in range(k)]

    if _HAS_MPL and _PLT is not None:
        sz = max(5.2, 0.72 * k + 2.2)
        fig, ax = _PLT.subplots(figsize=(sz, sz * 0.88))
        im = ax.imshow(clean_mat, vmin=-1.0, vmax=1.0, cmap="RdBu_r")
        short = [str(lb)[:14] for lb in labels]
        ax.set_xticks(range(k))
        ax.set_yticks(range(k))
        ax.set_xticklabels(short, rotation=40, ha="right", fontsize=8)
        ax.set_yticklabels(short, fontsize=8)
        for i in range(k):
            for j in range(k):
                rv = clean_mat[i][j]
                ax.text(j, i, f"{rv:.2f}", ha="center", va="center", fontsize=max(6, min(9, int(68 / k))), color="#ffffff" if abs(rv) > 0.6 else "#0f172a")
        fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04, label="Pearson r")
        ax.set_title(title, fontsize=11, fontweight="bold")
        return _rel_paths(_save_mpl_figure(fig, stem_path), base_dir)

    cell = max(44, min(72, int(420 / k)))
    ml, mt, mr, mb = 128, 56, 40, 118
    w = ml + k * cell + mr
    h = mt + k * cell + mb
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        f'<text x="{w/2:.1f}" y="28" text-anchor="middle" font-family="sans-serif" font-size="14" font-weight="bold" fill="#1e293b">{html.escape(title)}</text>',
    ]
    for i in range(k):
        parts.append(f'<text x="{ml-8}" y="{mt+i*cell+cell/2+4:.1f}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#1e293b">{html.escape(str(labels[i])[:16])}</text>')
        cx_lbl = ml + i * cell + cell / 2
        cy_lbl = mt + k * cell + 14
        parts.append(f'<text x="{cx_lbl:.1f}" y="{cy_lbl:.1f}" transform="rotate(35 {cx_lbl:.1f} {cy_lbl:.1f})" text-anchor="start" font-family="sans-serif" font-size="10" fill="#1e293b">{html.escape(str(labels[i])[:16])}</text>')
        for j in range(k):
            rv = clean_mat[i][j]
            col = _heat_color(rv)
            txt_c = "#ffffff" if abs(rv) > 0.6 else "#0f172a"
            x0, y0 = ml + j * cell, mt + i * cell
            parts.append(f'<rect x="{x0}" y="{y0}" width="{cell}" height="{cell}" fill="{col}" stroke="#e2e8f0" stroke-width="1"/>')
            parts.append(f'<text x="{x0+cell/2:.1f}" y="{y0+cell/2+4:.1f}" text-anchor="middle" font-family="sans-serif" font-size="10" fill="{txt_c}">{rv:.2f}</text>')
    parts.append("</svg>")
    svg_p = stem_path.with_suffix(".svg")
    svg_p.parent.mkdir(parents=True, exist_ok=True)
    svg_p.write_text("\n".join(parts), encoding="utf-8")
    return _rel_paths({"svg": str(svg_p)}, base_dir)
