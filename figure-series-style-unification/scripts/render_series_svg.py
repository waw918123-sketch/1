#!/usr/bin/env python3
"""确定性矢量 SVG 系列图合成器（纯标准库），含可选 PNG 预览导出与位图系列一致性审计。"""

from __future__ import annotations

import argparse
import math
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
    detect_renderers,
    inspect_png_header,
    read_json,
    read_text_safe,
    utc_now_iso,
    write_json,
    write_text,
)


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


def _try_inline_svg_asset(asset_path: Path, cx: float, cy: float, size: float) -> str | None:
    """安全复用外部纯文本 SVG 素材（剥离 script/外链并居中缩放）。"""
    if not asset_path.is_file() or asset_path.suffix.lower() != ".svg":
        return None
    try:
        raw, _ = read_text_safe(asset_path)
        root = ET.fromstring(raw)
        vb = root.attrib.get("viewBox") or "0 0 24 24"
        parts = [float(x) for x in vb.replace(",", " ").split()]
        if len(parts) != 4 or parts[2] <= 0 or parts[3] <= 0:
            parts = [0.0, 0.0, 24.0, 24.0]
        scale = min(size / parts[2], size / parts[3])
        tx = cx - (parts[0] + parts[2] / 2.0) * scale
        ty = cy - (parts[1] + parts[3] / 2.0) * scale
        inner_parts: list[str] = []
        for child in root:
            tag = child.tag.split("}", 1)[-1].lower()
            if tag in ("script", "foreignobject", "image"):
                continue
            inner_parts.append(ET.tostring(child, encoding="unicode"))
        if not inner_parts:
            return None
        return f'<g transform="translate({tx:.1f},{ty:.1f}) scale({scale:.4f})">{"".join(inner_parts)}</g>'
    except Exception:  # noqa: BLE001
        return None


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
    return positions


def render_figure_svg(
    fig: dict[str, Any],
    style_cfg: dict[str, Any],
    asset_mapping: dict[str, Any],
    input_dir: Path | None = None,
    use_inline_svg_assets: bool = False,
) -> str:
    pal = style_cfg["palette"]
    typo = style_cfg["typography"]
    fs = typo["font_sizes"]
    strokes = style_cfg["strokes"]
    radius = style_cfg["corner_radius"]
    arrow = style_cfg["arrow"]
    margin = float(style_cfg["canvas_rules"]["margin"])
    font_stack = typo["font_stack"]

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
            f'data-operation-mode="{escape(op_mode)}">'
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

    # 连线层（绘制在节点下方）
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
            parts.append(
                f'<rect x="{lx - pill_w / 2:.1f}" y="{ly - 10:.1f}" width="{pill_w:.1f}" height="20" '
                f'rx="{radius["badge"]}" fill="{pal["background"]}" stroke="{pal["border"]}" stroke-width="{strokes["divider"]}"/>'
            )
            parts.append(
                f'<text x="{lx:.1f}" y="{ly + 4:.1f}" text-anchor="middle" font-family="{escape(font_stack)}" '
                f'font-size="{fs["edge_label"]}" fill="{pal["text_secondary"]}">{escape(elabel)}</text>'
            )

    # 节点层
    used_legend_items: dict[str, tuple[str, str, str]] = {}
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

        # 复用素材 SVG（仅显式开启且安全）或使用统一矢量图标符号
        inlined = None
        if use_inline_svg_assets and input_dir and ainfo.get("path"):
            inlined = _try_inline_svg_asset(input_dir / ainfo["path"], icon_cx, icon_cy, icon_r * 2.0)
        if inlined:
            parts.append(inlined)
        else:
            parts.append(_icon_svg(icon_shape, icon_cx, icon_cy, icon_r, node_stroke, strokes["icon"], pal["surface"]))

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


def _export_png_optional(svg_path: Path, png_path: Path, renderers: dict[str, Any], dpi: int = 300) -> tuple[bool, str]:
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
    parser.add_argument("--input-dir", type=Path, default=None, help="可选输入目录（仅在开启内联 SVG 素材时使用）")
    parser.add_argument("--inline-svg-assets", action="store_true", help="尝试内联复用纯文本 SVG 素材")
    parser.add_argument("--target", action="append", default=[], help="仅渲染指定 figure_id")
    parser.add_argument("--try-png", action="store_true", help="若有 cairosvg/rsvg-convert/inkscape 则尝试导出 PNG 预览")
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
        svg_text = render_figure_svg(
            fig,
            style_cfg,
            asset_mapping,
            input_dir=args.input_dir,
            use_inline_svg_assets=args.inline_svg_assets,
        )
        write_text(svg_path, svg_text)
        rec: dict[str, Any] = {
            "figure_id": fid,
            "svg_file": svg_name,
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
            )
            rec["png_backend"] = backend
            if ok:
                rec["png_file"] = png_path.name
                png_paths.append(png_path)
            else:
                degradations.append(f"{fid}: 未导出 PNG 预览 ({backend})；请在支持 cairosvg/rsvg-convert/inkscape 的环境执行栅格化，或使用生图模型按 prompts_pack.md 生成位图。")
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
