#!/usr/bin/env python3
"""确定性矢量 SVG 系列图合成器（纯标准库），含可选 PNG 预览导出与位图系列一致性审计。"""

from __future__ import annotations

import argparse
import base64
import copy
import math
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from series_common import (  # noqa: E402
    NUM_RE,
    RASTER_EMBED_EXTENSIONS,
    SHAPE_TAGS,
    _parse_style_attr as _parse_style_dict,
    _strip_ns,
    align_to_grid,
    build_series_color_remap,
    detect_renderers,
    inspect_png_header,
    normalize_color,
    parse_svg_metrics,
    read_json,
    read_text_safe,
    utc_now_iso,
    write_json,
    write_text,
)
from series_visuals import render_svg_to_png_matplotlib  # noqa: E402

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)
CSS_COLOR_RE = re.compile(r"(#[0-9a-fA-F]{3,8}\b|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}(?:\s*,\s*[\d.]+)?\s*\))")
CSS_DECL_COLOR_RE = re.compile(r"(\b(?:fill|stroke|stop-color)\s*:\s*)([^;}\n]+)", re.IGNORECASE)
CSS_DECL_FONT_RE = re.compile(r"(\bfont-family\s*:\s*)([^;}\n]+)", re.IGNORECASE)
CSS_DECL_FS_RE = re.compile(r"(\bfont-size\s*:\s*)([^;}\n]+)", re.IGNORECASE)
CSS_DECL_SW_RE = re.compile(r"(\bstroke-width\s*:\s*)([^;}\n]+)", re.IGNORECASE)
CSS_MARKER_REF_RE = re.compile(r"url\(\s*#[^)]+\s*\)", re.IGNORECASE)


def _display_text_width(text: str, font_size: float) -> float:
    """估算中英文混排像素宽度，防止标签溢出节点框。"""
    units = 0.0
    for ch in text:
        if ord(ch) > 127:
            units += 1.05
        elif ch.isupper():
            units += 0.68
        else:
            units += 0.56
    return units * font_size


def _tint_hex(hex_color: str, mix_white: float = 0.88) -> str:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    nr = int(round(r * (1 - mix_white) + 255 * mix_white))
    ng = int(round(g * (1 - mix_white) + 255 * mix_white))
    nb = int(round(b * (1 - mix_white) + 255 * mix_white))
    return f"#{nr:02x}{ng:02x}{nb:02x}"


def _icon_svg(shape: str, cx: float, cy: float, r: float, stroke_color: str, stroke_w: float, bg_color: str) -> str:
    """渲染统一描边风格的扁平矢量图标（仅使用锁定色板颜色）。"""
    s = shape.lower()
    if s in ("circle", "cell"):
        return (
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" fill="{bg_color}" stroke="{stroke_color}" stroke-width="{stroke_w}"/>'
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r * 0.36:.1f}" fill="{stroke_color}"/>'
        )
    if s in ("diamond", "decision"):
        pts = f"{cx:.1f},{cy - r:.1f} {cx + r:.1f},{cy:.1f} {cx:.1f},{cy + r:.1f} {cx - r:.1f},{cy:.1f}"
        return f'<polygon points="{pts}" fill="{bg_color}" stroke="{stroke_color}" stroke-width="{stroke_w}" stroke-linejoin="round"/>'
    if s in ("hexagon", "molecule", "reactor"):
        pts = " ".join(
            f"{cx + r * math.cos(math.radians(60 * k - 30)):.1f},{cy + r * math.sin(math.radians(60 * k - 30)):.1f}"
            for k in range(6)
        )
        return (
            f'<polygon points="{pts}" fill="{bg_color}" stroke="{stroke_color}" stroke-width="{stroke_w}" stroke-linejoin="round"/>'
            f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r * 0.28:.1f}" fill="{stroke_color}"/>'
        )
    if s in ("flask", "tube", "sample"):
        top_w = r * 0.42
        return (
            f'<path d="M {cx - top_w:.1f} {cy - r:.1f} L {cx + top_w:.1f} {cy - r:.1f} '
            f'L {cx + top_w:.1f} {cy - r * 0.25:.1f} L {cx + r * 0.92:.1f} {cy + r * 0.85:.1f} '
            f'L {cx - r * 0.92:.1f} {cy + r * 0.85:.1f} L {cx - top_w:.1f} {cy - r * 0.25:.1f} Z" '
            f'fill="{bg_color}" stroke="{stroke_color}" stroke-width="{stroke_w}" stroke-linejoin="round"/>'
        )
    if s in ("database", "storage"):
        ry = r * 0.34
        return (
            f'<rect x="{cx - r * 0.82:.1f}" y="{cy - r * 0.65:.1f}" width="{r * 1.64:.1f}" height="{r * 1.3:.1f}" '
            f'rx="{ry:.1f}" fill="{bg_color}" stroke="{stroke_color}" stroke-width="{stroke_w}"/>'
            f'<line x1="{cx - r * 0.82:.1f}" y1="{cy - r * 0.15:.1f}" x2="{cx + r * 0.82:.1f}" y2="{cy - r * 0.15:.1f}" '
            f'stroke="{stroke_color}" stroke-width="{stroke_w}"/>'
        )
    if s in ("chart", "sensor", "plot"):
        return (
            f'<rect x="{cx - r * 0.9:.1f}" y="{cy - r * 0.85:.1f}" width="{r * 1.8:.1f}" height="{r * 1.7:.1f}" '
            f'rx="4" fill="{bg_color}" stroke="{stroke_color}" stroke-width="{stroke_w}"/>'
            f'<polyline points="{cx - r * 0.55:.1f},{cy + r * 0.4:.1f} {cx - r * 0.1:.1f},{cy - r * 0.15:.1f} '
            f'{cx + r * 0.25:.1f},{cy + r * 0.15:.1f} {cx + r * 0.58:.1f},{cy - r * 0.42:.1f}" '
            f'fill="none" stroke="{stroke_color}" stroke-width="{stroke_w}" stroke-linecap="round" stroke-linejoin="round"/>'
        )
    if s in ("document", "report", "file"):
        return (
            f'<rect x="{cx - r * 0.72:.1f}" y="{cy - r * 0.9:.1f}" width="{r * 1.44:.1f}" height="{r * 1.8:.1f}" '
            f'rx="4" fill="{bg_color}" stroke="{stroke_color}" stroke-width="{stroke_w}"/>'
            f'<line x1="{cx - r * 0.4:.1f}" y1="{cy - r * 0.3:.1f}" x2="{cx + r * 0.4:.1f}" y2="{cy - r * 0.3:.1f}" stroke="{stroke_color}" stroke-width="{stroke_w}"/>'
            f'<line x1="{cx - r * 0.4:.1f}" y1="{cy + r * 0.1:.1f}" x2="{cx + r * 0.4:.1f}" y2="{cy + r * 0.1:.1f}" stroke="{stroke_color}" stroke-width="{stroke_w}"/>'
        )
    # 默认圆角矩形符号
    return (
        f'<rect x="{cx - r * 0.88:.1f}" y="{cy - r * 0.78:.1f}" width="{r * 1.76:.1f}" height="{r * 1.56:.1f}" '
        f'rx="4" fill="{bg_color}" stroke="{stroke_color}" stroke-width="{stroke_w}"/>'
        f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r * 0.26:.1f}" fill="{stroke_color}"/>'
    )


def _safe_id(raw: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw)).strip("_") or "asset"


def compute_visual_weight_scale(
    src_w: float,
    src_h: float,
    target_area: float,
    max_dim: float,
    fill_factor: float = 0.72,
) -> tuple[float, float, float]:
    """等视觉重量面积归一化缩放：保持跨素材渲染视觉面积接近，同时不越出最大包围盒。"""
    sw = max(1e-3, float(src_w))
    sh = max(1e-3, float(src_h))
    eff_area = sw * sh * max(0.25, min(1.0, float(fill_factor)))
    scale_area = math.sqrt(max(1.0, float(target_area)) / eff_area)
    scale_cap = float(max_dim) / max(sw, sh)
    scale = min(scale_area, scale_cap)
    return scale, sw * scale, sh * scale


def compute_aabb_overlaps(boxes: list[dict[str, Any]], padding: float = 2.0) -> list[tuple[int, int]]:
    """检测 AABB 矩形列表中发生碰撞的下标对（跳过同属 owner 的节点/文本对）。"""
    overlaps: list[tuple[int, int]] = []
    n = len(boxes)
    for i in range(n):
        a = boxes[i]
        for j in range(i + 1, n):
            b = boxes[j]
            if a.get("owner") and a.get("owner") == b.get("owner"):
                continue
            if a.get("kind") == "node" and b.get("kind") == "node" and a.get("fixed") and b.get("fixed"):
                continue
            if (
                a["x"] - padding < b["x"] + b["w"]
                and a["x"] + a["w"] + padding > b["x"]
                and a["y"] - padding < b["y"] + b["h"]
                and a["y"] + a["h"] + padding > b["y"]
            ):
                overlaps.append((i, j))
    return overlaps


def resolve_aabb_collisions(
    boxes: list[dict[str, Any]],
    bounds: tuple[float, float, float, float],
    grid_unit: float = 4.0,
    padding: float = 4.0,
    max_iters: int = 80,
) -> list[dict[str, Any]]:
    """AABB 最小位移避让（贪心分离 + 冲突框最小位移螺旋空位搜索 + 网格对齐重校验）。"""
    x_min, y_min, x_max, y_max = bounds
    gu = max(1.0, float(grid_unit))
    orig = [dict(b) for b in boxes]
    out = [dict(b) for b in boxes]

    def _clamped_snap(item: dict[str, Any], nx: float, ny: float) -> tuple[float, float]:
        sx = max(x_min, min(x_max - item["w"], align_to_grid(nx, gu)))
        sy = max(y_min, min(y_max - item["h"], align_to_grid(ny, gu)))
        return sx, sy

    def _collides_at(idx: int, cx: float, cy: float, pad: float) -> bool:
        me = out[idx]
        for k, other in enumerate(out):
            if k == idx:
                continue
            if me.get("owner") and me.get("owner") == other.get("owner"):
                continue
            if (
                cx - pad < other["x"] + other["w"]
                and cx + me["w"] + pad > other["x"]
                and cy - pad < other["y"] + other["h"]
                and cy + me["h"] + pad > other["y"]
            ):
                return True
        return False

    # 阶段 1：迭代最小穿透轴贪心分离
    for _ in range(max_iters):
        pairs = compute_aabb_overlaps(out, padding=padding * 0.5)
        if not pairs:
            break
        moved = False
        for i, j in pairs:
            a, b = out[i], out[j]
            if a.get("fixed") and b.get("fixed"):
                continue
            ox = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"]) + padding
            oy = min(a["y"] + a["h"], b["y"] + b["h"]) - max(a["y"], b["y"]) + padding
            if ox <= 0 or oy <= 0:
                continue
            acx, acy = a["x"] + a["w"] * 0.5, a["y"] + a["h"] * 0.5
            bcx, bcy = b["x"] + b["w"] * 0.5, b["y"] + b["h"] * 0.5
            if oy <= ox * 1.15:
                dx, dy = 0.0, (1.0 if bcy >= acy else -1.0) * oy
            else:
                dx, dy = (1.0 if bcx >= acx else -1.0) * ox, 0.0
            if a.get("fixed"):
                b["x"] += dx
                b["y"] += dy
            elif b.get("fixed"):
                a["x"] -= dx
                a["y"] -= dy
            else:
                a["x"] -= dx * 0.5
                a["y"] -= dy * 0.5
                b["x"] += dx * 0.5
                b["y"] += dy * 0.5
            for item in (a, b):
                if not item.get("fixed"):
                    item["x"] = max(x_min, min(x_max - item["w"], item["x"]))
                    item["y"] = max(y_min, min(y_max - item["h"], item["y"]))
            moved = True
        if not moved:
            break

    # 阶段 2：先吸附网格，再对所有仍发生碰撞的可移动框按距原锚点距离做螺旋网格空位搜索
    for item in out:
        if not item.get("fixed"):
            item["x"], item["y"] = _clamped_snap(item, item["x"], item["y"])

    step = max(4.0, gu)
    for _pass in range(2):
        bad_pairs = compute_aabb_overlaps(out, padding=padding * 0.5)
        if not bad_pairs:
            break
        conflict_ids = sorted({idx for pair in bad_pairs for idx in pair if not out[idx].get("fixed")})
        for idx in conflict_ids:
            if not _collides_at(idx, out[idx]["x"], out[idx]["y"], padding * 0.5):
                continue
            item = out[idx]
            ax0, ay0 = orig[idx]["x"], orig[idx]["y"]
            found = False
            max_ring = int(max(x_max - x_min, y_max - y_min) / step) + 2
            for ring in range(1, max_ring):
                best_pt: tuple[float, float] | None = None
                best_d2 = float("inf")
                for dx_i in range(-ring, ring + 1):
                    for dy_i in range(-ring, ring + 1):
                        if max(abs(dx_i), abs(dy_i)) != ring:
                            continue
                        cx, cy = _clamped_snap(item, ax0 + dx_i * step, ay0 + dy_i * step)
                        if not _collides_at(idx, cx, cy, padding * 0.5):
                            d2 = (cx - ax0) ** 2 + (cy - ay0) ** 2
                            if d2 < best_d2:
                                best_d2 = d2
                                best_pt = (cx, cy)
                if best_pt is not None:
                    item["x"], item["y"] = best_pt
                    found = True
                    break
            if not found:
                # 兜底扫描更细步长网格
                sx_cur = x_min
                while sx_cur <= x_max - item["w"] and not found:
                    sy_cur = y_min
                    while sy_cur <= y_max - item["h"]:
                        if not _collides_at(idx, sx_cur, sy_cur, padding * 0.25):
                            item["x"], item["y"] = sx_cur, sy_cur
                            found = True
                            break
                        sy_cur += step
                    sx_cur += step
    return out


def _snap_numeric(val: float, allowed: list[float], min_floor: float | None = None) -> float:
    if min_floor is not None:
        val = max(val, min_floor)
    if not allowed:
        return round(val, 2)
    return min(allowed, key=lambda cand: abs(cand - val))


def _serialize_clean_svg_element(elem: ET.Element) -> str:
    """无命名空间前缀序列化 SVG 节点，防止 ns0: 污染输出。"""
    def _clean(node: ET.Element) -> ET.Element:
        tag = _strip_ns(node.tag)
        new_el = ET.Element(tag)
        for ak, av in node.attrib.items():
            if ak.lower().startswith("on"):
                continue  # 剥离事件处理器
            if ak.startswith("{"):
                ns, local = ak[1:].split("}", 1)
                if ns == XLINK_NS and local == "href":
                    new_el.set("href", av)
                continue
            if ak.lower().startswith("xmlns"):
                continue
            new_el.set(ak, av)
        new_el.text = node.text
        for ch in node:
            ctag = _strip_ns(ch.tag).lower()
            if ctag in ("script", "foreignobject", "metadata", "marker"):
                continue
            new_el.append(_clean(ch))
        new_el.tail = node.tail
        return new_el

    return ET.tostring(_clean(elem), encoding="unicode")


def _remap_css_color_value(val: str, color_remap: dict[str, str], palette: dict[str, str]) -> str:
    s = val.strip()
    low = s.lower()
    if low in ("none", "transparent", "inherit", "currentcolor") or low.startswith("url("):
        return s
    norm = normalize_color(s)
    if not norm:
        return s
    if norm in color_remap:
        return color_remap[norm]
    extra = build_series_color_remap([norm], palette)
    mapped = extra.get(norm, norm)
    color_remap[norm] = mapped
    return mapped


def _normalize_element_style(
    elem: ET.Element,
    color_remap: dict[str, str],
    palette: dict[str, str],
    font_stack: str,
    allowed_font_sizes: list[float],
    min_font_size: float,
    allowed_strokes: list[float],
    allowed_radii: list[float],
    accent_hex: str,
    is_asset_icon: bool = False,
) -> None:
    tag = _strip_ns(elem.tag).lower()
    attrib = elem.attrib
    style_d = _parse_style_dict(attrib.get("style"))
    has_style = "style" in attrib

    for cname in ("fill", "stroke", "stop-color"):
        if cname in style_d:
            style_d[cname] = _remap_css_color_value(style_d[cname], color_remap, palette)
        if cname in attrib:
            attrib[cname] = _remap_css_color_value(attrib[cname], color_remap, palette)

    if "font-family" in style_d:
        style_d["font-family"] = font_stack
    if "font-family" in attrib or tag in ("text", "tspan"):
        attrib["font-family"] = font_stack

    if "font-size" in style_d:
        m = NUM_RE.search(style_d["font-size"])
        if m:
            snapped = _snap_numeric(float(m.group(0)), allowed_font_sizes, min_floor=min_font_size)
            style_d["font-size"] = f"{snapped:g}"
    if "font-size" in attrib:
        m = NUM_RE.search(attrib["font-size"])
        if m:
            snapped = _snap_numeric(float(m.group(0)), allowed_font_sizes, min_floor=min_font_size)
            attrib["font-size"] = f"{snapped:g}"

    if "stroke-width" in style_d:
        m = NUM_RE.search(style_d["stroke-width"])
        if m and float(m.group(0)) > 0:
            snapped = _snap_numeric(allowed_strokes[0] if is_asset_icon and not allowed_strokes else float(m.group(0)), allowed_strokes)
            style_d["stroke-width"] = f"{snapped:g}"
    if "stroke-width" in attrib:
        m = NUM_RE.search(attrib["stroke-width"])
        if m and float(m.group(0)) > 0:
            snapped = _snap_numeric(float(m.group(0)), allowed_strokes)
            attrib["stroke-width"] = f"{snapped:g}"

    if tag == "rect":
        for rk in ("rx", "ry"):
            if rk in attrib:
                m = NUM_RE.search(attrib[rk])
                if not m or float(m.group(0)) <= 0:
                    del attrib[rk]
                else:
                    snapped = _snap_numeric(float(m.group(0)), allowed_radii)
                    attrib[rk] = f"{snapped:g}"

    # 统一箭头 marker 引用
    eff_stroke = normalize_color(style_d.get("stroke") or attrib.get("stroke"))
    target_marker = "url(#arrow-accent)" if (eff_stroke and eff_stroke == accent_hex) else "url(#arrow-edge)"
    for mk in ("marker-end", "marker-start", "marker-mid"):
        if mk in style_d and CSS_MARKER_REF_RE.search(style_d[mk]):
            style_d[mk] = target_marker
        if mk in attrib and CSS_MARKER_REF_RE.search(attrib[mk]):
            attrib[mk] = target_marker

    if has_style and style_d:
        attrib["style"] = "; ".join(f"{k}: {v}" for k, v in style_d.items())


def _normalize_css_block(
    css_text: str,
    color_remap: dict[str, str],
    palette: dict[str, str],
    font_stack: str,
    allowed_font_sizes: list[float],
    min_font_size: float,
    allowed_strokes: list[float],
) -> str:
    txt = CSS_DECL_COLOR_RE.sub(lambda m: m.group(1) + _remap_css_color_value(m.group(2), color_remap, palette), css_text)
    txt = CSS_DECL_FONT_RE.sub(lambda m: m.group(1) + font_stack, txt)
    def _fs_sub(m: re.Match[str]) -> str:
        nm = NUM_RE.search(m.group(2))
        if not nm:
            return m.group(0)
        return m.group(1) + f"{_snap_numeric(float(nm.group(0)), allowed_font_sizes, min_floor=min_font_size):g}px"
    def _sw_sub(m: re.Match[str]) -> str:
        nm = NUM_RE.search(m.group(2))
        if not nm or float(nm.group(0)) <= 0:
            return m.group(0)
        return m.group(1) + f"{_snap_numeric(float(nm.group(0)), allowed_strokes):g}"
    txt = CSS_DECL_FS_RE.sub(_fs_sub, txt)
    txt = CSS_DECL_SW_RE.sub(_sw_sub, txt)
    return txt


def _try_inline_svg_asset(
    asset_path: Path,
    cx: float,
    cy: float,
    size: float,
    asset_id: str,
    seq: int,
    style_cfg: dict[str, Any],
    color_remap: dict[str, str],
) -> str | None:
    """安全复用外部纯文本 SVG 素材（剥离 script/外链，清洗为锁定色板/描边后内联）。"""
    if not asset_path.is_file() or asset_path.suffix.lower() != ".svg":
        return None
    try:
        raw, _ = read_text_safe(asset_path)
        root = ET.fromstring(raw)
        vb = root.attrib.get("viewBox") or root.attrib.get("viewbox")
        if vb:
            parts = [float(x) for x in NUM_RE.findall(vb)]
        else:
            aw = float(NUM_RE.search(root.attrib.get("width", "24")).group(0)) if NUM_RE.search(root.attrib.get("width", "")) else 24.0
            ah = float(NUM_RE.search(root.attrib.get("height", "24")).group(0)) if NUM_RE.search(root.attrib.get("height", "")) else 24.0
            parts = [0.0, 0.0, aw, ah]
        if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
            parts = [0.0, 0.0, 24.0, 24.0]

        palette = style_cfg["palette"]
        typo = style_cfg["typography"]
        font_stack = typo["font_stack"]
        allowed_fs = sorted({round(float(v), 2) for v in typo["font_sizes"].values()})
        min_fs = float(typo.get("min_font_size", 9))
        allowed_sw = sorted({round(float(v), 2) for v in style_cfg["strokes"].values()})
        allowed_rx = sorted({round(float(v), 2) for v in style_cfg["corner_radius"].values()})
        accent_hex = normalize_color(palette.get("accent")) or "#d55e00"

        # 预先补充该素材中的全部颜色到映射表
        local_colors = [normalize_color(m) for m in CSS_COLOR_RE.findall(raw)]
        local_colors_clean = [c for c in local_colors if c]
        if local_colors_clean:
            for k, v in build_series_color_remap(local_colors_clean, palette).items():
                color_remap.setdefault(k, v)

        inner_parts: list[str] = []
        has_primitive = False
        for child in root:
            ctag = _strip_ns(child.tag).lower()
            if ctag in ("script", "foreignobject", "metadata", "title", "desc"):
                continue
            if ctag == "image":
                href = child.attrib.get("href") or child.attrib.get(f"{{{XLINK_NS}}}href") or ""
                if not href.startswith("data:image/"):
                    continue
            if ctag == "style" and child.text:
                child.text = _normalize_css_block(child.text, color_remap, palette, font_stack, allowed_fs, min_fs, allowed_sw)
            for node in child.iter():
                ntag = _strip_ns(node.tag).lower()
                if ntag in SHAPE_TAGS:
                    has_primitive = True
                if ntag in ("script", "foreignobject", "metadata"):
                    continue
                _normalize_element_style(node, color_remap, palette, font_stack, allowed_fs, min_fs, allowed_sw, allowed_rx, accent_hex, is_asset_icon=True)
            inner_parts.append(_serialize_clean_svg_element(child))

        if not inner_parts or not has_primitive:
            return None
        # 等视觉重量面积归一化（目标视觉面积 ≈ (size*0.76)^2，同时不超出 size*1.08 包围盒）
        target_area = (size * 0.76) ** 2
        scale, rw, rh = compute_visual_weight_scale(parts[2], parts[3], target_area=target_area, max_dim=size * 1.08, fill_factor=0.68)
        tx = cx - (parts[0] + parts[2] / 2.0) * scale
        ty = cy - (parts[1] + parts[3] / 2.0) * scale
        safe_aid = _safe_id(asset_id)
        return (
            f'<g id="asset_{safe_aid}_{seq}" data-asset-id="{escape(asset_id)}" data-asset-embedded="svg" '
            f'data-render-w="{rw:.2f}" data-render-h="{rh:.2f}" '
            f'transform="translate({tx:.1f},{ty:.1f}) scale({scale:.4f})">{"".join(inner_parts)}</g>'
        )
    except Exception:  # noqa: BLE001
        return None


def _raster_mime(path: Path) -> str:
    ext = path.suffix.lower()
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
    }.get(ext, "image/png")


def _try_inline_raster_asset(asset_path: Path, cx: float, cy: float, size: float, asset_id: str, seq: int) -> str | None:
    """将 PNG/JPG/WebP 素材以等视觉重量面积归一化后的 data URI 内联为 SVG <image>（拒绝超大文件 > 5MB）。"""
    if not asset_path.is_file() or asset_path.suffix.lower() not in RASTER_EMBED_EXTENSIONS:
        return None
    try:
        if asset_path.stat().st_size > 5 * 1024 * 1024:
            return None
        src_w = src_h = size
        if asset_path.suffix.lower() == ".png":
            try:
                hdr = inspect_png_header(asset_path)
                if hdr.get("width") and hdr.get("height"):
                    src_w, src_h = float(hdr["width"]), float(hdr["height"])
            except Exception:  # noqa: BLE001
                pass
        _, rw, rh = compute_visual_weight_scale(src_w, src_h, target_area=(size * 0.76) ** 2, max_dim=size * 1.08, fill_factor=0.80)
        b64 = base64.b64encode(asset_path.read_bytes()).decode("ascii")
        mime = _raster_mime(asset_path)
        x = cx - rw / 2.0
        y = cy - rh / 2.0
        safe_aid = _safe_id(asset_id)
        return (
            f'<image id="asset_{safe_aid}_{seq}" data-asset-id="{escape(asset_id)}" '
            f'data-asset-embedded="raster_data_uri" x="{x:.1f}" y="{y:.1f}" '
            f'width="{rw:.1f}" height="{rh:.1f}" preserveAspectRatio="xMidYMid meet" '
            f'href="data:{mime};base64,{b64}"/>'
        )
    except Exception:  # noqa: BLE001
        return None


def _embed_asset_markup(
    ainfo: dict[str, Any],
    asset_id: str,
    input_dir: Path | None,
    cx: float,
    cy: float,
    icon_r: float,
    node_stroke: str,
    strokes: dict[str, Any],
    pal: dict[str, str],
    style_cfg: dict[str, Any],
    color_remap: dict[str, str],
    inline_assets: bool,
    seq: int,
    warnings: list[str] | None = None,
) -> str:
    icon_shape = str(ainfo.get("icon_shape") or "rounded_rect")
    rel_p = str(ainfo.get("path") or "").strip()
    if inline_assets and input_dir and rel_p:
        full_p = input_dir / rel_p
        if full_p.is_file():
            if full_p.suffix.lower() == ".svg":
                inlined = _try_inline_svg_asset(full_p, cx, cy, icon_r * 2.0, asset_id, seq, style_cfg, color_remap)
                if inlined:
                    return inlined
            elif full_p.suffix.lower() in RASTER_EMBED_EXTENSIONS:
                inlined_r = _try_inline_raster_asset(full_p, cx, cy, icon_r * 2.0, asset_id, seq)
                if inlined_r:
                    return inlined_r
        if warnings is not None:
            warnings.append(f"素材文件缺失或不可内联，已诚实回退统一符号: asset_id={asset_id} path={rel_p}")
        return (
            f'<g id="asset_{_safe_id(asset_id)}_missing_{seq}" data-asset-id="{escape(asset_id)}" '
            f'data-asset-embedded="fallback_missing">'
            f'{_icon_svg(icon_shape, cx, cy, icon_r, node_stroke, strokes["icon"], pal["surface"])}</g>'
        )
    return _icon_svg(icon_shape, cx, cy, icon_r, node_stroke, strokes["icon"], pal["surface"])


def _compute_node_layout(fig: dict[str, Any], style_cfg: dict[str, Any]) -> dict[str, dict[str, float]]:
    nodes = fig.get("nodes", [])
    if not nodes:
        return {}
    w = float(fig.get("width", style_cfg["canvas_rules"]["default_width"]))
    h = float(fig.get("height", style_cfg["canvas_rules"]["default_height"]))
    margin = float(style_cfg["canvas_rules"]["margin"])
    font_node = float(style_cfg["typography"]["font_sizes"]["node_label"])
    flow = str(fig.get("flow_direction", "LR")).upper()
    header_h = 84.0
    legend_h = 74.0

    # 按 layer 分组；未指定 layer 时按序排布
    layers: dict[int, list[dict[str, Any]]] = {}
    has_explicit_layer = any(n.get("layer") is not None for n in nodes)
    for idx, n in enumerate(nodes):
        lv = int(n["layer"]) if (has_explicit_layer and n.get("layer") is not None) else idx
        layers.setdefault(lv, []).append(n)
    sorted_levels = sorted(layers.keys())
    num_levels = max(1, len(sorted_levels))

    # 统一节点最小宽度，容纳文字 + 图标
    max_text_w = max(
        (
            max(
                _display_text_width(str(n.get("label", "")), font_node),
                _display_text_width(str(n.get("sublabel", "")), font_node - 2),
            )
            for n in nodes
        ),
        default=80.0,
    )
    area_w = w - 2 * margin
    area_h = h - header_h - legend_h - margin

    positions: dict[str, dict[str, float]] = {}
    if flow == "TB":
        max_per_row = max(len(layers[lv]) for lv in sorted_levels)
        box_w = min(max(168.0, max_text_w + 68.0), (area_w - 24.0 * max(0, max_per_row - 1)) / max(1, max_per_row))
        box_h = min(92.0, max(72.0, (area_h - 32.0 * max(0, num_levels - 1)) / num_levels))
        step_y = area_h / num_levels
        for row_i, lv in enumerate(sorted_levels):
            row = layers[lv]
            cy = header_h + step_y * (row_i + 0.5)
            total_w = len(row) * box_w + max(0, len(row) - 1) * 24.0
            start_x = margin + (area_w - total_w) / 2.0
            for col_i, n in enumerate(row):
                nx = float(n["x"]) if n.get("x") is not None else start_x + col_i * (box_w + 24.0)
                ny = float(n["y"]) if n.get("y") is not None else cy - box_h / 2.0
                positions[n["id"]] = {"x": nx, "y": ny, "w": box_w, "h": box_h}
    else:
        max_per_col = max(len(layers[lv]) for lv in sorted_levels)
        gap_x = max(28.0, float(style_cfg["canvas_rules"].get("min_node_gap", 36)))
        raw_box_w = (area_w - gap_x * max(0, num_levels - 1)) / num_levels
        box_w = min(max(146.0, min(max_text_w + 68.0, raw_box_w)), max(120.0, raw_box_w))
        box_h = min(110.0, max(78.0, (area_h - 24.0 * max(0, max_per_col - 1)) / max(1, max_per_col)))
        total_w = num_levels * box_w + max(0, num_levels - 1) * gap_x
        start_x = margin + (area_w - total_w) / 2.0
        for col_i, lv in enumerate(sorted_levels):
            col = layers[lv]
            total_h = len(col) * box_h + max(0, len(col) - 1) * 24.0
            start_y = header_h + (area_h - total_h) / 2.0
            for row_i, n in enumerate(col):
                nx = float(n["x"]) if n.get("x") is not None else start_x + col_i * (box_w + gap_x)
                ny = float(n["y"]) if n.get("y") is not None else start_y + row_i * (box_h + 24.0)
                positions[n["id"]] = {"x": nx, "y": ny, "w": box_w, "h": box_h}
    # 8px/10px 网格吸附对齐
    grid_unit = float(style_cfg["canvas_rules"].get("grid_unit", 8))
    for nid, p in positions.items():
        if not any(n.get("id") == nid and (n.get("x") is not None or n.get("y") is not None) for n in nodes):
            p["x"] = max(margin, min(w - margin - p["w"], align_to_grid(p["x"], grid_unit)))
            p["y"] = max(header_h, min(h - legend_h - margin - p["h"], align_to_grid(p["y"], grid_unit)))
    return positions


def render_figure_svg(
    fig: dict[str, Any],
    style_cfg: dict[str, Any],
    asset_mapping: dict[str, Any],
    input_dir: Path | None = None,
    use_inline_svg_assets: bool = True,
    warnings_out: list[str] | None = None,
) -> str:
    pal = style_cfg["palette"]
    typo = style_cfg["typography"]
    fs = typo["font_sizes"]
    strokes = style_cfg["strokes"]
    radius = style_cfg["corner_radius"]
    arrow = style_cfg["arrow"]
    margin = float(style_cfg["canvas_rules"]["margin"])
    font_stack = typo["font_stack"]
    color_remap = dict(style_cfg.get("source_color_remap") or {})

    w = int(fig.get("width", style_cfg["canvas_rules"]["default_width"]))
    h = int(fig.get("height", style_cfg["canvas_rules"]["default_height"]))
    orient = str(fig.get("orientation", "landscape"))
    flow = str(fig.get("flow_direction", "LR")).upper()
    rules_hash = style_cfg["rules_sha256"]
    op_mode = asset_mapping.get("operation_mode", "init")
    assets = asset_mapping.get("assets", {})

    positions = _compute_node_layout(fig, style_cfg)

    parts: list[str] = [
        f'<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'data-figure-id="{escape(fig["figure_id"])}" '
            f'data-orientation="{escape(orient)}" '
            f'data-rules-sha256="{escape(rules_hash)}" '
            f'data-operation-mode="{escape(op_mode)}" '
            f'data-rewrite-mode="synthesized">'
        ),
        "<defs>",
        (
            f'<marker id="arrow-edge" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="{arrow["size"]}" markerHeight="{arrow["head_width"]}" orient="auto-start-reverse">'
            f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{pal["edge"]}"/></marker>'
        ),
        (
            f'<marker id="arrow-accent" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="{arrow["size"]}" markerHeight="{arrow["head_width"]}" orient="auto-start-reverse">'
            f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{pal["accent"]}"/></marker>'
        ),
        "</defs>",
        # 画布背景与统一边框
        f'<rect x="0" y="0" width="{w}" height="{h}" fill="{pal["background"]}"/>',
        (
            f'<rect x="{margin / 2:.1f}" y="{margin / 2:.1f}" width="{w - margin:.1f}" height="{h - margin:.1f}" '
            f'rx="{radius["panel"]}" fill="{pal["surface"]}" stroke="{pal["border"]}" stroke-width="{strokes["frame"]}"/>'
        ),
        # 标题区
        (
            f'<text x="{margin:.1f}" y="{margin + 8:.1f}" font-family="{escape(font_stack)}" '
            f'font-size="{fs["title"]}" font-weight="{typo.get("font_weight_title", "bold")}" fill="{pal["text_primary"]}">'
            f'{escape(fig.get("title", fig["figure_id"]))}</text>'
        ),
        (
            f'<text x="{margin:.1f}" y="{margin + 28:.1f}" font-family="{escape(font_stack)}" '
            f'font-size="{fs["subtitle"]}" fill="{pal["text_secondary"]}">'
            f'{escape(fig.get("subtitle") or f"Figure {fig["figure_id"]} | Orientation: {orient} | Rules: {rules_hash[:8]}")}</text>'
        ),
        (
            f'<line x1="{margin:.1f}" y1="{margin + 38:.1f}" x2="{w - margin:.1f}" y2="{margin + 38:.1f}" '
            f'stroke="{pal["border"]}" stroke-width="{strokes["divider"]}"/>'
        ),
    ]

    # 连线层（绘制在节点下方，边标签胶囊经 AABB 碰撞避让避免压节点/互压）
    grid_unit = float(style_cfg["canvas_rules"].get("grid_unit", 8))
    collision_boxes: list[dict[str, Any]] = [
        {"id": nid, "kind": "node", "x": p["x"], "y": p["y"], "w": p["w"], "h": p["h"], "fixed": True}
        for nid, p in positions.items()
    ]
    edge_label_entries: list[tuple[str, float, float, int]] = []
    for edge in fig.get("edges", []):
        src = positions.get(edge.get("from", ""))
        dst = positions.get(edge.get("to", ""))
        if not src or not dst:
            continue
        is_accent = edge.get("role") == "accent"
        stroke_col = pal["accent"] if is_accent else pal["edge"]
        stroke_w = strokes["accent_edge"] if is_accent else strokes["edge"]
        marker = "url(#arrow-accent)" if is_accent else "url(#arrow-edge)"
        dash = ' stroke-dasharray="6,4"' if edge.get("style") == "dashed" else ""

        if flow == "TB":
            x1, y1 = src["x"] + src["w"] / 2.0, src["y"] + src["h"]
            x2, y2 = dst["x"] + dst["w"] / 2.0, dst["y"]
            mid_y = (y1 + y2) / 2.0
            d = f"M {x1:.1f} {y1:.1f} C {x1:.1f} {mid_y:.1f}, {x2:.1f} {mid_y:.1f}, {x2:.1f} {y2:.1f}"
            lx, ly = (x1 + x2) / 2.0, mid_y
        else:
            x1, y1 = src["x"] + src["w"], src["y"] + src["h"] / 2.0
            x2, y2 = dst["x"], dst["y"] + dst["h"] / 2.0
            mid_x = (x1 + x2) / 2.0
            d = f"M {x1:.1f} {y1:.1f} C {mid_x:.1f} {y1:.1f}, {mid_x:.1f} {y2:.1f}, {x2:.1f} {y2:.1f}"
            lx, ly = mid_x, (y1 + y2) / 2.0

        parts.append(
            f'<path d="{d}" fill="none" stroke="{stroke_col}" stroke-width="{stroke_w}"{dash} '
            f'marker-end="{marker}" data-edge-id="{escape(edge["id"])}" '
            f'data-from="{escape(edge.get("from", ""))}" data-to="{escape(edge.get("to", ""))}" '
            f'data-label="{escape(edge.get("label", ""))}"/>'
        )
        elabel = str(edge.get("label") or "").strip()
        if elabel:
            pill_w = max(36.0, _display_text_width(elabel, fs["edge_label"]) + 12.0)
            box_idx = len(collision_boxes)
            collision_boxes.append(
                {
                    "id": f"elbl_{edge['id']}",
                    "kind": "edge_label",
                    "x": lx - pill_w / 2.0,
                    "y": ly - 10.0,
                    "w": pill_w,
                    "h": 20.0,
                    "fixed": False,
                }
            )
            edge_label_entries.append((elabel, pill_w, 20.0, box_idx))

    if edge_label_entries:
        resolved = resolve_aabb_collisions(
            collision_boxes,
            bounds=(margin, 82.0, w - margin, h - margin - 64.0),
            grid_unit=max(2.0, grid_unit * 0.5),
            padding=4.0,
        )
        for elabel, pill_w, pill_h, b_idx in edge_label_entries:
            rb = resolved[b_idx]
            parts.append(
                f'<rect x="{rb["x"]:.1f}" y="{rb["y"]:.1f}" width="{pill_w:.1f}" height="{pill_h:.0f}" '
                f'rx="{radius["badge"]}" fill="{pal["background"]}" stroke="{pal["border"]}" stroke-width="{strokes["divider"]}"/>'
            )
            parts.append(
                f'<text x="{rb["x"] + pill_w / 2.0:.1f}" y="{rb["y"] + 14.0:.1f}" text-anchor="middle" font-family="{escape(font_stack)}" '
                f'font-size="{fs["edge_label"]}" fill="{pal["text_secondary"]}">{escape(elabel)}</text>'
            )

    # 节点层
    used_legend_items: dict[str, tuple[str, str, str]] = {}
    embed_seq = 0
    for node in fig.get("nodes", []):
        pos = positions.get(node["id"])
        if not pos:
            continue
        aid = str(node.get("asset_id") or "")
        ainfo = assets.get(aid, {})
        role = str(ainfo.get("color_role") or node.get("role") or "primary")
        node_stroke = pal.get(role, pal["primary"])
        icon_shape = str(ainfo.get("icon_shape") or "rounded_rect")
        icon_cx = pos["x"] + 26.0
        icon_cy = pos["y"] + pos["h"] / 2.0
        icon_r = min(15.0, pos["h"] * 0.22)

        parts.append(
            f'<g data-node-id="{escape(node["id"])}" data-asset-id="{escape(aid)}" '
            f'data-label="{escape(str(node.get("label", "")))}" data-unit="{escape(str(node.get("unit", "")))}">'
        )
        parts.append(
            f'<rect x="{pos["x"]:.1f}" y="{pos["y"]:.1f}" width="{pos["w"]:.1f}" height="{pos["h"]:.1f}" '
            f'rx="{radius["node"]}" fill="{pal["background"]}" stroke="{node_stroke}" stroke-width="{strokes["node"]}"/>'
        )
        # 左侧统一色条标识角色
        parts.append(
            f'<rect x="{pos["x"]:.1f}" y="{pos["y"]:.1f}" width="6" height="{pos["h"]:.1f}" '
            f'rx="{radius["badge"]}" fill="{node_stroke}"/>'
        )

        # 默认开启真实素材内联/嵌入（SVG 清洗重着色，位图等比 data URI；无文件纯符号画矢量图标；缺失文件诚实标记）
        embed_seq += 1
        parts.append(
            _embed_asset_markup(
                ainfo=ainfo,
                asset_id=aid,
                input_dir=input_dir,
                cx=icon_cx,
                cy=icon_cy,
                icon_r=icon_r,
                node_stroke=node_stroke,
                strokes=strokes,
                pal=pal,
                style_cfg=style_cfg,
                color_remap=color_remap,
                inline_assets=use_inline_svg_assets,
                seq=embed_seq,
                warnings=warnings_out,
            )
        )

        text_x = pos["x"] + 50.0
        label_str = str(node.get("label", ""))
        sub_str = str(node.get("sublabel") or "")
        unit_str = str(node.get("unit") or "")
        if unit_str and unit_str not in label_str and unit_str not in sub_str:
            sub_str = f"{sub_str} ({unit_str})".strip() if sub_str else f"单位: {unit_str}"

        label_y = pos["y"] + pos["h"] / 2.0 - (6.0 if sub_str else -4.0)
        parts.append(
            f'<text x="{text_x:.1f}" y="{label_y:.1f}" font-family="{escape(font_stack)}" '
            f'font-size="{fs["node_label"]}" font-weight="{typo.get("font_weight_title", "bold")}" '
            f'fill="{pal["text_primary"]}">{escape(label_str)}</text>'
        )
        if sub_str:
            parts.append(
                f'<text x="{text_x:.1f}" y="{label_y + 18.0:.1f}" font-family="{escape(font_stack)}" '
                f'font-size="{fs["node_sublabel"]}" fill="{pal["text_secondary"]}">{escape(sub_str)}</text>'
            )
        parts.append("</g>")

        legend_key = aid or role
        if legend_key not in used_legend_items:
            used_legend_items[legend_key] = (
                str(ainfo.get("name") or role),
                icon_shape,
                node_stroke,
            )

    # 底部统一图例条（保证全系列一致位置与视觉编码）
    legend_y = h - margin - 26.0
    parts.append(
        f'<line x1="{margin:.1f}" y1="{legend_y - 16:.1f}" x2="{w - margin:.1f}" y2="{legend_y - 16:.1f}" '
        f'stroke="{pal["border"]}" stroke-width="{strokes["divider"]}"/>'
    )
    parts.append(
        f'<text x="{margin:.1f}" y="{legend_y + 4:.1f}" font-family="{escape(font_stack)}" '
        f'font-size="{fs["legend"]}" font-weight="bold" fill="{pal["text_secondary"]}">素材图例:</text>'
    )
    cur_x = margin + 72.0
    for key in sorted(used_legend_items.keys()):
        lname, lshape, lcol = used_legend_items[key]
        parts.append(_icon_svg(lshape, cur_x + 8, legend_y, 7.5, lcol, strokes["icon"], pal["surface"]))
        parts.append(
            f'<text x="{cur_x + 22:.1f}" y="{legend_y + 4:.1f}" font-family="{escape(font_stack)}" '
            f'font-size="{fs["legend"]}" fill="{pal["text_primary"]}">{escape(lname)}</text>'
        )
        cur_x += _display_text_width(lname, fs["legend"]) + 46.0
        if cur_x > w - margin - 160:
            break

    # 右下角规则指纹（保证可追溯）
    parts.append(
        f'<text x="{w - margin:.1f}" y="{legend_y + 4:.1f}" text-anchor="end" font-family="{escape(font_stack)}" '
        f'font-size="{fs["annotation"]}" fill="{pal["neutral"]}">'
        f'style={rules_hash[:10]} | mode={escape(op_mode)}</text>'
    )
    parts.append("</svg>\n")
    return "\n".join(parts)


def normalize_existing_svg(
    source_svg_path: Path,
    source_rel: str,
    fig: dict[str, Any],
    style_cfg: dict[str, Any],
    asset_mapping: dict[str, Any],
    input_dir: Path | None = None,
    inline_assets: bool = True,
    warnings_out: list[str] | None = None,
) -> str:
    """直接归一化重写既有 SVG 图稿：统一配色/字体/字号阶梯/描边/圆角/箭头/画布边距，并真实内联素材，零篡改原 <text> 与节点数。"""
    src_metrics = parse_svg_metrics(source_svg_path)
    raw, _ = read_text_safe(source_svg_path)
    root = ET.fromstring(raw)

    pal = style_cfg["palette"]
    typo = style_cfg["typography"]
    fs = typo["font_sizes"]
    strokes = style_cfg["strokes"]
    radius = style_cfg["corner_radius"]
    arrow = style_cfg["arrow"]
    margin = float(style_cfg["canvas_rules"]["margin"])
    font_stack = typo["font_stack"]
    allowed_fs = sorted({round(float(v), 2) for v in fs.values()})
    min_fs = float(typo.get("min_font_size", 9))
    allowed_sw = sorted({round(float(v), 2) for v in strokes.values()})
    allowed_rx = sorted({round(float(v), 2) for v in radius.values()})
    accent_hex = normalize_color(pal.get("accent")) or "#d55e00"

    # 全局确定性颜色映射表（合并当前图稿颜色）
    color_remap = dict(style_cfg.get("source_color_remap") or {})
    if src_metrics.get("colors"):
        for k, v in build_series_color_remap(src_metrics["colors"], pal).items():
            color_remap.setdefault(k, v)

    # 解析原画布几何，保持原图朝向（严禁翻转横纵方向）
    vb = src_metrics.get("viewBox")
    if vb and vb[2] > 0 and vb[3] > 0:
        vx0, vy0, vw, vh = vb
    else:
        vx0, vy0 = 0.0, 0.0
        vw = float(src_metrics.get("width") or fig.get("width") or 1200.0)
        vh = float(src_metrics.get("height") or fig.get("height") or 680.0)

    orient = str(src_metrics.get("orientation") or fig.get("orientation") or "landscape")
    if orient == "unknown":
        orient = "landscape"

    # 目标画布尺寸与边距留白（若需要内联底部素材条，则预留 58px 高度）
    assets = asset_mapping.get("assets", {})
    req_asset_ids: list[str] = []
    for aid in (fig.get("required_assets") or []):
        if aid and aid not in req_asset_ids:
            req_asset_ids.append(str(aid))
    for n in (fig.get("nodes") or []):
        aid = str(n.get("asset_id") or "")
        if aid and aid not in req_asset_ids:
            req_asset_ids.append(aid)
    for aid in sorted((src_metrics.get("assets_used") or {}).keys()):
        if aid not in req_asset_ids:
            req_asset_ids.append(aid)

    strip_needed = bool(inline_assets and any(assets.get(aid, {}).get("path") for aid in req_asset_ids))
    strip_h = 56.0 if strip_needed else 0.0
    out_w = int(round(max(vw + margin * 2.0, float(fig.get("width") or vw))))
    out_h = int(round(max(vh + margin * 2.0 + strip_h, float(fig.get("height") or vh))))
    # 确保未翻转原朝向
    if orient == "landscape" and out_w < out_h:
        out_w = int(round(out_h * (vw / max(1.0, vh))))
    elif orient == "portrait" and out_h < out_w:
        out_h = int(round(out_w * (vh / max(1.0, vw))))

    inner_w = max(1.0, out_w - margin * 2.0)
    inner_h = max(1.0, out_h - margin * 2.0 - strip_h - 18.0)
    scale = min(inner_w / max(1.0, vw), inner_h / max(1.0, vh))
    tx = margin + (inner_w - vw * scale) / 2.0 - vx0 * scale
    ty = margin + (inner_h - vh * scale) / 2.0 - vy0 * scale

    # 递归重写子节点：保留原始 <text>、data-node-id、data-edge-id、data-asset-id
    kept_defs_children: list[str] = []
    body_parts: list[str] = []
    embedded_done: set[str] = set()
    embed_seq = 0

    def _process_tree(elem: ET.Element, in_defs: bool = False) -> None:
        nonlocal embed_seq
        tag = _strip_ns(elem.tag).lower()
        if tag in ("script", "foreignobject", "metadata"):
            return
        if tag == "marker":
            return  # 旧箭头统一替换为标准 arrow-edge / arrow-accent
        if tag == "style" and elem.text:
            elem.text = _normalize_css_block(elem.text, color_remap, pal, font_stack, allowed_fs, min_fs, allowed_sw)
            if in_defs:
                kept_defs_children.append(_serialize_clean_svg_element(elem))
            else:
                body_parts.append(_serialize_clean_svg_element(elem))
            return
        if tag == "defs":
            for dc in elem:
                _process_tree(dc, in_defs=True)
            return

        for node in elem.iter():
            ntag = _strip_ns(node.tag).lower()
            if ntag in ("script", "foreignobject", "metadata", "marker"):
                continue
            if ntag == "style" and node.text:
                node.text = _normalize_css_block(node.text, color_remap, pal, font_stack, allowed_fs, min_fs, allowed_sw)
                continue
            _normalize_element_style(node, color_remap, pal, font_stack, allowed_fs, min_fs, allowed_sw, allowed_rx, accent_hex)

            # 内联局部 <image href="relative.png">
            if ntag == "image" and inline_assets and input_dir:
                href = node.attrib.get("href") or node.attrib.get(f"{{{XLINK_NS}}}href") or ""
                if href and not href.startswith("data:image/") and not href.startswith(("http://", "https://")):
                    cand = (source_svg_path.parent / href) if not (input_dir / href).is_file() else (input_dir / href)
                    if cand.is_file() and cand.suffix.lower() in RASTER_EMBED_EXTENSIONS and cand.stat().st_size <= 5 * 1024 * 1024:
                        b64 = base64.b64encode(cand.read_bytes()).decode("ascii")
                        node.set("href", f"data:{_raster_mime(cand)};base64,{b64}")
                        node.set("data-asset-embedded", "raster_data_uri")
                        if f"{{{XLINK_NS}}}href" in node.attrib:
                            del node.attrib[f"{{{XLINK_NS}}}href"]
                        if node.attrib.get("data-asset-id"):
                            embedded_done.add(node.attrib["data-asset-id"])

            # 若现有节点组带 data-asset-id 且本地素材存在，内联到节点内（放在左下/左上小角标位置不覆盖文字）
            aid = node.attrib.get("data-asset-id", "")
            if inline_assets and ntag == "g" and aid and aid in assets and assets[aid].get("path") and not node.attrib.get("data-asset-embedded"):
                # 仅在没有子元素已标记 embedded 时追加
                has_emb = any(sub.attrib.get("data-asset-embedded") for sub in node.iter())
                if not has_emb:
                    rect_el = next((sub for sub in node if _strip_ns(sub.tag).lower() == "rect"), None)
                    if rect_el is not None:
                        rx0 = float(NUM_RE.search(rect_el.attrib.get("x", "0")).group(0)) if NUM_RE.search(rect_el.attrib.get("x", "")) else 0.0
                        ry0 = float(NUM_RE.search(rect_el.attrib.get("y", "0")).group(0)) if NUM_RE.search(rect_el.attrib.get("y", "")) else 0.0
                        embed_seq += 1
                        markup = _embed_asset_markup(
                            ainfo=assets[aid],
                            asset_id=aid,
                            input_dir=input_dir,
                            cx=rx0 + 18.0,
                            cy=ry0 + 18.0,
                            icon_r=11.0,
                            node_stroke=pal.get(str(assets[aid].get("color_role") or "primary"), pal["primary"]),
                            strokes=strokes,
                            pal=pal,
                            style_cfg=style_cfg,
                            color_remap=color_remap,
                            inline_assets=True,
                            seq=embed_seq,
                            warnings=warnings_out,
                        )
                        try:
                            emb_el = ET.fromstring(markup)
                            node.append(emb_el)
                            embedded_done.add(aid)
                        except ET.ParseError:
                            pass

        if in_defs:
            kept_defs_children.append(_serialize_clean_svg_element(elem))
        else:
            body_parts.append(_serialize_clean_svg_element(elem))

    for ch in root:
        _process_tree(ch, in_defs=False)

    # 补充尚未内联到节点组中的真实指定素材（放在底部 forge 附加素材条，不篡改 content_shape_count 与节点数）
    remaining_assets = [
        aid for aid in req_asset_ids
        if aid not in embedded_done and aid in assets and str(assets[aid].get("path") or "").strip()
    ]
    asset_strip_parts: list[str] = []
    if inline_assets and remaining_assets:
        sy = out_h - margin - 26.0
        asset_strip_parts.append('<g id="normalized-asset-strip" data-forge-added="true">')
        asset_strip_parts.append(
            f'<line x1="{margin:.1f}" y1="{sy - 18:.1f}" x2="{out_w - margin:.1f}" y2="{sy - 18:.1f}" '
            f'stroke="{pal["border"]}" stroke-width="{strokes["divider"]}"/>'
        )
        asset_strip_parts.append(
            f'<text x="{margin:.1f}" y="{sy + 4:.1f}" font-family="{escape(font_stack)}" '
            f'font-size="{fs["legend"]}" font-weight="bold" fill="{pal["text_secondary"]}">复用素材:</text>'
        )
        cx_cur = margin + 78.0
        for aid in remaining_assets:
            ainfo = assets[aid]
            role = str(ainfo.get("color_role") or "primary")
            ncol = pal.get(role, pal["primary"])
            embed_seq += 1
            asset_strip_parts.append(
                _embed_asset_markup(
                    ainfo=ainfo,
                    asset_id=aid,
                    input_dir=input_dir,
                    cx=cx_cur + 10.0,
                    cy=sy,
                    icon_r=9.0,
                    node_stroke=ncol,
                    strokes=strokes,
                    pal=pal,
                    style_cfg=style_cfg,
                    color_remap=color_remap,
                    inline_assets=True,
                    seq=embed_seq,
                    warnings=warnings_out,
                )
            )
            lbl = str(ainfo.get("name") or aid)
            asset_strip_parts.append(
                f'<text x="{cx_cur + 26:.1f}" y="{sy + 4:.1f}" font-family="{escape(font_stack)}" '
                f'font-size="{fs["legend"]}" fill="{pal["text_primary"]}">{escape(lbl)}</text>'
            )
            cx_cur += _display_text_width(lbl, fs["legend"]) + 52.0
            if cx_cur > out_w - margin - 180:
                break
        asset_strip_parts.append("</g>")

    rules_hash = style_cfg["rules_sha256"]
    op_mode = asset_mapping.get("operation_mode", "init")
    out_parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{out_w}" height="{out_h}" viewBox="0 0 {out_w} {out_h}" '
            f'data-figure-id="{escape(fig["figure_id"])}" '
            f'data-orientation="{escape(orient)}" '
            f'data-rules-sha256="{escape(rules_hash)}" '
            f'data-operation-mode="{escape(op_mode)}" '
            f'data-rewrite-mode="normalized_existing_svg" '
            f'data-source-svg="{escape(source_rel)}">'
        ),
        "<defs>",
        (
            f'<marker id="arrow-edge" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="{arrow["size"]}" markerHeight="{arrow["head_width"]}" orient="auto-start-reverse">'
            f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{pal["edge"]}"/></marker>'
        ),
        (
            f'<marker id="arrow-accent" viewBox="0 0 10 10" refX="9" refY="5" '
            f'markerWidth="{arrow["size"]}" markerHeight="{arrow["head_width"]}" orient="auto-start-reverse">'
            f'<path d="M 0 0 L 10 5 L 0 10 z" fill="{pal["accent"]}"/></marker>'
        ),
        *kept_defs_children,
        "</defs>",
        f'<rect data-forge-added="true" x="0" y="0" width="{out_w}" height="{out_h}" fill="{pal["background"]}"/>',
        (
            f'<rect data-forge-added="true" x="{margin / 2:.1f}" y="{margin / 2:.1f}" '
            f'width="{out_w - margin:.1f}" height="{out_h - margin:.1f}" '
            f'rx="{radius["panel"]}" fill="{pal["surface"]}" stroke="{pal["border"]}" stroke-width="{strokes["frame"]}"/>'
        ),
        f'<g id="normalized-content" transform="translate({tx:.2f},{ty:.2f}) scale({scale:.4f})">',
        *body_parts,
        "</g>",
        *asset_strip_parts,
        (
            f'<text data-forge-added="true" x="{out_w - margin:.1f}" y="{out_h - margin / 2 - 8:.1f}" '
            f'text-anchor="end" font-family="{escape(font_stack)}" font-size="{fs["annotation"]}" '
            f'fill="{pal["neutral"]}">style={rules_hash[:10]} | normalized</text>'
        ),
        "</svg>\n",
    ]
    out_svg = "\n".join(out_parts)

    # 重写后零篡改自校验：原始 <text> 科学标签必须完整保留
    out_root = ET.fromstring(out_svg)
    out_all_text = " ".join(
        " ".join("".join(el.itertext()).split())
        for el in out_root.iter()
        if _strip_ns(el.tag).lower() == "text"
    )
    for orig_txt in src_metrics.get("texts", []):
        if orig_txt and orig_txt not in out_all_text:
            raise ValueError(f"归一化重写后原始文本丢失: {source_rel} -> {orig_txt!r}")
    return out_svg


def _export_png_optional(
    svg_path: Path,
    png_path: Path,
    renderers: dict[str, Any],
    dpi: int = 300,
    style_cfg: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    if renderers.get("python_cairosvg"):
        try:
            import cairosvg  # type: ignore

            cairosvg.svg2png(url=str(svg_path), write_to=str(png_path), scale=max(1.0, dpi / 96.0))
            return True, "cairosvg"
        except Exception as exc:  # noqa: BLE001
            return False, f"cairosvg_failed: {exc}"
    if renderers.get("cli_rsvg_convert"):
        try:
            subprocess.run(
                ["rsvg-convert", "-d", str(dpi), "-p", str(dpi), "-o", str(png_path), str(svg_path)],
                check=True,
                capture_output=True,
                timeout=30,
            )
            return True, "rsvg-convert"
        except Exception as exc:  # noqa: BLE001
            return False, f"rsvg_failed: {exc}"
    if renderers.get("cli_inkscape"):
        try:
            subprocess.run(
                ["inkscape", str(svg_path), "--export-type=png", f"--export-filename={png_path}", f"--export-dpi={dpi}"],
                check=True,
                capture_output=True,
                timeout=45,
            )
            return True, "inkscape"
        except Exception as exc:  # noqa: BLE001
            return False, f"inkscape_failed: {exc}"
    if renderers.get("python_matplotlib"):
        return render_svg_to_png_matplotlib(svg_path, png_path, style_cfg=style_cfg)
    return False, "degraded_no_svg_rasterizer"


def audit_raster_images(image_paths: list[Path]) -> dict[str, Any]:
    """审计外部生图模型或预览导出的 PNG 系列图一致性（尺寸/DPI/主色/亮度漂移）。"""
    renderers = detect_renderers()
    has_pil = bool(renderers.get("python_pil"))
    entries: list[dict[str, Any]] = []
    luminances: list[float] = []
    orientations: list[str] = []
    warnings: list[str] = []

    pil_image_mod = None
    if has_pil:
        try:
            from PIL import Image  # type: ignore

            pil_image_mod = Image
        except Exception:  # noqa: BLE001
            has_pil = False

    for p in sorted(image_paths):
        if not p.is_file():
            continue
        item: dict[str, Any] = {"file": p.name}
        try:
            if p.suffix.lower() == ".png":
                hdr = inspect_png_header(p)
                item.update(hdr)
                orientations.append(hdr["orientation"])
                if hdr["dpi_x"] is None:
                    warnings.append(f"{p.name} 未写入 pHYs DPI 元数据。")
            if has_pil and pil_image_mod is not None:
                with pil_image_mod.open(p) as img:
                    rgb = img.convert("RGB")
                    item.setdefault("width", rgb.width)
                    item.setdefault("height", rgb.height)
                    thumb = rgb.copy()
                    thumb.thumbnail((160, 160))
                    pixels = list(thumb.getdata())
                    if pixels:
                        # 量化到 32 阶统计主色
                        q_counts: Counter[tuple[int, int, int]] = Counter(
                            ((r // 32) * 32, (g // 32) * 32, (b // 32) * 32) for r, g, b in pixels
                        )
                        top_colors = [
                            {
                                "hex": f"#{r:02x}{g:02x}{b:02x}",
                                "share": round(cnt / len(pixels), 4),
                            }
                            for (r, g, b), cnt in q_counts.most_common(5)
                        ]
                        lum_vals = [0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b in pixels]
                        mean_lum = sum(lum_vals) / len(lum_vals)
                        var_lum = sum((x - mean_lum) ** 2 for x in lum_vals) / len(lum_vals)
                        tw, th = thumb.size
                        corners = [
                            thumb.getpixel((0, 0)),
                            thumb.getpixel((tw - 1, 0)),
                            thumb.getpixel((0, th - 1)),
                            thumb.getpixel((tw - 1, th - 1)),
                        ]
                        bg_hex = "#{:02x}{:02x}{:02x}".format(
                            int(sum(c[0] for c in corners) / 4),
                            int(sum(c[1] for c in corners) / 4),
                            int(sum(c[2] for c in corners) / 4),
                        )
                        item["dominant_colors"] = top_colors
                        item["background_avg_hex"] = bg_hex
                        item["mean_luminance"] = round(mean_lum, 2)
                        item["luminance_std"] = round(math.sqrt(var_lum), 2)
                        luminances.append(mean_lum)
        except Exception as exc:  # noqa: BLE001
            item["error"] = str(exc)
            warnings.append(f"读取图像失败 ({p.name}): {exc}")
        entries.append(item)

    lum_spread = round(max(luminances) - min(luminances), 2) if len(luminances) >= 2 else 0.0
    if lum_spread > 35.0:
        warnings.append(f"系列位图平均亮度跨度偏大 ({lum_spread} > 35)，建议核查背景/曝光一致性。")

    return {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "sampling_backend": "pillow" if has_pil else "stdlib_header_only",
        "image_count": len(entries),
        "orientations": dict(Counter(orientations)),
        "luminance_spread": lum_spread,
        "warnings": warnings,
        "images": entries,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="渲染统一风格 SVG 系列图并可选导出 PNG / 审计位图一致性")
    parser.add_argument("--inventory", type=Path, help="series_inventory.json")
    parser.add_argument("--style", type=Path, help="style_config.json")
    parser.add_argument("--mapping", type=Path, help="asset_mapping.json")
    parser.add_argument("--out-dir", type=Path, help="输出图稿目录（如 /app/output/figures）")
    parser.add_argument("--manifest", type=Path, default=None, help="可选 render_manifest.json 输出路径")
    parser.add_argument("--input-dir", type=Path, default=None, help="输入目录（用于默认内联素材与归一化读取已有 SVG）")
    parser.add_argument("--inline-svg-assets", action="store_true", help="显式开启真实素材内联（v2 已默认开启，保留兼容）")
    parser.add_argument("--no-inline-assets", action="store_true", help="禁用真实素材内联，仅绘制统一矢量符号")
    parser.add_argument("--target", action="append", default=[], help="仅渲染指定 figure_id")
    parser.add_argument("--try-png", action="store_true", help="若有 cairosvg/rsvg-convert/inkscape/matplotlib 则导出 PNG 预览")
    parser.add_argument("--audit-images", nargs="+", type=Path, default=None, help="对给定 PNG/JPG 位图列表做一致性审计")
    parser.add_argument("--out-audit", type=Path, default=None, help="位图审计 JSON 输出路径")
    args = parser.parse_args()

    if args.audit_images:
        audit = audit_raster_images(args.audit_images)
        if args.out_audit:
            write_json(args.out_audit, audit)
        print(
            f"[render_series_svg] audit images={audit['image_count']} backend={audit['sampling_backend']} "
            f"lum_spread={audit['luminance_spread']} warnings={len(audit['warnings'])}"
        )
        if not (args.inventory and args.style and args.mapping and args.out_dir):
            return 0

    if not (args.inventory and args.style and args.mapping and args.out_dir):
        parser.error("渲染模式必须指定 --inventory、--style、--mapping 和 --out-dir")

    inventory = read_json(args.inventory)
    style_cfg = read_json(args.style)
    asset_mapping = read_json(args.mapping)
    renderers = detect_renderers()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    targets = set(args.target or [])
    inline_assets = not args.no_inline_assets

    rendered: list[dict[str, Any]] = []
    degradations: list[str] = []
    png_paths: list[Path] = []

    for fig in inventory.get("figures", []):
        fid = fig["figure_id"]
        if targets and fid not in targets:
            continue
        svg_name = fig.get("output_filename") or f"{fid}.svg"
        if not svg_name.lower().endswith(".svg"):
            svg_name = f"{Path(svg_name).stem}.svg"
        svg_path = args.out_dir / svg_name
        src_rel = str(fig.get("source_file") or "").strip()
        src_path = (args.input_dir / src_rel) if (args.input_dir and src_rel) else None
        asset_warns: list[str] = []
        rewrite_mode = "synthesized"
        if src_path is not None and src_path.is_file() and src_path.suffix.lower() == ".svg":
            svg_text = normalize_existing_svg(
                src_path,
                src_rel,
                fig,
                style_cfg,
                asset_mapping,
                input_dir=args.input_dir,
                inline_assets=inline_assets,
                warnings_out=asset_warns,
            )
            rewrite_mode = "normalized_existing_svg"
        else:
            svg_text = render_figure_svg(
                fig,
                style_cfg,
                asset_mapping,
                input_dir=args.input_dir,
                use_inline_svg_assets=inline_assets,
                warnings_out=asset_warns,
            )
        degradations.extend(f"{fid}: {w}" for w in asset_warns)
        write_text(svg_path, svg_text)
        rec: dict[str, Any] = {
            "figure_id": fid,
            "svg_file": svg_name,
            "rewrite_mode": rewrite_mode,
            "source_file": src_rel or None,
            "size_bytes": svg_path.stat().st_size,
            "png_file": None,
            "png_backend": None,
        }
        if args.try_png:
            png_path = args.out_dir / f"{Path(svg_name).stem}.png"
            ok, backend = _export_png_optional(
                svg_path,
                png_path,
                renderers,
                dpi=int(style_cfg["canvas_rules"].get("preferred_dpi", 300)),
                style_cfg=style_cfg,
            )
            rec["png_backend"] = backend
            if ok:
                rec["png_file"] = png_path.name
                png_paths.append(png_path)
                if backend.startswith("matplotlib"):
                    degradations.append(f"{fid}: PNG 预览由 matplotlib 兜底渲染 ({backend})，并非原生 cairosvg/rsvg-convert/inkscape 栅格化。")
            else:
                degradations.append(f"{fid}: 未导出 PNG 预览 ({backend})；请在支持 cairosvg/rsvg-convert/inkscape/matplotlib 的环境执行栅格化，或使用生图模型按 prompts_pack.md 生成位图。")
        rendered.append(rec)

    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "case_id": inventory.get("case_id", style_cfg.get("case_id", "unknown-case")),
        "rules_sha256": style_cfg["rules_sha256"],
        "available_renderers": renderers,
        "rendered_count": len(rendered),
        "rendered_figures": rendered,
        "degradations": degradations,
    }
    if png_paths:
        manifest["raster_audit"] = audit_raster_images(png_paths)
        if args.out_audit:
            write_json(args.out_audit, manifest["raster_audit"])

    if args.manifest:
        write_json(args.manifest, manifest)

    print(
        f"[render_series_svg] OK rendered={len(rendered)} png={len(png_paths)} "
        f"degradations={len(degradations)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
