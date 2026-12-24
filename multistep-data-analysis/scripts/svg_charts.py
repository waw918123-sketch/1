"""双/多后端科研图表渲染器（SVG + 300dpi PNG + 矢量 PDF）。

后端优先级（全自动探测，零强制第三方依赖）：
1. matplotlib (Agg 无头模式)  -> 原生出版级 300dpi PNG + PDF + SVG（含中文字体回退）
2. cairosvg / rsvg-convert    -> 纯标准库 SVG 转 PNG + PDF
3. Pillow (PIL)               -> 纯 Pillow 原生渲染高清 PNG + PDF + 并行输出矢量 SVG
4. svg_only                   -> 纯标准库矢量 SVG，并诚实记录 png_pdf_renderer_unavailable
"""
from __future__ import annotations

import html
import importlib.util
import math
import shutil
import subprocess
from pathlib import Path
from typing import Any, Sequence

import stat_math

PALETTE = ("#2563eb", "#dc2626", "#059669", "#d97706", "#7c3aed", "#0891b2", "#be123c", "#4d7c0f")
CJK_FONT_CANDIDATES = (
    "Noto Sans CJK SC", "Noto Sans CJK JP", "WenQuanYi Zen Hei",
    "Microsoft YaHei", "SimHei", "PingFang SC", "Hiragino Sans GB", "DejaVu Sans",
)


def detect_chart_backend() -> dict[str, Any]:
    has_mpl = importlib.util.find_spec("matplotlib") is not None
    has_cairosvg = importlib.util.find_spec("cairosvg") is not None
    has_pil = importlib.util.find_spec("PIL") is not None
    has_rsvg = shutil.which("rsvg-convert") is not None
    if has_mpl:
        backend = "matplotlib"
    elif has_cairosvg:
        backend = "cairosvg"
    elif has_rsvg:
        backend = "rsvg-convert"
    elif has_pil:
        backend = "pillow"
    else:
        backend = "svg_only"
    return {
        "selected": backend,
        "available": {
            "matplotlib": has_mpl,
            "cairosvg": has_cairosvg,
            "rsvg_convert": has_rsvg,
            "pillow": has_pil,
            "pure_svg": True,
        },
        "exports_png_pdf": backend != "svg_only",
    }


def _configure_matplotlib():
    import matplotlib
    matplotlib.use("Agg", force=True)
    import matplotlib.pyplot as plt
    from matplotlib import font_manager

    installed = {f.name for f in font_manager.fontManager.ttflist}
    chosen = [f for f in CJK_FONT_CANDIDATES if f in installed]
    if not chosen:
        chosen = ["DejaVu Sans"]
    plt.rcParams["font.sans-serif"] = chosen + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return plt


def _load_pil_font(size: int):
    from PIL import ImageFont

    candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    ]
    for fp in candidates:
        if Path(fp).exists():
            try:
                return ImageFont.truetype(fp, size)
            except Exception:
                continue
    return ImageFont.load_default()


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


def _corr_rgb(r: float | None) -> tuple[int, int, int]:
    if r is None or not math.isfinite(r):
        return (243, 244, 246)
    r = max(-1.0, min(1.0, r))
    if r >= 0.0:
        t = r
        return (int(round(255 - t * 218)), int(round(255 - t * 156)), int(round(255 - t * 20)))
    t = -r
    return (int(round(255 - t * 35)), int(round(255 - t * 217)), int(round(255 - t * 217)))


def _svg_header(width: int, height: int, title: str, subtitle: str) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="DejaVu Sans, Arial, sans-serif">',
        f'<rect width="{width}" height="{height}" fill="#ffffff"/>',
        f'<text x="{width / 2:.1f}" y="28" text-anchor="middle" font-size="16" font-weight="bold" fill="#111827">{_esc(title)}</text>',
        f'<text x="{width / 2:.1f}" y="47" text-anchor="middle" font-size="11" fill="#4b5563">{_esc(subtitle)}</text>',
    ]


def _convert_svg_external(svg_path: Path, backend: str) -> dict[str, str]:
    files: dict[str, str] = {"svg": str(svg_path)}
    png_path = svg_path.with_suffix(".png")
    pdf_path = svg_path.with_suffix(".pdf")
    if backend == "cairosvg":
        import cairosvg
        cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), scale=2.5)
        cairosvg.svg2pdf(url=str(svg_path), write_to=str(pdf_path))
        files["png"] = str(png_path)
        files["pdf"] = str(pdf_path)
    elif backend == "rsvg-convert":
        subprocess.run(["rsvg-convert", "-z", "2.5", "-o", str(png_path), str(svg_path)], check=True)
        subprocess.run(["rsvg-convert", "-f", "pdf", "-o", str(pdf_path), str(svg_path)], check=True)
        files["png"] = str(png_path)
        files["pdf"] = str(pdf_path)
    return files


def _save_pil_png_pdf(img, svg_path: Path) -> dict[str, str]:
    png_path = svg_path.with_suffix(".png")
    pdf_path = svg_path.with_suffix(".pdf")
    img.save(str(png_path), format="PNG")
    img.convert("RGB").save(str(pdf_path), format="PDF", resolution=150.0)
    return {"png": str(png_path), "pdf": str(pdf_path)}


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def _resolve_backend(backend: str) -> str:
    if backend != "auto":
        return backend
    return detect_chart_backend()["selected"]


def render_histogram(
    values: Sequence[float],
    col_name: str,
    out_path: Path,
    bins: int | None = None,
    backend: str = "auto",
) -> dict[str, Any]:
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
            idx = min(bins - 1, int((v - lo) / bw))
            counts[idx] += 1

    desc = stat_math.describe(clean)
    title = f"Distribution: {col_name}"
    subtitle = f"n={n} | mean={_fmt_tick(desc['mean'])} | median={_fmt_tick(desc['median'])} | SD={_fmt_tick(desc['sd'] or 0.0)}"
    chosen = _resolve_backend(backend)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}

    if chosen == "matplotlib":
        plt = _configure_matplotlib()
        fig, ax = plt.subplots(figsize=(7.2, 4.4), dpi=150)
        centers = [(edges[i] + edges[i + 1]) / 2.0 for i in range(len(counts))]
        widths = [(edges[i + 1] - edges[i]) * 0.92 for i in range(len(counts))]
        ax.bar(centers, counts, width=widths, color=PALETTE[0], alpha=0.82, edgecolor="#1e40af", linewidth=0.6)
        ax.set_title(f"{title}\n{subtitle}", fontsize=11, pad=10)
        ax.set_xlabel(col_name)
        ax.set_ylabel("Count")
        ax.grid(axis="y", color="#e5e7eb", linewidth=0.8)
        ax.set_axisbelow(True)
        fig.tight_layout()
        for ext, dpi in (("svg", None), ("png", 300), ("pdf", None)):
            fp = out_path.with_suffix(f".{ext}")
            fig.savefig(str(fp), dpi=dpi) if dpi else fig.savefig(str(fp))
            files[ext] = str(fp)
        plt.close(fig)
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "matplotlib", "chart_type": "histogram", "n": n, "bins": len(counts)}

    # 生成纯标准库矢量 SVG（所有非 matplotlib 后端均保证含 SVG）
    w, h = 720, 440
    pl, pr, pt, pb = 68, 28, 68, 66
    pw, ph = w - pl - pr, h - pt - pb
    max_c = max(counts) if counts else 1
    lines = _svg_header(w, h, title, subtitle)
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
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    files["svg"] = str(out_path)

    if chosen in ("cairosvg", "rsvg-convert"):
        try:
            files.update(_convert_svg_external(out_path, chosen))
            return {"skipped": False, "path": str(out_path), "files": files, "backend": chosen, "chart_type": "histogram", "n": n, "bins": len(counts)}
        except Exception:
            chosen = "pillow" if detect_chart_backend()["available"]["pillow"] else "svg_only"

    if chosen == "pillow":
        from PIL import Image, ImageDraw
        s = 2
        img = Image.new("RGB", (w * s, h * s), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        ft, fs, fl = _load_pil_font(16 * s), _load_pil_font(11 * s), _load_pil_font(10 * s)
        draw.text((w * s // 2, 24 * s), title, fill=(17, 24, 39), font=ft, anchor="mm")
        draw.text((w * s // 2, 46 * s), subtitle, fill=(75, 85, 99), font=fs, anchor="mm")
        for tv in _nice_ticks(0.0, float(max_c), 5):
            y = int((pt + ph - (tv / max_c) * ph) * s)
            draw.line([(pl * s, y), ((pl + pw) * s, y)], fill=(229, 231, 235), width=s)
            draw.text(((pl - 8) * s, y), _fmt_tick(tv), fill=(55, 65, 81), font=fl, anchor="rm")
        for i, c in enumerate(counts):
            bh = (c / max_c) * ph
            x0, x1 = (pl + i * bar_w + 1) * s, (pl + (i + 1) * bar_w - 1) * s
            y0, y1 = (pt + ph - bh) * s, (pt + ph) * s
            draw.rectangle([x0, y0, max(x0 + 1, x1), y1], fill=(59, 130, 246), outline=(30, 64, 175), width=1)
        draw.line([(pl * s, (pt + ph) * s), ((pl + pw) * s, (pt + ph) * s)], fill=(55, 65, 81), width=2)
        draw.line([(pl * s, pt * s), (pl * s, (pt + ph) * s)], fill=(55, 65, 81), width=2)
        for tv in _nice_ticks(edges[0], edges[-1], 6):
            x = int((pl + ((tv - edges[0]) / (edges[-1] - edges[0])) * pw) * s)
            draw.text((x, (pt + ph + 16) * s), _fmt_tick(tv), fill=(55, 65, 81), font=fl, anchor="mm")
        draw.text(((pl + pw // 2) * s, (h - 20) * s), col_name, fill=(17, 24, 39), font=fs, anchor="mm")
        files.update(_save_pil_png_pdf(img, out_path))
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "pillow", "chart_type": "histogram", "n": n, "bins": len(counts)}

    return {"skipped": False, "path": str(out_path), "files": files, "backend": "svg_only", "chart_type": "histogram", "n": n, "bins": len(counts)}


def render_grouped_boxplot(
    groups: list[tuple[str, Sequence[float]]],
    value_col: str,
    group_col: str,
    out_path: Path,
    backend: str = "auto",
) -> dict[str, Any]:
    clean_groups = [(name, sorted(float(v) for v in vals if stat_math.is_finite_number(v))) for name, vals in groups]
    clean_groups = [(name, vals) for name, vals in clean_groups if vals]
    if not clean_groups:
        return {"skipped": True, "reason": "no_nonempty_groups"}
    all_v = [v for _, vals in clean_groups for v in vals]
    lo, hi = min(all_v), max(all_v)
    pad = (hi - lo) * 0.08 if hi > lo else 1.0
    ylo, yhi = lo - pad, hi + pad
    total_n = len(all_v)
    title = f"{value_col} by {group_col}"
    subtitle = f"n_total={total_n} | groups={len(clean_groups)} | Box=IQR (Q1-Q3), Line=Median, Whisker=1.5*IQR, Dots=Outliers"
    chosen = _resolve_backend(backend)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}

    if chosen == "matplotlib":
        plt = _configure_matplotlib()
        fig, ax = plt.subplots(figsize=(7.6, 4.6), dpi=150)
        labels = [f"{gn[:16]}\n(n={len(vals)})" for gn, vals in clean_groups]
        bp = ax.boxplot([vals for _, vals in clean_groups], tick_labels=labels, patch_artist=True, whis=1.5)
        for i, patch in enumerate(bp["boxes"]):
            patch.set_facecolor(PALETTE[i % len(PALETTE)])
            patch.set_alpha(0.38)
            patch.set_edgecolor(PALETTE[i % len(PALETTE)])
            patch.set_linewidth(1.5)
        for med in bp["medians"]:
            med.set_color("#111827")
            med.set_linewidth(1.8)
        ax.set_title(f"{title}\n{subtitle}", fontsize=10.5, pad=10)
        ax.set_xlabel(group_col)
        ax.set_ylabel(value_col)
        ax.grid(axis="y", color="#e5e7eb", linewidth=0.8)
        ax.set_axisbelow(True)
        fig.tight_layout()
        for ext, dpi in (("svg", None), ("png", 300), ("pdf", None)):
            fp = out_path.with_suffix(f".{ext}")
            fig.savefig(str(fp), dpi=dpi) if dpi else fig.savefig(str(fp))
            files[ext] = str(fp)
        plt.close(fig)
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "matplotlib", "chart_type": "grouped_boxplot", "n": total_n, "groups": len(clean_groups)}

    w, h = 760, 460
    pl, pr, pt, pb = 72, 28, 68, 78
    pw, ph = w - pl - pr, h - pt - pb

    def ymap(v: float) -> float:
        return pt + ph - ((v - ylo) / (yhi - ylo)) * ph

    lines = _svg_header(w, h, title, subtitle)
    lines.append(f'<line x1="{pl}" y1="{pt + ph}" x2="{pl + pw}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')
    lines.append(f'<line x1="{pl}" y1="{pt}" x2="{pl}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')
    for tv in _nice_ticks(ylo, yhi, 5):
        y = ymap(tv)
        lines.append(f'<line x1="{pl}" y1="{y:.1f}" x2="{pl + pw}" y2="{y:.1f}" stroke="#e5e7eb" stroke-width="0.8"/>')
        lines.append(f'<text x="{pl - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="10" fill="#374151">{_fmt_tick(tv)}</text>')

    slot_w = pw / len(clean_groups)
    box_w = min(56.0, slot_w * 0.52)
    box_stats: list[tuple[str, int, float, float, float, float, float, list[float], str]] = []
    for i, (gname, vals) in enumerate(clean_groups):
        cx = pl + (i + 0.5) * slot_w
        color = PALETTE[i % len(PALETTE)]
        q1 = stat_math.quantile_linear(vals, 0.25)
        med = stat_math.quantile_linear(vals, 0.5)
        q3 = stat_math.quantile_linear(vals, 0.75)
        assert q1 is not None and med is not None and q3 is not None
        iqr = q3 - q1
        w_lo_b, w_hi_b = q1 - 1.5 * iqr, q3 + 1.5 * iqr
        inliers = [v for v in vals if w_lo_b <= v <= w_hi_b]
        whisk_lo = min(inliers) if inliers else vals[0]
        whisk_hi = max(inliers) if inliers else vals[-1]
        outliers = [v for v in vals if v < w_lo_b or v > w_hi_b]
        box_stats.append((gname, len(vals), q1, med, q3, whisk_lo, whisk_hi, outliers, color))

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
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    files["svg"] = str(out_path)

    if chosen in ("cairosvg", "rsvg-convert"):
        try:
            files.update(_convert_svg_external(out_path, chosen))
            return {"skipped": False, "path": str(out_path), "files": files, "backend": chosen, "chart_type": "grouped_boxplot", "n": total_n, "groups": len(clean_groups)}
        except Exception:
            chosen = "pillow" if detect_chart_backend()["available"]["pillow"] else "svg_only"

    if chosen == "pillow":
        from PIL import Image, ImageDraw
        s = 2
        img = Image.new("RGB", (w * s, h * s), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        ft, fs, fl = _load_pil_font(16 * s), _load_pil_font(10 * s), _load_pil_font(10 * s)
        draw.text((w * s // 2, 24 * s), title, fill=(17, 24, 39), font=ft, anchor="mm")
        draw.text((w * s // 2, 46 * s), subtitle, fill=(75, 85, 99), font=fs, anchor="mm")
        for tv in _nice_ticks(ylo, yhi, 5):
            y = int(ymap(tv) * s)
            draw.line([(pl * s, y), ((pl + pw) * s, y)], fill=(229, 231, 235), width=s)
            draw.text(((pl - 8) * s, y), _fmt_tick(tv), fill=(55, 65, 81), font=fl, anchor="rm")
        draw.line([(pl * s, (pt + ph) * s), ((pl + pw) * s, (pt + ph) * s)], fill=(55, 65, 81), width=2)
        draw.line([(pl * s, pt * s), (pl * s, (pt + ph) * s)], fill=(55, 65, 81), width=2)
        for i, (gname, gn_cnt, q1, med, q3, wlo, whi, outs, color) in enumerate(box_stats):
            cx = (pl + (i + 0.5) * slot_w) * s
            bw_s = box_w * s
            rgb = _hex_to_rgb(color)
            tint = tuple(int(c * 0.35 + 255 * 0.65) for c in rgb)
            draw.line([(cx, ymap(wlo) * s), (cx, ymap(whi) * s)], fill=(55, 65, 81), width=2)
            draw.line([(cx - bw_s * 0.28, ymap(wlo) * s), (cx + bw_s * 0.28, ymap(wlo) * s)], fill=(55, 65, 81), width=2)
            draw.line([(cx - bw_s * 0.28, ymap(whi) * s), (cx + bw_s * 0.28, ymap(whi) * s)], fill=(55, 65, 81), width=2)
            y_top, y_bot = ymap(q3) * s, max(ymap(q3) * s + 2, ymap(q1) * s)
            draw.rectangle([cx - bw_s / 2, y_top, cx + bw_s / 2, y_bot], fill=tint, outline=rgb, width=3)
            draw.line([(cx - bw_s / 2, ymap(med) * s), (cx + bw_s / 2, ymap(med) * s)], fill=(17, 24, 39), width=4)
            for ov in outs[:60]:
                oy = ymap(ov) * s
                draw.ellipse([cx - 5, oy - 5, cx + 5, oy + 5], outline=rgb, width=2)
            draw.text((cx, (pt + ph + 16) * s), gname[:16], fill=(17, 24, 39), font=fl, anchor="mm")
            draw.text((cx, (pt + ph + 32) * s), f"n={gn_cnt}", fill=(107, 114, 128), font=fl, anchor="mm")
        draw.text(((pl + pw // 2) * s, (h - 18) * s), group_col, fill=(17, 24, 39), font=fs, anchor="mm")
        files.update(_save_pil_png_pdf(img, out_path))
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "pillow", "chart_type": "grouped_boxplot", "n": total_n, "groups": len(clean_groups)}

    return {"skipped": False, "path": str(out_path), "files": files, "backend": "svg_only", "chart_type": "grouped_boxplot", "n": total_n, "groups": len(clean_groups)}


def render_scatter_regression(
    xs: Sequence[float],
    ys: Sequence[float],
    x_name: str,
    y_name: str,
    out_path: Path,
    backend: str = "auto",
) -> dict[str, Any]:
    pairs = [(float(x), float(y)) for x, y in zip(xs, ys) if stat_math.is_finite_number(x) and stat_math.is_finite_number(y)]
    if len(pairs) < 3:
        return {"skipped": True, "reason": "fewer_than_3_valid_pairs"}
    xvals = [p[0] for p in pairs]
    yvals = [p[1] for p in pairs]
    corr = stat_math.correlation_pair(xvals, yvals)
    ols = stat_math.ols_regression(yvals, [(x_name, xvals)])
    r_str = _fmt_tick(corr["pearson_r"]) if corr["pearson_r"] is not None else "NA"
    rho_str = _fmt_tick(corr["spearman_rho"]) if corr["spearman_rho"] is not None else "NA"
    r2_str = _fmt_tick(ols["r_squared"]) if ols.get("r_squared") is not None else "NA"
    title = f"{y_name} vs {x_name}"
    subtitle = f"n={len(pairs)} | Pearson r={r_str} | Spearman rho={rho_str} | OLS R2={r2_str}"
    chosen = _resolve_backend(backend)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}
    b0 = ols["coefficients"][0]["coef"] if ("coefficients" in ols and len(ols["coefficients"]) == 2) else None
    b1 = ols["coefficients"][1]["coef"] if ("coefficients" in ols and len(ols["coefficients"]) == 2) else None

    if chosen == "matplotlib":
        plt = _configure_matplotlib()
        fig, ax = plt.subplots(figsize=(7.2, 4.6), dpi=150)
        ax.scatter(xvals, yvals, s=16, color=PALETTE[0], alpha=0.58, edgecolors="none")
        if b0 is not None and b1 is not None:
            lx = [min(xvals), max(xvals)]
            ax.plot(lx, [b0 + b1 * v for v in lx], color=PALETTE[1], linestyle="--", linewidth=1.8, label="OLS fit")
            ax.legend(frameon=False, fontsize=9)
        ax.set_title(f"{title}\n{subtitle}", fontsize=10.5, pad=10)
        ax.set_xlabel(x_name)
        ax.set_ylabel(y_name)
        ax.grid(color="#e5e7eb", linewidth=0.8)
        ax.set_axisbelow(True)
        fig.tight_layout()
        for ext, dpi in (("svg", None), ("png", 300), ("pdf", None)):
            fp = out_path.with_suffix(f".{ext}")
            fig.savefig(str(fp), dpi=dpi) if dpi else fig.savefig(str(fp))
            files[ext] = str(fp)
        plt.close(fig)
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "matplotlib", "chart_type": "scatter_ols", "n": len(pairs), "plotted_points": len(pairs)}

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

    step = max(1, len(pairs) // 1500)
    plotted = pairs[::step]
    lines = _svg_header(w, h, title, subtitle)
    lines.append(f'<line x1="{pl}" y1="{pt + ph}" x2="{pl + pw}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')
    lines.append(f'<line x1="{pl}" y1="{pt}" x2="{pl}" y2="{pt + ph}" stroke="#374151" stroke-width="1.2"/>')
    for tv in _nice_ticks(ylo, yhi, 5):
        y = ymap(tv)
        lines.append(f'<line x1="{pl}" y1="{y:.1f}" x2="{pl + pw}" y2="{y:.1f}" stroke="#e5e7eb" stroke-width="0.8"/>')
        lines.append(f'<text x="{pl - 8}" y="{y + 4:.1f}" text-anchor="end" font-size="10" fill="#374151">{_fmt_tick(tv)}</text>')
    for tv in _nice_ticks(xlo, xhi, 5):
        lines.append(f'<text x="{xmap(tv):.1f}" y="{pt + ph + 18}" text-anchor="middle" font-size="10" fill="#374151">{_fmt_tick(tv)}</text>')
    for x, y in plotted:
        lines.append(f'<circle cx="{xmap(x):.1f}" cy="{ymap(y):.1f}" r="2.6" fill="{PALETTE[0]}" fill-opacity="0.58"/>')
    if b0 is not None and b1 is not None:
        lx1, lx2 = min(xvals), max(xvals)
        lines.append(f'<line x1="{xmap(lx1):.1f}" y1="{ymap(b0 + b1 * lx1):.1f}" x2="{xmap(lx2):.1f}" y2="{ymap(b0 + b1 * lx2):.1f}" stroke="{PALETTE[1]}" stroke-width="2.0" stroke-dasharray="6,3"/>')
    lines.append(f'<text x="{pl + pw / 2:.1f}" y="{h - 16}" text-anchor="middle" font-size="12" fill="#111827">{_esc(x_name)}</text>')
    lines.append(f'<text x="18" y="{pt + ph / 2:.1f}" text-anchor="middle" font-size="12" fill="#111827" transform="rotate(-90 18 {pt + ph / 2:.1f})">{_esc(y_name)}</text>')
    lines.append("</svg>")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    files["svg"] = str(out_path)

    if chosen in ("cairosvg", "rsvg-convert"):
        try:
            files.update(_convert_svg_external(out_path, chosen))
            return {"skipped": False, "path": str(out_path), "files": files, "backend": chosen, "chart_type": "scatter_ols", "n": len(pairs), "plotted_points": len(plotted)}
        except Exception:
            chosen = "pillow" if detect_chart_backend()["available"]["pillow"] else "svg_only"

    if chosen == "pillow":
        from PIL import Image, ImageDraw
        s = 2
        img = Image.new("RGB", (w * s, h * s), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        ft, fs, fl = _load_pil_font(16 * s), _load_pil_font(11 * s), _load_pil_font(10 * s)
        draw.text((w * s // 2, 24 * s), title, fill=(17, 24, 39), font=ft, anchor="mm")
        draw.text((w * s // 2, 46 * s), subtitle, fill=(75, 85, 99), font=fs, anchor="mm")
        for tv in _nice_ticks(ylo, yhi, 5):
            y = int(ymap(tv) * s)
            draw.line([(pl * s, y), ((pl + pw) * s, y)], fill=(229, 231, 235), width=s)
            draw.text(((pl - 8) * s, y), _fmt_tick(tv), fill=(55, 65, 81), font=fl, anchor="rm")
        draw.line([(pl * s, (pt + ph) * s), ((pl + pw) * s, (pt + ph) * s)], fill=(55, 65, 81), width=2)
        draw.line([(pl * s, pt * s), (pl * s, (pt + ph) * s)], fill=(55, 65, 81), width=2)
        for tv in _nice_ticks(xlo, xhi, 5):
            draw.text((int(xmap(tv) * s), (pt + ph + 16) * s), _fmt_tick(tv), fill=(55, 65, 81), font=fl, anchor="mm")
        for x, y in plotted:
            px, py = xmap(x) * s, ymap(y) * s
            draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=(37, 99, 235))
        if b0 is not None and b1 is not None:
            lx1, lx2 = min(xvals), max(xvals)
            draw.line([(xmap(lx1) * s, ymap(b0 + b1 * lx1) * s), (xmap(lx2) * s, ymap(b0 + b1 * lx2) * s)], fill=(220, 38, 38), width=4)
        draw.text(((pl + pw // 2) * s, (h - 18) * s), x_name, fill=(17, 24, 39), font=fs, anchor="mm")
        files.update(_save_pil_png_pdf(img, out_path))
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "pillow", "chart_type": "scatter_ols", "n": len(pairs), "plotted_points": len(plotted)}

    return {"skipped": False, "path": str(out_path), "files": files, "backend": "svg_only", "chart_type": "scatter_ols", "n": len(pairs), "plotted_points": len(plotted)}


def render_corr_heatmap(
    cols: list[str],
    matrix: list[list[float | None]],
    out_path: Path,
    method_label: str = "Pearson r",
    backend: str = "auto",
) -> dict[str, Any]:
    k = len(cols)
    if k < 2:
        return {"skipped": True, "reason": "fewer_than_2_columns"}
    title = f"Correlation Heatmap ({method_label})"
    subtitle = f"k={k} numeric variables | Blue=+1, White=0, Red=-1"
    chosen = _resolve_backend(backend)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}

    if chosen == "matplotlib":
        plt = _configure_matplotlib()
        fig_sz = max(5.4, min(11.0, k * 0.72 + 2.2))
        fig, ax = plt.subplots(figsize=(fig_sz, fig_sz * 0.92), dpi=150)
        data = [[(v if (v is not None and math.isfinite(v)) else float("nan")) for v in row] for row in matrix]
        im = ax.imshow(data, cmap="coolwarm_r", vmin=-1.0, vmax=1.0, aspect="auto")
        short_labels = [c[:16] + ("..." if len(c) > 16 else "") for c in cols]
        ax.set_xticks(range(k))
        ax.set_yticks(range(k))
        ax.set_xticklabels(short_labels, rotation=40, ha="right", fontsize=8.5)
        ax.set_yticklabels(short_labels, fontsize=8.5)
        for i in range(k):
            for j in range(k):
                v = matrix[i][j]
                txt = f"{v:.2f}" if (v is not None and math.isfinite(v)) else "NA"
                tc = "#ffffff" if (v is not None and abs(v) > 0.62) else "#111827"
                ax.text(j, i, txt, ha="center", va="center", color=tc, fontsize=7.5 if k > 10 else 8.5)
        fig.colorbar(im, ax=ax, fraction=0.046, pad=0.04)
        ax.set_title(f"{title}\n{subtitle}", fontsize=10.5, pad=10)
        fig.tight_layout()
        for ext, dpi in (("svg", None), ("png", 300), ("pdf", None)):
            fp = out_path.with_suffix(f".{ext}")
            fig.savefig(str(fp), dpi=dpi) if dpi else fig.savefig(str(fp))
            files[ext] = str(fp)
        plt.close(fig)
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "matplotlib", "chart_type": "correlation_heatmap", "k": k}

    cell = max(38, min(68, int(520 / k)))
    pl, pt, pr, pb = 138, 76, 36, 126
    w = pl + k * cell + pr
    h = pt + k * cell + pb
    lines = _svg_header(w, h, title, subtitle)
    for i in range(k):
        for j in range(k):
            val = matrix[i][j]
            rgb = _corr_rgb(val)
            fill = f"rgb({rgb[0]},{rgb[1]},{rgb[2]})"
            txt_color = "#ffffff" if (val is not None and abs(val) > 0.62) else "#111827"
            x, y = pl + j * cell, pt + i * cell
            lines.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" fill="{fill}" stroke="#ffffff" stroke-width="1"/>')
            txt = f"{val:.2f}" if (val is not None and math.isfinite(val)) else "NA"
            lines.append(f'<text x="{x + cell / 2:.1f}" y="{y + cell / 2 + 4:.1f}" text-anchor="middle" font-size="{9 if k > 10 else 10}" fill="{txt_color}">{txt}</text>')
    for i, name in enumerate(cols):
        short = name[:18] + ("..." if len(name) > 18 else "")
        lines.append(f'<text x="{pl - 8}" y="{pt + (i + 0.5) * cell + 4:.1f}" text-anchor="end" font-size="10" fill="#111827">{_esc(short)}</text>')
        x, yb = pl + (i + 0.5) * cell, pt + k * cell + 12
        lines.append(f'<text x="{x:.1f}" y="{yb}" text-anchor="end" font-size="10" fill="#111827" transform="rotate(-40 {x:.1f} {yb})">{_esc(short)}</text>')
    lines.append("</svg>")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    files["svg"] = str(out_path)

    if chosen in ("cairosvg", "rsvg-convert"):
        try:
            files.update(_convert_svg_external(out_path, chosen))
            return {"skipped": False, "path": str(out_path), "files": files, "backend": chosen, "chart_type": "correlation_heatmap", "k": k}
        except Exception:
            chosen = "pillow" if detect_chart_backend()["available"]["pillow"] else "svg_only"

    if chosen == "pillow":
        from PIL import Image, ImageDraw
        s = 2
        img = Image.new("RGB", (w * s, h * s), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        ft, fs, fl = _load_pil_font(16 * s), _load_pil_font(11 * s), _load_pil_font(9 * s)
        draw.text((w * s // 2, 26 * s), title, fill=(17, 24, 39), font=ft, anchor="mm")
        draw.text((w * s // 2, 48 * s), subtitle, fill=(75, 85, 99), font=fs, anchor="mm")
        for i in range(k):
            for j in range(k):
                val = matrix[i][j]
                rgb = _corr_rgb(val)
                x0, y0 = (pl + j * cell) * s, (pt + i * cell) * s
                draw.rectangle([x0, y0, x0 + cell * s, y0 + cell * s], fill=rgb, outline=(255, 255, 255), width=2)
                txt = f"{val:.2f}" if (val is not None and math.isfinite(val)) else "NA"
                tc = (255, 255, 255) if (val is not None and abs(val) > 0.62) else (17, 24, 39)
                draw.text((x0 + cell * s // 2, y0 + cell * s // 2), txt, fill=tc, font=fl, anchor="mm")
        for i, name in enumerate(cols):
            short = name[:14]
            draw.text(((pl - 8) * s, int((pt + (i + 0.5) * cell) * s)), short, fill=(17, 24, 39), font=fl, anchor="rm")
            draw.text((int((pl + (i + 0.5) * cell) * s), (pt + k * cell + 16 + (i % 2) * 14) * s), short[:10], fill=(17, 24, 39), font=fl, anchor="mm")
        files.update(_save_pil_png_pdf(img, out_path))
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "pillow", "chart_type": "correlation_heatmap", "k": k}

    return {"skipped": False, "path": str(out_path), "files": files, "backend": "svg_only", "chart_type": "correlation_heatmap", "k": k}


def render_ols_diagnostics(
    fitted: Sequence[float],
    residuals: Sequence[float],
    target_name: str,
    out_path: Path,
    backend: str = "auto",
) -> dict[str, Any]:
    """OLS 残差诊断双子图：左 Residuals vs Fitted，右 Normal Q-Q（标准化残差）。"""
    pairs = [(float(f), float(r)) for f, r in zip(fitted, residuals) if stat_math.is_finite_number(f) and stat_math.is_finite_number(r)]
    if len(pairs) < 5:
        return {"skipped": True, "reason": "fewer_than_5_residuals"}
    n = len(pairs)
    fvals = [p[0] for p in pairs]
    rvals = [p[1] for p in pairs]
    mean_r = sum(rvals) / n
    sd_r = math.sqrt(max(1e-18, sum((x - mean_r) ** 2 for x in rvals) / max(1, n - 1)))
    std_r_sorted = sorted((x - mean_r) / sd_r for x in rvals)
    theo_q = [stat_math.norm_ppf((i + 0.5) / n) for i in range(n)]
    title = f"OLS Diagnostics: {target_name}"
    subtitle = f"n={n} | Left: Residuals vs Fitted (homoscedasticity check) | Right: Normal Q-Q"
    chosen = _resolve_backend(backend)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}

    if chosen == "matplotlib":
        plt = _configure_matplotlib()
        fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(9.6, 4.4), dpi=150)
        ax1.scatter(fvals, rvals, s=14, color=PALETTE[0], alpha=0.58, edgecolors="none")
        ax1.axhline(0.0, color=PALETTE[1], linestyle="--", linewidth=1.4)
        ax1.set_title("Residuals vs Fitted", fontsize=10.5)
        ax1.set_xlabel("Fitted value")
        ax1.set_ylabel("Residual")
        ax1.grid(color="#e5e7eb", linewidth=0.8)
        ax2.scatter(theo_q, std_r_sorted, s=14, color=PALETTE[2], alpha=0.65, edgecolors="none")
        qlo, qhi = min(theo_q[0], std_r_sorted[0]), max(theo_q[-1], std_r_sorted[-1])
        ax2.plot([qlo, qhi], [qlo, qhi], color=PALETTE[1], linestyle="--", linewidth=1.4)
        ax2.set_title("Normal Q-Q (std residuals)", fontsize=10.5)
        ax2.set_xlabel("Theoretical quantile")
        ax2.set_ylabel("Sample quantile")
        ax2.grid(color="#e5e7eb", linewidth=0.8)
        fig.suptitle(f"{title}\n{subtitle}", fontsize=10.5)
        fig.tight_layout()
        for ext, dpi in (("svg", None), ("png", 300), ("pdf", None)):
            fp = out_path.with_suffix(f".{ext}")
            fig.savefig(str(fp), dpi=dpi) if dpi else fig.savefig(str(fp))
            files[ext] = str(fp)
        plt.close(fig)
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "matplotlib", "chart_type": "ols_diagnostics", "n": n}

    w, h = 920, 440
    # 左面板 & 右面板几何范围
    p1l, p1t, p1w, p1h = 68, 72, 360, 296
    p2l, p2t, p2w, p2h = 516, 72, 360, 296
    flo, fhi = min(fvals), max(fvals)
    rlo, rhi = min(min(rvals), -1e-6), max(max(rvals), 1e-6)
    fpad = (fhi - flo) * 0.06 if fhi > flo else 1.0
    rpad = (rhi - rlo) * 0.08 if rhi > rlo else 1.0
    flo, fhi, rlo, rhi = flo - fpad, fhi + fpad, rlo - rpad, rhi + rpad
    qlo = min(theo_q[0], std_r_sorted[0])
    qhi = max(theo_q[-1], std_r_sorted[-1])
    qpad = (qhi - qlo) * 0.08 if qhi > qlo else 1.0
    qlo, qhi = qlo - qpad, qhi + qpad

    def x1(v: float) -> float: return p1l + ((v - flo) / (fhi - flo)) * p1w
    def y1(v: float) -> float: return p1t + p1h - ((v - rlo) / (rhi - rlo)) * p1h
    def x2(v: float) -> float: return p2l + ((v - qlo) / (qhi - qlo)) * p2w
    def y2(v: float) -> float: return p2t + p2h - ((v - qlo) / (qhi - qlo)) * p2h

    step = max(1, n // 800)
    lines = _svg_header(w, h, title, subtitle)
    for pl_, pt_, pw_, ph_, sub_t, xl, yl in (
        (p1l, p1t, p1w, p1h, "Residuals vs Fitted", "Fitted", "Residual"),
        (p2l, p2t, p2w, p2h, "Normal Q-Q", "Theoretical Q", "Std Residual Q"),
    ):
        lines.append(f'<rect x="{pl_}" y="{pt_}" width="{pw_}" height="{ph_}" fill="#fafafa" stroke="#374151" stroke-width="1"/>')
        lines.append(f'<text x="{pl_ + pw_ / 2:.1f}" y="{pt_ - 8}" text-anchor="middle" font-size="11" font-weight="bold" fill="#111827">{sub_t}</text>')
        lines.append(f'<text x="{pl_ + pw_ / 2:.1f}" y="{pt_ + ph_ + 36}" text-anchor="middle" font-size="11" fill="#111827">{xl}</text>')
        lines.append(f'<text x="{pl_ - 42}" y="{pt_ + ph_ / 2:.1f}" text-anchor="middle" font-size="11" fill="#111827" transform="rotate(-90 {pl_ - 42} {pt_ + ph_ / 2:.1f})">{yl}</text>')
    lines.append(f'<line x1="{p1l}" y1="{y1(0.0):.1f}" x2="{p1l + p1w}" y2="{y1(0.0):.1f}" stroke="{PALETTE[1]}" stroke-width="1.5" stroke-dasharray="5,3"/>')
    for f, r in pairs[::step]:
        lines.append(f'<circle cx="{x1(f):.1f}" cy="{y1(r):.1f}" r="2.2" fill="{PALETTE[0]}" fill-opacity="0.58"/>')
    lines.append(f'<line x1="{x2(qlo):.1f}" y1="{y2(qlo):.1f}" x2="{x2(qhi):.1f}" y2="{y2(qhi):.1f}" stroke="{PALETTE[1]}" stroke-width="1.5" stroke-dasharray="5,3"/>')
    for tq, sq in zip(theo_q[::step], std_r_sorted[::step]):
        lines.append(f'<circle cx="{x2(tq):.1f}" cy="{y2(sq):.1f}" r="2.2" fill="{PALETTE[2]}" fill-opacity="0.62"/>')
    lines.append("</svg>")
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    files["svg"] = str(out_path)

    if chosen in ("cairosvg", "rsvg-convert"):
        try:
            files.update(_convert_svg_external(out_path, chosen))
            return {"skipped": False, "path": str(out_path), "files": files, "backend": chosen, "chart_type": "ols_diagnostics", "n": n}
        except Exception:
            chosen = "pillow" if detect_chart_backend()["available"]["pillow"] else "svg_only"

    if chosen == "pillow":
        from PIL import Image, ImageDraw
        s = 2
        img = Image.new("RGB", (w * s, h * s), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        ft, fs, fl = _load_pil_font(16 * s), _load_pil_font(11 * s), _load_pil_font(10 * s)
        draw.text((w * s // 2, 24 * s), title, fill=(17, 24, 39), font=ft, anchor="mm")
        draw.text((w * s // 2, 46 * s), subtitle, fill=(75, 85, 99), font=fs, anchor="mm")
        draw.rectangle([p1l * s, p1t * s, (p1l + p1w) * s, (p1t + p1h) * s], fill=(250, 250, 250), outline=(55, 65, 81), width=2)
        draw.rectangle([p2l * s, p2t * s, (p2l + p2w) * s, (p2t + p2h) * s], fill=(250, 250, 250), outline=(55, 65, 81), width=2)
        draw.text(((p1l + p1w // 2) * s, (p1t - 12) * s), "Residuals vs Fitted", fill=(17, 24, 39), font=fl, anchor="mm")
        draw.text(((p2l + p2w // 2) * s, (p2t - 12) * s), "Normal Q-Q", fill=(17, 24, 39), font=fl, anchor="mm")
        draw.line([(p1l * s, y1(0.0) * s), ((p1l + p1w) * s, y1(0.0) * s)], fill=(220, 38, 38), width=3)
        for f, r in pairs[::step]:
            px, py = x1(f) * s, y1(r) * s
            draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=(37, 99, 235))
        draw.line([(x2(qlo) * s, y2(qlo) * s), (x2(qhi) * s, y2(qhi) * s)], fill=(220, 38, 38), width=3)
        for tq, sq in zip(theo_q[::step], std_r_sorted[::step]):
            px, py = x2(tq) * s, y2(sq) * s
            draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=(5, 150, 105))
        files.update(_save_pil_png_pdf(img, out_path))
        return {"skipped": False, "path": str(out_path), "files": files, "backend": "pillow", "chart_type": "ols_diagnostics", "n": n}

    return {"skipped": False, "path": str(out_path), "files": files, "backend": "svg_only", "chart_type": "ols_diagnostics", "n": n}
