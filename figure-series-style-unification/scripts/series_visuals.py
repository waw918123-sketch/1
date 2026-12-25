#!/usr/bin/env python3
"""参考图自动主色板提取、matplotlib 兜底预览、色板色卡/联系表合成与量化风格审计。"""

from __future__ import annotations

import copy
import math
from collections import Counter
from pathlib import Path
from typing import Any

from series_common import (
    DEFAULT_STYLE_CORE,
    _parse_style_attr as _svg_parse_style,
    bhattacharyya_distance,
    coeff_of_variation,
    color_distance,
    contrast_ratio,
    cvd_min_delta_e,
    detect_renderers,
    ensure_contrast_hex,
    find_cjk_font_path,
    hex_to_oklab,
    hex_to_rgb,
    normalize_color,
    oklab_delta_e,
    oklab_kmeans_pp,
    oklab_to_hex,
    optimize_palette_cvd,
    relative_luminance,
    rgb_to_hex,
    shannon_entropy,
    silhouette_score_weighted,
    sliced_wasserstein_oklab,
    srgb_to_oklab,
    utc_now_iso,
    write_json,
    write_text,
)


def _load_pil() -> tuple[Any, Any, Any] | None:
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore

        return Image, ImageDraw, ImageFont
    except Exception:  # noqa: BLE001
        return None


def _get_font(image_font_mod: Any, size: int, font_path: str | None = None) -> Any:
    if font_path:
        try:
            return image_font_mod.truetype(font_path, size=size)
        except Exception:  # noqa: BLE001
            pass
    try:
        return image_font_mod.load_default(size=size)
    except Exception:  # noqa: BLE001
        return image_font_mod.load_default()


def _assign_palette_roles(center_hexes: list[str], cluster_weights: list[float]) -> dict[str, str]:
    """按占比、色度、亮度与 CIEDE2000 分离度把聚类中心映射到语义角色。"""
    items = [
        {
            "hex": hx,
            "w": w,
            "lab": hex_to_oklab(hx),
        }
        for hx, w in zip(center_hexes, cluster_weights)
    ]
    items.sort(key=lambda d: (-d["w"], d["hex"]))
    roles: dict[str, str] = {}
    if not items:
        return roles
    used: list[dict[str, Any]] = []
    # primary: 最高加权占比主色
    roles["primary"] = items[0]["hex"]
    used.append(items[0])
    remaining = items[1:]

    # secondary: 兼顾权重与和 primary 的 CVD 色差
    if remaining:
        best = max(remaining, key=lambda d: cvd_min_delta_e(d["hex"], used[0]["hex"]) * (0.65 + 0.35 * (d["w"] / (items[0]["w"] or 1.0))))
        roles["secondary"] = best["hex"]
        used.append(best)
        remaining.remove(best)

    # accent: 较高色度且与已选角色最小 CVD 色差最大
    if remaining:
        best = max(
            remaining,
            key=lambda d: min(cvd_min_delta_e(d["hex"], u["hex"]) for u in used) + 60.0 * math.hypot(d["lab"][1], d["lab"][2]),
        )
        roles["accent"] = best["hex"]
        used.append(best)
        remaining.remove(best)

    # highlight: 剩余中亮度较高且与已有色区分明显者
    if remaining:
        best = max(
            remaining,
            key=lambda d: d["lab"][0] * 40.0 + min(cvd_min_delta_e(d["hex"], u["hex"]) for u in used),
        )
        roles["highlight"] = best["hex"]
        used.append(best)
        remaining.remove(best)

    # alert: 剩余中偏暖/高区分度者
    if remaining:
        best = max(
            remaining,
            key=lambda d: d["lab"][1] * 35.0 + min(cvd_min_delta_e(d["hex"], u["hex"]) for u in used),
        )
        roles["alert"] = best["hex"]
    return roles


def extract_palette_from_reference_images(image_paths: list[Path], base_palette: dict[str, str] | None = None) -> dict[str, Any]:
    """在 Oklab 空间执行确定性 K-means++（k=4..6 轮廓系数与惯量拐点自动选 k），保障 WCAG >= 4.5 与 CVD 分离度。"""
    fallback = copy.deepcopy(base_palette or DEFAULT_STYLE_CORE["palette"])
    valid_paths = [p for p in image_paths if p.is_file()]
    if not valid_paths:
        return {
            "palette": fallback,
            "source": "default_okabe_ito_scientific",
            "extracted": False,
            "sampled_files": [],
            "note": "未检测到参考图像，沿用默认色盲安全科研色板 Okabe-Ito。",
        }

    pil = _load_pil()
    if pil is None:
        return {
            "palette": fallback,
            "source": "default_okabe_ito_scientific",
            "extracted": False,
            "sampled_files": [p.name for p in valid_paths],
            "note": "当前环境未安装 Pillow，无法对参考图做像素量化采样，已回退默认科研色板。",
        }

    image_mod, _, _ = pil
    color_counts: Counter[tuple[int, int, int]] = Counter()
    corner_samples: list[tuple[int, int, int]] = []
    used_files: list[str] = []

    for p in valid_paths[:4]:
        try:
            with image_mod.open(p) as im:
                if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                    rgba = im.convert("RGBA")
                    bg = image_mod.new("RGBA", rgba.size, (255, 255, 255, 255))
                    rgb = image_mod.alpha_composite(bg, rgba).convert("RGB")
                else:
                    rgb = im.convert("RGB")
                thumb = rgb.copy()
                thumb.thumbnail((160, 160))
                tw, th = thumb.size
                corner_samples.extend(
                    [
                        thumb.getpixel((0, 0)),
                        thumb.getpixel((tw - 1, 0)),
                        thumb.getpixel((0, th - 1)),
                        thumb.getpixel((tw - 1, th - 1)),
                    ]
                )
                quant = thumb.quantize(colors=32)
                pal_raw = quant.getpalette() or []
                for count, idx in (quant.getcolors(maxcolors=256) or []):
                    base_i = idx * 3
                    if base_i + 2 < len(pal_raw):
                        color_counts[(pal_raw[base_i], pal_raw[base_i + 1], pal_raw[base_i + 2])] += int(count)
                used_files.append(p.name)
        except Exception:  # noqa: BLE001
            continue

    if not color_counts:
        return {
            "palette": fallback,
            "source": "default_okabe_ito_scientific",
            "extracted": False,
            "sampled_files": used_files,
            "note": "参考图读取失败，已回退默认科研色板。",
        }

    # 过滤近白、近黑与低色度中性背景噪点，得到带权 Oklab 样本集合
    samples: list[tuple[float, float, float]] = []
    weights: list[float] = []
    for (r, g, b), cnt in color_counts.most_common(64):
        L, a, b_ch = srgb_to_oklab(r, g, b)
        chroma = math.hypot(a, b_ch)
        if L > 0.96 or L < 0.10 or chroma < 0.045:
            continue
        samples.append((L, a, b_ch))
        weights.append(float(cnt))

    palette = copy.deepcopy(fallback)
    # 估算参考图背景亮度
    if corner_samples:
        avg_r = sum(c[0] for c in corner_samples) / len(corner_samples)
        avg_g = sum(c[1] for c in corner_samples) / len(corner_samples)
        avg_b = sum(c[2] for c in corner_samples) / len(corner_samples)
        bg_candidate = rgb_to_hex(int(round(avg_r)), int(round(avg_g)), int(round(avg_b)))
        palette["background"] = "#ffffff" if (relative_luminance(bg_candidate) > 0.96 or relative_luminance(bg_candidate) < 0.88) else bg_candidate

    if not samples:
        palette["text_primary"] = ensure_contrast_hex(palette["text_primary"], palette["background"], 4.5)
        palette["text_secondary"] = ensure_contrast_hex(palette["text_secondary"], palette["background"], 4.5)
        return {
            "palette": palette,
            "source": "default_okabe_ito_scientific",
            "extracted": False,
            "sampled_files": used_files,
            "note": "参考图未包含足够区分度的高色度前景像素，已保留默认色盲安全角色色。",
        }

    # 在 k=4..6 范围自动选 k（结合加权轮廓系数与惯量下降拐点；样本少时自动收敛）
    k_max = min(6, len(samples))
    k_candidates = list(range(min(4, k_max), k_max + 1))
    runs: list[dict[str, Any]] = []
    for k in k_candidates:
        centers, labels, inertia = oklab_kmeans_pp(samples, weights, k)
        sil = silhouette_score_weighted(samples, weights, labels, k)
        runs.append({"k": k, "centers": centers, "labels": labels, "inertia": inertia, "sil": sil})

    # 若存在多个 k，综合轮廓系数与归一化惯量拐点得分
    if len(runs) == 1:
        best_run = runs[0]
    else:
        max_inertia = max(r["inertia"] for r in runs) or 1.0
        for idx, r in enumerate(runs):
            elbow = 0.0
            if 0 < idx < len(runs) - 1:
                elbow = ((runs[idx - 1]["inertia"] - r["inertia"]) - (r["inertia"] - runs[idx + 1]["inertia"])) / max_inertia
            r["score"] = r["sil"] + 0.35 * max(0.0, elbow)
        best_run = max(runs, key=lambda r: (r["score"], -r["k"]))

    cluster_weights = [0.0] * len(best_run["centers"])
    for lbl, w in zip(best_run["labels"], weights):
        cluster_weights[lbl] += w
    center_hexes: list[str] = []
    kept_weights: list[float] = []
    for c_lab, cw in zip(best_run["centers"], cluster_weights):
        if cw <= 0:
            continue
        hx = oklab_to_hex(*c_lab)
        if all(color_distance(hx, ex) >= 8.0 for ex in center_hexes):
            center_hexes.append(hx)
            kept_weights.append(cw)

    assigned = _assign_palette_roles(center_hexes, kept_weights)
    # 若仅提取出少量角色色，用默认色板补齐剩余角色后再做 CVD 分离优化
    full_roles = {r: assigned.get(r, fallback[r]) for r in ("primary", "secondary", "accent", "highlight", "alert")}
    optimized = optimize_palette_cvd(full_roles, target_min_de=12.0, bg_hex=palette["background"])
    for r, hx in optimized.items():
        if r in assigned or cvd_min_delta_e(hx, full_roles[r]) > 0.5:
            palette[r] = hx
        else:
            palette[r] = fallback[r]

    # 二分亮度调整保障 WCAG AA (>= 4.5:1)
    palette["text_primary"] = ensure_contrast_hex(palette["text_primary"], palette["background"], 4.5)
    palette["text_secondary"] = ensure_contrast_hex(palette["text_secondary"], palette["background"], 4.5)

    role_order = ("primary", "secondary", "accent", "highlight", "alert")
    min_cvd = min(
        cvd_min_delta_e(palette[role_order[i]], palette[role_order[j]])
        for i in range(len(role_order))
        for j in range(i + 1, len(role_order))
    )
    diagnostics = {
        "algorithm": "oklab_kmeans_pp_cvd_opt",
        "k_selected": best_run["k"],
        "extracted_role_count": len(assigned),
        "silhouette_score": round(best_run["sil"], 4),
        "inertia": round(best_run["inertia"], 5),
        "min_cvd_delta_e": round(min_cvd, 2),
        "text_bg_contrast": contrast_ratio(palette["text_primary"], palette["background"]),
        "text_secondary_bg_contrast": contrast_ratio(palette["text_secondary"], palette["background"]),
    }

    return {
        "palette": palette,
        "source": f"extracted_from_reference:{','.join(used_files)}",
        "extracted": True,
        "extracted_roles": {role: palette[role] for role in role_order if role in assigned},
        "sampled_files": used_files,
        "palette_diagnostics": diagnostics,
        "note": (
            f"Oklab K-means++ (k={best_run['k']}, sil={best_run['sil']:.3f}) 已提取 {len(assigned)} 个角色色，"
            f"CVD 最小 ΔE2000={min_cvd:.1f}，正文对比度={diagnostics['text_bg_contrast']}:1。"
        ),
    }


def _svg_parse_num(val: str | None, default: float = 0.0) -> float:
    import re

    if val is None:
        return default
    m = re.search(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", str(val))
    return float(m.group(0)) if m else default


def _svg_apply_transform(x: float, y: float, mat: tuple[float, float, float, float, float, float]) -> tuple[float, float]:
    a, b, c, d, e, f = mat
    return a * x + c * y + e, b * x + d * y + f


def _svg_mul_mat(
    m1: tuple[float, float, float, float, float, float],
    m2: tuple[float, float, float, float, float, float],
) -> tuple[float, float, float, float, float, float]:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _svg_parse_transform(t_str: str | None) -> tuple[float, float, float, float, float, float]:
    import re

    mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    if not t_str:
        return mat
    for name, args_s in re.findall(r"(translate|scale|matrix)\s*\(([^)]*)\)", t_str):
        nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", args_s)]
        if name == "translate" and nums:
            tx, ty = nums[0], nums[1] if len(nums) > 1 else 0.0
            mat = _svg_mul_mat(mat, (1.0, 0.0, 0.0, 1.0, tx, ty))
        elif name == "scale" and nums:
            sx, sy = nums[0], nums[1] if len(nums) > 1 else nums[0]
            mat = _svg_mul_mat(mat, (sx, 0.0, 0.0, sy, 0.0, 0.0))
        elif name == "matrix" and len(nums) == 6:
            mat = _svg_mul_mat(mat, tuple(nums))  # type: ignore[arg-type]
    return mat


def _svg_parse_path_commands(d: str) -> tuple[list[tuple[float, float]], list[int], tuple[float, float] | None, tuple[float, float] | None]:
    """将常见 SVG path 指令（M/L/H/V/C/Q/Z，含相对坐标）转为 matplotlib Path 顶点与指令码。"""
    import re
    from matplotlib.path import Path as MplPath

    tokens = re.findall(r"[MLHVQCZmlhvqcz]|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", d or "")
    verts: list[tuple[float, float]] = []
    codes: list[int] = []
    i = 0
    cmd = ""
    cx = cy = sx = sy = 0.0
    prev_pt: tuple[float, float] | None = None
    last_pt: tuple[float, float] | None = None

    def _next_f() -> float:
        nonlocal i
        val = float(tokens[i])
        i += 1
        return val

    while i < len(tokens):
        tok = tokens[i]
        if len(tok) == 1 and tok.isalpha():
            cmd = tok
            i += 1
        if not cmd:
            break
        if cmd in ("M", "m"):
            x, y = _next_f(), _next_f()
            if cmd == "m":
                x, y = cx + x, cy + y
            cx, cy = sx, sy = x, y
            prev_pt = last_pt
            last_pt = (cx, cy)
            verts.append(last_pt)
            codes.append(MplPath.MOVETO)
            cmd = "L" if cmd == "M" else "l"
        elif cmd in ("L", "l"):
            x, y = _next_f(), _next_f()
            if cmd == "l":
                x, y = cx + x, cy + y
            cx, cy = x, y
            prev_pt = last_pt
            last_pt = (cx, cy)
            verts.append(last_pt)
            codes.append(MplPath.LINETO)
        elif cmd in ("H", "h"):
            x = _next_f()
            cx = x if cmd == "H" else cx + x
            prev_pt = last_pt
            last_pt = (cx, cy)
            verts.append(last_pt)
            codes.append(MplPath.LINETO)
        elif cmd in ("V", "v"):
            y = _next_f()
            cy = y if cmd == "V" else cy + y
            prev_pt = last_pt
            last_pt = (cx, cy)
            verts.append(last_pt)
            codes.append(MplPath.LINETO)
        elif cmd in ("C", "c"):
            x1, y1, x2, y2, x, y = (_next_f() for _ in range(6))
            if cmd == "c":
                x1, y1, x2, y2, x, y = cx + x1, cy + y1, cx + x2, cy + y2, cx + x, cy + y
            verts.extend([(x1, y1), (x2, y2), (x, y)])
            codes.extend([MplPath.CURVE4, MplPath.CURVE4, MplPath.CURVE4])
            prev_pt = (x2, y2)
            cx, cy = x, y
            last_pt = (cx, cy)
        elif cmd in ("Q", "q"):
            x1, y1, x, y = (_next_f() for _ in range(4))
            if cmd == "q":
                x1, y1, x, y = cx + x1, cy + y1, cx + x, cy + y
            verts.extend([(x1, y1), (x, y)])
            codes.extend([MplPath.CURVE3, MplPath.CURVE3])
            prev_pt = (x1, y1)
            cx, cy = x, y
            last_pt = (cx, cy)
        elif cmd in ("Z", "z"):
            verts.append((sx, sy))
            codes.append(MplPath.CLOSEPOLY)
            cx, cy = sx, sy
            last_pt = (cx, cy)
            cmd = ""
        else:
            i += 1
    return verts, codes, prev_pt, last_pt


def render_svg_to_png_matplotlib(
    svg_path: Path,
    png_path: Path,
    style_cfg: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """使用 matplotlib 渲染统一/归一化后的 SVG 为 PNG 预览（支持基础图元、内联矢量素材、data URI 位图与 CJK 文字）。"""
    if not detect_renderers().get("python_matplotlib"):
        return False, "matplotlib_unavailable"
    try:
        import base64
        import io
        import re
        import xml.etree.ElementTree as ET

        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib import font_manager
        from matplotlib.patches import Circle, Ellipse, FancyArrowPatch, FancyBboxPatch, PathPatch, Polygon, Rectangle
        from matplotlib.path import Path as MplPath

        raw = svg_path.read_text(encoding="utf-8")
        root = ET.fromstring(raw)
        vb = root.attrib.get("viewBox") or root.attrib.get("viewbox")
        if vb:
            vb_nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?", vb)]
            vw, vh = (vb_nums[2], vb_nums[3]) if len(vb_nums) == 4 else (1200.0, 680.0)
            vx0, vy0 = (vb_nums[0], vb_nums[1]) if len(vb_nums) == 4 else (0.0, 0.0)
        else:
            vx0, vy0 = 0.0, 0.0
            vw = _svg_parse_num(root.attrib.get("width"), 1200.0)
            vh = _svg_parse_num(root.attrib.get("height"), 680.0)

        bg_col = normalize_color((style_cfg or {}).get("palette", {}).get("background")) or "#ffffff"
        cjk_font = find_cjk_font_path()
        font_prop = font_manager.FontProperties(fname=cjk_font) if cjk_font else None
        if font_prop:
            plt.rcParams["font.sans-serif"] = [font_prop.get_name(), "DejaVu Sans"]
        plt.rcParams["axes.unicode_minus"] = False

        dpi = 150
        fig_obj, ax = plt.subplots(figsize=(max(2.0, vw / 100.0), max(2.0, vh / 100.0)), dpi=dpi)
        fig_obj.patch.set_facecolor(bg_col)
        ax.set_facecolor(bg_col)
        ax.set_xlim(vx0, vx0 + vw)
        ax.set_ylim(vy0 + vh, vy0)
        ax.axis("off")

        pil = _load_pil()
        z_counter = [1]

        def _next_z() -> int:
            z_counter[0] += 1
            return z_counter[0]

        def _attr(el: ET.Element, inh: dict[str, str], name: str, default: str = "") -> str:
            st = _svg_parse_style(el.attrib.get("style"))
            if name in st:
                return st[name]
            if name in el.attrib:
                return el.attrib[name]
            return inh.get(name, default)

        def _col_or_none(val: str) -> str | None:
            if not val or val.strip().lower() in ("none", "transparent"):
                return None
            if val.strip().startswith("url("):
                return None
            return normalize_color(val) or val.strip()

        def _walk(el: ET.Element, mat: tuple[float, float, float, float, float, float], inh: dict[str, str]) -> None:
            tag = el.tag.split("}", 1)[-1].lower()
            if tag in ("defs", "style", "title", "desc", "metadata", "script", "marker"):
                return
            local_mat = _svg_mul_mat(mat, _svg_parse_transform(el.attrib.get("transform")))
            sx = math.hypot(local_mat[0], local_mat[1])
            sy = math.hypot(local_mat[2], local_mat[3])
            scale_avg = max(0.05, (sx + sy) / 2.0)

            cur_inh = dict(inh)
            st = _svg_parse_style(el.attrib.get("style"))
            for key in ("fill", "stroke", "stroke-width", "stroke-dasharray", "font-size", "font-weight", "text-anchor", "opacity"):
                if key in st:
                    cur_inh[key] = st[key]
                elif key in el.attrib:
                    cur_inh[key] = el.attrib[key]

            fill = _col_or_none(_attr(el, inh, "fill", "#000000" if tag == "text" else "none"))
            stroke = _col_or_none(_attr(el, inh, "stroke", "none"))
            sw_raw = _svg_parse_num(_attr(el, inh, "stroke-width", "1.0"), 1.0)
            sw = max(0.4, sw_raw * scale_avg * 0.78) if stroke else 0.0
            dash_raw = _attr(el, inh, "stroke-dasharray", "")
            ls = "--" if dash_raw and dash_raw.lower() != "none" else "-"
            fc = fill if fill is not None else "none"
            ec = stroke if stroke is not None else "none"
            alpha_s = _attr(el, inh, "opacity", "1")
            alpha = max(0.0, min(1.0, _svg_parse_num(alpha_s, 1.0)))

            if tag == "rect":
                x = _svg_parse_num(el.attrib.get("x"), 0.0)
                y = _svg_parse_num(el.attrib.get("y"), 0.0)
                w = _svg_parse_num(el.attrib.get("width"), 0.0)
                h = _svg_parse_num(el.attrib.get("height"), 0.0)
                rx = _svg_parse_num(el.attrib.get("rx"), 0.0)
                x0, y0 = _svg_apply_transform(x, y, local_mat)
                x1, y1 = _svg_apply_transform(x + w, y + h, local_mat)
                rw, rh = abs(x1 - x0), abs(y1 - y0)
                if rw > 0 and rh > 0:
                    if rx > 0:
                        ax.add_patch(FancyBboxPatch((min(x0, x1), min(y0, y1)), rw, rh, boxstyle=f"round,pad=0,rounding_size={rx * scale_avg}", facecolor=fc, edgecolor=ec, linewidth=sw, linestyle=ls, alpha=alpha, zorder=_next_z()))
                    else:
                        ax.add_patch(Rectangle((min(x0, x1), min(y0, y1)), rw, rh, facecolor=fc, edgecolor=ec, linewidth=sw, linestyle=ls, alpha=alpha, zorder=_next_z()))
            elif tag == "circle":
                cx, cy = _svg_apply_transform(_svg_parse_num(el.attrib.get("cx")), _svg_parse_num(el.attrib.get("cy")), local_mat)
                r = _svg_parse_num(el.attrib.get("r")) * scale_avg
                if r > 0:
                    ax.add_patch(Circle((cx, cy), r, facecolor=fc, edgecolor=ec, linewidth=sw, alpha=alpha, zorder=_next_z()))
            elif tag == "ellipse":
                cx, cy = _svg_apply_transform(_svg_parse_num(el.attrib.get("cx")), _svg_parse_num(el.attrib.get("cy")), local_mat)
                rx_e = _svg_parse_num(el.attrib.get("rx")) * sx
                ry_e = _svg_parse_num(el.attrib.get("ry")) * sy
                if rx_e > 0 and ry_e > 0:
                    ax.add_patch(Ellipse((cx, cy), rx_e * 2, ry_e * 2, facecolor=fc, edgecolor=ec, linewidth=sw, alpha=alpha, zorder=_next_z()))
            elif tag == "line":
                x1, y1 = _svg_apply_transform(_svg_parse_num(el.attrib.get("x1")), _svg_parse_num(el.attrib.get("y1")), local_mat)
                x2, y2 = _svg_apply_transform(_svg_parse_num(el.attrib.get("x2")), _svg_parse_num(el.attrib.get("y2")), local_mat)
                if stroke:
                    marker_end = el.attrib.get("marker-end", "")
                    if "url(" in marker_end:
                        ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>,head_length=6.5,head_width=4.0", color=ec, linewidth=sw, linestyle=ls, mutation_scale=1.0, zorder=_next_z()))
                    else:
                        ax.plot([x1, x2], [y1, y2], color=ec, linewidth=sw, linestyle=ls, alpha=alpha, zorder=_next_z())
            elif tag in ("polygon", "polyline"):
                nums = [float(x) for x in re.findall(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", el.attrib.get("points", ""))]
                pts = [_svg_apply_transform(nums[j], nums[j + 1], local_mat) for j in range(0, len(nums) - 1, 2)]
                if len(pts) >= 2:
                    if tag == "polygon":
                        ax.add_patch(Polygon(pts, closed=True, facecolor=fc, edgecolor=ec, linewidth=sw, linestyle=ls, alpha=alpha, zorder=_next_z()))
                    else:
                        xs, ys = zip(*pts)
                        ax.plot(xs, ys, color=ec if stroke else fc, linewidth=max(sw, 0.8), linestyle=ls, alpha=alpha, zorder=_next_z())
            elif tag == "path":
                verts, codes, prev_pt, last_pt = _svg_parse_path_commands(el.attrib.get("d", ""))
                if verts and codes:
                    t_verts = [_svg_apply_transform(px, py, local_mat) for px, py in verts]
                    try:
                        ax.add_patch(PathPatch(MplPath(t_verts, codes), facecolor=fc, edgecolor=ec, linewidth=sw, linestyle=ls, alpha=alpha, zorder=_next_z()))
                    except Exception:  # noqa: BLE001
                        xs, ys = zip(*t_verts)
                        ax.plot(xs, ys, color=ec if stroke else "#334155", linewidth=max(sw, 0.8), alpha=alpha, zorder=_next_z())
                    marker_end = el.attrib.get("marker-end", "")
                    if "url(" in marker_end and prev_pt and last_pt and stroke:
                        tp = _svg_apply_transform(prev_pt[0], prev_pt[1], local_mat)
                        tl = _svg_apply_transform(last_pt[0], last_pt[1], local_mat)
                        if math.hypot(tl[0] - tp[0], tl[1] - tp[1]) > 0.5:
                            ax.add_patch(FancyArrowPatch(tp, tl, arrowstyle="-|>,head_length=6.5,head_width=4.0", color=ec, linewidth=sw, mutation_scale=1.0, zorder=_next_z()))
            elif tag == "image" and pil is not None:
                href = el.attrib.get("href") or el.attrib.get("{http://www.w3.org/1999/xlink}href") or ""
                if href.startswith("data:image/") and ";base64," in href:
                    b64 = href.split(";base64,", 1)[1]
                    x0, y0 = _svg_apply_transform(_svg_parse_num(el.attrib.get("x")), _svg_parse_num(el.attrib.get("y")), local_mat)
                    x1, y1 = _svg_apply_transform(_svg_parse_num(el.attrib.get("x")) + _svg_parse_num(el.attrib.get("width")), _svg_parse_num(el.attrib.get("y")) + _svg_parse_num(el.attrib.get("height")), local_mat)
                    try:
                        img_mod = pil[0]
                        with img_mod.open(io.BytesIO(base64.b64decode(b64))) as aim:
                            ax.imshow(aim.convert("RGBA"), extent=(min(x0, x1), max(x0, x1), max(y0, y1), min(y0, y1)), zorder=_next_z())
                    except Exception:  # noqa: BLE001
                        pass
            elif tag == "text":
                txt = "".join(el.itertext()).strip()
                if txt:
                    tx, ty = _svg_apply_transform(_svg_parse_num(el.attrib.get("x")), _svg_parse_num(el.attrib.get("y")), local_mat)
                    fs_px = _svg_parse_num(_attr(el, inh, "font-size", "12"), 12.0) * scale_avg
                    fw = str(_attr(el, inh, "font-weight", "normal")).lower()
                    weight = "bold" if fw in ("bold", "600", "700", "800") else "normal"
                    anchor = str(_attr(el, inh, "text-anchor", "start")).lower()
                    ha = "center" if anchor == "middle" else ("right" if anchor == "end" else "left")
                    t_kw = {"fontproperties": font_prop} if font_prop else {}
                    ax.text(
                        tx,
                        ty,
                        txt,
                        fontsize=max(6.0, fs_px * 0.72),
                        fontweight=weight,
                        color=fill or "#0f172a",
                        ha=ha,
                        va="baseline",
                        zorder=_next_z(),
                        **t_kw,
                    )
                return

            if tag in ("svg", "g", "a"):
                for ch in el:
                    _walk(ch, local_mat, cur_inh)

        _walk(root, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), {})
        png_path.parent.mkdir(parents=True, exist_ok=True)
        fig_obj.subplots_adjust(left=0, right=1, top=1, bottom=0)
        fig_obj.savefig(png_path, dpi=dpi, facecolor=bg_col)
        plt.close(fig_obj)
        return True, "matplotlib_svg_preview"
    except Exception as exc:  # noqa: BLE001
        return False, f"matplotlib_svg_failed: {exc}"


def generate_palette_swatch(style_cfg: dict[str, Any], out_path: Path) -> bool:
    """使用 PIL 合成色板色卡 palette_swatch.png（含色块、角色名、Hex 与 WCAG 对比度标签）。"""
    pil = _load_pil()
    if pil is None:
        return False
    image_mod, draw_mod, font_mod = pil
    cjk_font = find_cjk_font_path()
    f_title = _get_font(font_mod, 24, cjk_font)
    f_sub = _get_font(font_mod, 14, cjk_font)
    f_label = _get_font(font_mod, 14, cjk_font)
    f_small = _get_font(font_mod, 12, cjk_font)

    palette = style_cfg.get("palette", {})
    bg_hex = normalize_color(palette.get("background")) or "#ffffff"
    items = list(palette.items())
    cols = 4
    rows = max(1, math.ceil(len(items) / cols))
    card_w, card_h, gap, pad = 220, 118, 18, 36
    img_w = pad * 2 + cols * card_w + (cols - 1) * gap
    img_h = 112 + rows * card_h + (rows - 1) * gap + pad

    img = image_mod.new("RGB", (img_w, img_h), (255, 255, 255))
    draw = draw_mod.Draw(img)

    draw.text((pad, 26), f"系列图锁定色板色卡 ({style_cfg.get('palette_name', 'scientific')})", fill=(15, 23, 42), font=f_title)
    draw.text(
        (pad, 62),
        f"rules_sha256: {style_cfg.get('rules_sha256', '')[:16]}  |  source: {style_cfg.get('palette_source', 'default')}",
        fill=(71, 85, 105),
        font=f_sub,
    )
    draw.line([(pad, 92), (img_w - pad, 92)], fill=(203, 213, 225), width=2)

    for idx, (role, hex_val) in enumerate(items):
        r_i, c_i = divmod(idx, cols)
        x0 = pad + c_i * (card_w + gap)
        y0 = 112 + r_i * (card_h + gap)
        norm = normalize_color(str(hex_val)) or "#cccccc"
        rgb = hex_to_rgb(norm)
        cr = contrast_ratio(norm, bg_hex)
        aa_tag = "AA" if cr >= 4.5 else ("UI" if cr >= 3.0 else "BG")
        draw.rounded_rectangle([x0, y0, x0 + card_w, y0 + card_h], radius=10, fill=(248, 250, 252), outline=(203, 213, 225), width=2)
        draw.rounded_rectangle([x0 + 10, y0 + 10, x0 + card_w - 10, y0 + 60], radius=6, fill=rgb, outline=(148, 163, 184), width=1)
        draw.text((x0 + 12, y0 + 68), role, fill=(15, 23, 42), font=f_label)
        draw.text((x0 + 12, y0 + 90), f"{norm.upper()}  |  CR vs BG: {cr}:1 [{aa_tag}]", fill=(71, 85, 105), font=f_small)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, dpi=(150, 150))
    return True


def generate_series_contact_sheet(
    figure_cards: list[dict[str, Any]],
    style_cfg: dict[str, Any],
    out_path: Path,
) -> bool:
    """使用 PIL 合成整套系列图并排对比联系表 series_contact_sheet.png。"""
    pil = _load_pil()
    if pil is None or not figure_cards:
        return False
    image_mod, draw_mod, font_mod = pil
    cjk_font = find_cjk_font_path()
    f_title = _get_font(font_mod, 24, cjk_font)
    f_sub = _get_font(font_mod, 14, cjk_font)
    f_card = _get_font(font_mod, 15, cjk_font)
    f_meta = _get_font(font_mod, 12, cjk_font)

    cols = min(3, max(1, len(figure_cards)))
    rows = max(1, math.ceil(len(figure_cards) / cols))
    cell_w, cell_h, thumb_h, gap, pad = 420, 380, 250, 24, 34
    img_w = pad * 2 + cols * cell_w + (cols - 1) * gap
    img_h = 112 + rows * cell_h + (rows - 1) * gap + pad

    sheet = image_mod.new("RGB", (img_w, img_h), (248, 250, 252))
    draw = draw_mod.Draw(sheet)

    draw.text((pad, 26), f"系列图并排视觉一致性联系表 ({len(figure_cards)} 张)", fill=(15, 23, 42), font=f_title)
    draw.text(
        (pad, 62),
        f"case: {style_cfg.get('case_id', '')}  |  rules_sha256: {style_cfg.get('rules_sha256', '')[:16]}  |  mode: {style_cfg.get('operation_mode', 'init')}",
        fill=(71, 85, 105),
        font=f_sub,
    )
    draw.line([(pad, 92), (img_w - pad, 92)], fill=(203, 213, 225), width=2)

    for idx, fc in enumerate(figure_cards):
        r_i, c_i = divmod(idx, cols)
        x0 = pad + c_i * (cell_w + gap)
        y0 = 112 + r_i * (cell_h + gap)
        draw.rounded_rectangle([x0, y0, x0 + cell_w, y0 + cell_h], radius=12, fill=(255, 255, 255), outline=(203, 213, 225), width=2)

        # 缩略图区域
        tx0, ty0, tw, th = x0 + 16, y0 + 16, cell_w - 32, thumb_h
        draw.rounded_rectangle([tx0, ty0, tx0 + tw, ty0 + th], radius=8, fill=(241, 245, 249), outline=(226, 232, 240), width=1)
        png_p = fc.get("png_path")
        pasted = False
        if png_p and Path(png_p).is_file():
            try:
                with image_mod.open(png_p) as rim:
                    rgb = rim.convert("RGB")
                    rgb.thumbnail((tw - 8, th - 8))
                    px = tx0 + (tw - rgb.width) // 2
                    py = ty0 + (th - rgb.height) // 2
                    sheet.paste(rgb, (px, py))
                    pasted = True
            except Exception:  # noqa: BLE001
                pasted = False
        if not pasted:
            draw.text((tx0 + 24, ty0 + th // 2 - 18), f"[SVG Vector Preview]\n{fc.get('figure_id', '')} ({fc.get('width', '?')}x{fc.get('height', '?')})", fill=(71, 85, 105), font=f_sub)

        # 图号、尺寸、方向、主色条
        info_y = ty0 + th + 12
        draw.text((x0 + 16, info_y), f"{fc.get('figure_id', '')}  ({fc.get('orientation', 'unknown')})", fill=(15, 23, 42), font=f_card)
        draw.text(
            (x0 + 16, info_y + 24),
            f"尺寸: {int(fc.get('width') or 0)}x{int(fc.get('height') or 0)} | 节点: {fc.get('node_count', 0)} | 连线: {fc.get('edge_count', 0)} | 嵌入素材: {fc.get('embedded_asset_count', 0)}",
            fill=(71, 85, 105),
            font=f_meta,
        )
        draw.text(
            (x0 + 16, info_y + 44),
            f"模式: {fc.get('rewrite_mode', 'synthesized')} | 渲染: {fc.get('png_backend', 'svg_only')}",
            fill=(100, 116, 139),
            font=f_meta,
        )

        # 主色条
        sw_colors = [c for c in (fc.get("colors") or []) if normalize_color(c)][:8]
        sw_x = x0 + 16
        sw_y = info_y + 68
        draw.text((sw_x, sw_y + 2), "主色:", fill=(71, 85, 105), font=f_meta)
        sx = sw_x + 42
        for col in sw_colors:
            try:
                draw.rounded_rectangle([sx, sw_y, sx + 28, sw_y + 18], radius=3, fill=hex_to_rgb(col), outline=(148, 163, 184), width=1)
                sx += 34
            except ValueError:
                continue

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, dpi=(150, 150))
    return True


def _avg_dist_map(dist_list: list[dict[str, float]]) -> dict[str, float]:
    acc: dict[str, float] = {}
    for d in dist_list:
        for k, v in d.items():
            acc[k] = acc.get(k, 0.0) + float(v)
    tot = sum(acc.values()) or 1.0
    return {k: v / tot for k, v in acc.items()}


def compute_style_consistency_score(
    figure_metrics: list[dict[str, Any]],
    style_cfg: dict[str, Any],
) -> dict[str, Any]:
    """计算跨图 5 维可复算风格一致性评分 (0-100) 并精准定位最离群图稿与数值修复建议。"""
    approved_pal = {normalize_color(v) for v in style_cfg.get("palette", {}).values() if normalize_color(v)}
    if not figure_metrics:
        return {
            "score": 100.0,
            "dimensions": {},
            "outlier_diagnosis": None,
            "per_figure_deviation": {},
        }

    # 提取每张图的 5 维特征
    color_dists: list[dict[str, float]] = []
    stroke_entropies: list[float] = []
    font_means: list[float] = []
    font_cvs: list[float] = []
    whitespaces: list[float] = []
    all_asset_areas: list[float] = []
    fig_asset_means: list[float | None] = []
    off_pal_counts: list[int] = []

    for fm in figure_metrics:
        cd = fm.get("color_distribution")
        if not cd:
            cols = [normalize_color(c) for c in fm.get("colors", []) if normalize_color(c)]
            cd = {c: 1.0 / len(cols) for c in cols} if cols else {}
        color_dists.append(cd)
        off_pal_counts.append(len({normalize_color(c) for c in fm.get("colors", []) if normalize_color(c)} - approved_pal))

        sw_counts = fm.get("stroke_width_counts")
        if not sw_counts:
            sws = fm.get("stroke_widths", [])
            sw_counts = {f"{w:g}": 1 for w in sws}
        stroke_entropies.append(shannon_entropy(sw_counts))

        fvals = fm.get("font_size_values") or fm.get("font_sizes") or []
        font_means.append(sum(fvals) / len(fvals) if fvals else 0.0)
        font_cvs.append(coeff_of_variation([float(x) for x in fvals]))

        whitespaces.append(float(fm.get("whitespace_ratio", 0.5)))

        areas = [float(a) for a in (fm.get("embedded_asset_areas") or []) if a > 0]
        all_asset_areas.extend(areas)
        fig_asset_means.append((sum(areas) / len(areas)) if areas else None)

    n = len(figure_metrics)
    ref_color_dist = _avg_dist_map(color_dists)
    sw_dists = [
        fm.get("stroke_width_counts") or {f"{w:g}": 1 for w in fm.get("stroke_widths", [])}
        for fm in figure_metrics
    ]
    sw_mean_ent = sum(stroke_entropies) / n
    fs_mean_all = sum(font_means) / n
    ws_mean_all = sum(whitespaces) / n
    area_mean_all = (sum(all_asset_areas) / len(all_asset_areas)) if all_asset_areas else 0.0

    # 1. 色板分布一致度（Sliced Wasserstein + Bhattacharyya + 色板外色惩罚）
    pal_sw_dists = [sliced_wasserstein_oklab(cd, ref_color_dist) for cd in color_dists]
    pal_bh_dists = [bhattacharyya_distance(cd, ref_color_dist) for cd in color_dists]
    avg_sw = sum(pal_sw_dists) / n
    avg_bh = sum(pal_bh_dists) / n
    off_pal_penalty = min(40.0, sum(off_pal_counts) * 5.0)
    score_palette = max(0.0, min(100.0, 100.0 - avg_sw * 260.0 - avg_bh * 22.0 - off_pal_penalty))

    # 2. 描边宽度熵与集合离散度
    ent_spread = max(stroke_entropies) - min(stroke_entropies) if n >= 2 else 0.0
    union_sw = set().union(*(set(d.keys()) for d in sw_dists)) if sw_dists else set()
    inter_sw = set.intersection(*(set(d.keys()) for d in sw_dists)) if (n >= 2 and all(sw_dists)) else union_sw
    sw_jaccard = (len(inter_sw) / len(union_sw)) if union_sw else 1.0
    score_stroke = max(0.0, min(100.0, 100.0 - ent_spread * 28.0 - (1.0 - sw_jaccard) * 45.0))

    # 3. 字号变异系数（跨图均值 CV + 图内平均 CV 离散）
    cross_fs_cv = coeff_of_variation([m for m in font_means if m > 0])
    inner_cv_spread = (max(font_cvs) - min(font_cvs)) if n >= 2 else 0.0
    score_font = max(0.0, min(100.0, 100.0 - cross_fs_cv * 180.0 - inner_cv_spread * 80.0))

    # 4. 留白占比一致度
    ws_spread = (max(whitespaces) - min(whitespaces)) if n >= 2 else 0.0
    score_ws = max(0.0, min(100.0, 100.0 - ws_spread * 160.0))

    # 5. 视觉资产面积归一化偏差
    has_asset_areas = len(all_asset_areas) >= 2
    area_cv = coeff_of_variation(all_asset_areas) if has_asset_areas else 0.0
    score_area = max(0.0, min(100.0, 100.0 - area_cv * 95.0)) if has_asset_areas else 100.0

    weights = {
        "palette_distribution": 0.30,
        "stroke_consistency": 0.20,
        "font_size_cv": 0.20,
        "whitespace_consistency": 0.15,
        "asset_area_consistency": 0.15 if has_asset_areas else 0.0,
    }
    w_sum = sum(weights.values()) or 1.0
    dim_scores = {
        "palette_distribution": round(score_palette, 2),
        "stroke_consistency": round(score_stroke, 2),
        "font_size_cv": round(score_font, 2),
        "whitespace_consistency": round(score_ws, 2),
        "asset_area_consistency": round(score_area, 2),
    }
    total_score = round(sum(dim_scores[k] * (weights[k] / w_sum) for k in weights), 2)

    # 逐图离群度与具体修复建议
    per_fig_dev: dict[str, dict[str, Any]] = {}
    worst_fid = None
    worst_dev = -1.0
    for idx, fm in enumerate(figure_metrics):
        fid = str(fm["figure_id"])
        dev_pal = pal_sw_dists[idx] * 260.0 + pal_bh_dists[idx] * 22.0 + off_pal_counts[idx] * 12.0
        dev_stroke = abs(stroke_entropies[idx] - sw_mean_ent) * 35.0
        dev_font = (abs(font_means[idx] - fs_mean_all) / max(1.0, fs_mean_all)) * 180.0
        dev_ws = abs(whitespaces[idx] - ws_mean_all) * 160.0
        fa = fig_asset_means[idx]
        dev_area = ((abs(fa - area_mean_all) / max(1.0, area_mean_all)) * 95.0) if (fa is not None and area_mean_all > 0) else 0.0
        comp = {
            "palette_distribution": round(dev_pal, 2),
            "stroke_consistency": round(dev_stroke, 2),
            "font_size_cv": round(dev_font, 2),
            "whitespace_consistency": round(dev_ws, 2),
            "asset_area_consistency": round(dev_area, 2),
        }
        tot_dev = round(sum(comp.values()), 2)
        dom_dim = max(comp.items(), key=lambda kv: kv[1])[0]
        per_fig_dev[fid] = {
            "total_deviation": tot_dev,
            "dominant_drift_dimension": dom_dim,
            "dimension_deviations": comp,
            "palette_wasserstein": round(pal_sw_dists[idx], 4),
            "palette_bhattacharyya": round(pal_bh_dists[idx], 4),
            "stroke_entropy": round(stroke_entropies[idx], 4),
            "font_size_mean": round(font_means[idx], 2),
            "whitespace_ratio": round(whitespaces[idx], 4),
        }
        if tot_dev > worst_dev:
            worst_dev = tot_dev
            worst_fid = fid

    outlier_diagnosis = None
    if worst_fid is not None and n >= 2 and (worst_dev > 3.0 or total_score < 95.0):
        wi = next(i for i, fm in enumerate(figure_metrics) if str(fm["figure_id"]) == worst_fid)
        dinfo = per_fig_dev[worst_fid]
        dom = dinfo["dominant_drift_dimension"]
        suggestions: list[str] = []
        if dinfo["dimension_deviations"]["palette_distribution"] > 5.0 or off_pal_counts[wi] > 0:
            suggestions.append(
                f"色板偏移 (Oklab W1={dinfo['palette_wasserstein']:.3f}, Bh={dinfo['palette_bhattacharyya']:.3f}, 色板外色={off_pal_counts[wi]})："
                f"将非锁定色重映射至 style_config.palette 并按 prompts_pack.json 定向重绘 {worst_fid}。"
            )
        if dinfo["dimension_deviations"]["font_size_cv"] > 5.0:
            suggestions.append(
                f"字号漂移 (当前均值={dinfo['font_size_mean']:.1f}px vs 系列均值={fs_mean_all:.1f}px)："
                f"统一吸附至字号阶梯 {sorted(set(style_cfg.get('typography', {}).get('font_sizes', {}).values()))}。"
            )
        if dinfo["dimension_deviations"]["stroke_consistency"] > 5.0:
            suggestions.append(
                f"描边熵偏移 (当前={dinfo['stroke_entropy']:.2f} vs 均值={sw_mean_ent:.2f})："
                f"收束至锁定线宽阶梯 {sorted(set(style_cfg.get('strokes', {}).values()))}。"
            )
        if dinfo["dimension_deviations"]["whitespace_consistency"] > 5.0:
            suggestions.append(
                f"留白比例偏移 (当前={dinfo['whitespace_ratio']:.2f} vs 均值={ws_mean_all:.2f})："
                f"调整边距或画布留白至接近系列均值。"
            )
        if dinfo["dimension_deviations"]["asset_area_consistency"] > 5.0 and fig_asset_means[wi] is not None:
            suggestions.append(
                f"素材视觉面积偏移 (当前={fig_asset_means[wi]:.0f}px² vs 均值={area_mean_all:.0f}px²)："
                f"启用等视觉重量面积归一化缩放。"
            )
        outlier_diagnosis = {
            "outlier_figure": worst_fid,
            "total_deviation": worst_dev,
            "dominant_drift_dimension": dom,
            "repair_suggestions": suggestions or [f"轻微偏差，建议复核 {worst_fid} 的 {dom} 维度。"],
        }

    return {
        "score": total_score,
        "dimensions": dim_scores,
        "metrics_summary": {
            "palette_avg_wasserstein_oklab": round(avg_sw, 4),
            "palette_avg_bhattacharyya": round(avg_bh, 4),
            "stroke_entropy_spread": round(ent_spread, 4),
            "stroke_jaccard": round(sw_jaccard, 4),
            "font_size_cross_cv": round(cross_fs_cv, 4),
            "whitespace_spread": round(ws_spread, 4),
            "asset_area_cv": round(area_cv, 4) if has_asset_areas else None,
        },
        "outlier_diagnosis": outlier_diagnosis,
        "per_figure_deviation": per_fig_dev,
    }


def build_style_audit(
    case_id: str,
    style_cfg: dict[str, Any],
    figure_metrics: list[dict[str, Any]],
    render_manifest: dict[str, Any],
    raster_audit: dict[str, Any] | None,
    uncertainty: list[str],
    extra_render_status: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], str]:
    """构建量化风格审计报告 style_audit.{json,md}（含 v3 跨图一致性评分与离群修复建议）。"""
    approved_pal = {normalize_color(v) for v in style_cfg.get("palette", {}).values() if normalize_color(v)}
    approved_font = " ".join(str(style_cfg.get("typography", {}).get("font_stack", "")).replace("'", "").replace('"', "").lower().split())
    min_fs = float(style_cfg.get("typography", {}).get("min_font_size", 9))

    off_palette_total = 0
    font_mismatch_figs: list[str] = []
    min_font_seen: float | None = None
    marker_sets: dict[str, list[str]] = {}
    per_figure: list[dict[str, Any]] = []
    png_by_fig = {r["figure_id"]: r for r in render_manifest.get("rendered_figures", [])}

    for fm in figure_metrics:
        fid = fm["figure_id"]
        cols = [normalize_color(c) for c in fm.get("colors", []) if normalize_color(c)]
        off_pal = sorted(set(cols) - approved_pal)
        off_palette_total += len(off_pal)

        ffs = [" ".join(f.replace("'", "").replace('"', "").lower().split()) for f in fm.get("font_families", [])]
        if any(f != approved_font for f in ffs):
            font_mismatch_figs.append(fid)

        f_sizes = fm.get("font_sizes", [])
        if f_sizes:
            cur_min = min(f_sizes)
            min_font_seen = cur_min if min_font_seen is None else min(min_font_seen, cur_min)

        marker_sets[fid] = sorted(fm.get("marker_ids", []))
        r_info = png_by_fig.get(fid, {})
        emb = fm.get("embedded_assets", {})
        emb_svg = sum(v.get("svg", 0) for v in emb.values())
        emb_raster = sum(v.get("raster_data_uri", 0) for v in emb.values())
        emb_fallback = sum(v.get("fallback", 0) for v in emb.values())

        per_figure.append(
            {
                "figure_id": fid,
                "orientation": fm.get("orientation"),
                "width": fm.get("width"),
                "height": fm.get("height"),
                "rewrite_mode": fm.get("rewrite_mode", "synthesized"),
                "node_count": fm.get("node_count", 0),
                "edge_count": fm.get("edge_count", 0),
                "color_count": len(cols),
                "off_palette_colors": off_pal,
                "font_unified": fid not in font_mismatch_figs,
                "min_font_size": min(f_sizes) if f_sizes else None,
                "stroke_widths": fm.get("stroke_widths", []),
                "corner_radii": fm.get("corner_radii", []),
                "marker_ids": marker_sets[fid],
                "whitespace_ratio": fm.get("whitespace_ratio"),
                "embedded_svg_assets": emb_svg,
                "embedded_raster_assets": emb_raster,
                "fallback_missing_assets": emb_fallback,
                "png_file": r_info.get("png_file"),
                "png_backend": r_info.get("png_backend"),
            }
        )

    consistency = compute_style_consistency_score(figure_metrics, style_cfg)
    marker_unified = len({tuple(v) for v in marker_sets.values()}) <= 1 if marker_sets else True
    degradations = list(render_manifest.get("degradations", []))
    audit: dict[str, Any] = {
        "schema_version": "3.0",
        "generated_at": utc_now_iso(),
        "case_id": case_id,
        "rules_sha256": style_cfg["rules_sha256"],
        "palette_source": style_cfg.get("palette_source", "default_okabe_ito_scientific"),
        "palette_diagnostics": style_cfg.get("palette_diagnostics"),
        "figure_count": len(per_figure),
        "style_consistency_score": consistency["score"],
        "consistency_dimensions": consistency["dimensions"],
        "consistency_metrics": consistency["metrics_summary"],
        "outlier_diagnosis": consistency["outlier_diagnosis"],
        "off_palette_color_count": off_palette_total,
        "font_unified_all": len(font_mismatch_figs) == 0,
        "font_mismatch_figures": font_mismatch_figs,
        "min_font_size_seen": min_font_seen,
        "min_font_size_threshold": min_fs,
        "marker_unified_all": marker_unified,
        "raster_luminance_spread": raster_audit.get("luminance_spread") if raster_audit else None,
        "raster_sampling_backend": raster_audit.get("sampling_backend") if raster_audit else None,
        "render_status": {
            "png_count": sum(1 for f in per_figure if f.get("png_file")),
            "svg_count": len(per_figure),
            "backends_used": sorted({str(f.get("png_backend") or "svg_only") for f in per_figure}),
            **(extra_render_status or {}),
        },
        "degradations": degradations,
        "uncertainty": list(uncertainty),
        "figures": per_figure,
    }

    lines = [
        f"# 系列图量化风格审计报告（`{case_id}`）",
        "",
        f"- 规则哈希 (`rules_sha256`): `{style_cfg['rules_sha256']}`",
        f"- 色板来源: `{audit['palette_source']}`",
        f"- **跨图视觉风格一致性评分 (`style_consistency_score`)**: **`{consistency['score']} / 100`**",
        f"- 分维得分: " + " | ".join(f"`{k}={v}`" for k, v in consistency["dimensions"].items()),
        f"- 图稿数量: `{audit['figure_count']}`（PNG 预览 `{audit['render_status']['png_count']}` 张，后端 `{', '.join(audit['render_status']['backends_used'])}`）",
        f"- 色板外颜色总数: `{off_palette_total}`",
        f"- 字体全系列统一: `{audit['font_unified_all']}`（最小字号 `{min_font_seen}` / 阈值 `{min_fs}`）",
        f"- 箭头 marker 统一: `{marker_unified}`",
    ]
    if raster_audit:
        lines.append(f"- 位图亮度跨度: `{raster_audit.get('luminance_spread')}`（采样后端 `{raster_audit.get('sampling_backend')}`）")
    od = consistency.get("outlier_diagnosis")
    if od:
        lines.extend(["", "## 最离群图稿诊断与修复建议", "", f"- 最离群图稿: **`{od['outlier_figure']}`**（主偏移维度: `{od['dominant_drift_dimension']}`, 偏差分: `{od['total_deviation']}`）"])
        for sg in od.get("repair_suggestions", []):
            lines.append(f"- {sg}")
    lines.extend(["", "## 逐图核查汇总", "", "| 图号 | 方向 | 尺寸 | 模式 | 节点/连线 | 留白率 | 色板外色 | 真实嵌入素材 (SVG/位图) | 渲染后端 |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"])
    for f in per_figure:
        ws_s = f"{f['whitespace_ratio']:.2f}" if f.get("whitespace_ratio") is not None else "-"
        lines.append(
            f"| `{f['figure_id']}` | `{f['orientation']}` | `{int(f['width'] or 0)}x{int(f['height'] or 0)}` | `{f['rewrite_mode']}` "
            f"| `{f['node_count']}/{f['edge_count']}` | `{ws_s}` | `{len(f['off_palette_colors'])}` "
            f"| `{f['embedded_svg_assets']}/{f['embedded_raster_assets']}` (缺:{f['fallback_missing_assets']}) | `{f['png_backend'] or 'svg_only'}` |"
        )
    if degradations:
        lines.extend(["", "## 降级与限制说明", ""])
        for d in degradations:
            lines.append(f"- {d}")
    if uncertainty:
        lines.extend(["", "## 不确定项 (`uncertainty`)", ""])
        for u in uncertainty:
            lines.append(f"- {u}")
    md = "\n".join(lines).rstrip() + "\n"
    return audit, md


def save_style_audit(audit: dict[str, Any], md: str, json_path: Path, md_path: Path) -> None:
    write_json(json_path, audit)
    write_text(md_path, md)
