#!/usr/bin/env python3
"""双通道学术 PPTX 构建脚本（v3 统一 Scene IR 瘦身架构）。

通过一份统一的 compose_slide_scene() 中间表示驱动双后端：
1. 原生 python-pptx 后端（优先，支持原生图表/表格/模板占位符与严格 OOXML 顺序）；
2. 纯 Python 3 标准库 OpenXML 兜底（零依赖，支持模板母版/主题/版式继承与图片/三线表）。
排版测算接入 DP 均衡断行与二分字号求解（正文硬下限 >= 11pt）。
"""

from __future__ import annotations

import argparse
import csv
import posixpath
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape, quoteattr

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ppt_common import (
    DEFAULT_EA_FONT,
    DEFAULT_LATIN_FONT,
    detect_cjk_and_latin_fonts,
    detect_tools,
    get_image_size,
    init_result_json,
    line_width_variance,
    read_json_safe,
    solve_font_size_binary,
    utc_now_iso,
    write_json,
)

EMU_PER_PT = 12700
DEFAULT_SLIDE_CX = 12192000  # 960 pt (16:9)
DEFAULT_SLIDE_CY = 6858000   # 540 pt (16:9)
BODY_FONT_FLOOR_PT = 11.0
TABLE_FONT_FLOOR_PT = 10.0

DEFAULT_PALETTE = {
    "primary": "1B365D", "accent": "0E7C7B", "bg": "FFFFFF", "card": "F4F6F9",
    "table_hdr": "EEF2F7", "table_alt": "F8FAFC", "border": "CBD5E1", "rule_soft": "E2E8F0",
    "text": "1F2937", "muted": "4B5563", "warn_bg": "FEF3C7", "warn_fg": "92400E", "cover_sub": "E2E8F0",
}

_RPR_ORDER = {
    "ln": 10, "noFill": 20, "solidFill": 20, "gradFill": 20, "blipFill": 20, "pattFill": 20, "grpFill": 20,
    "effectLst": 30, "effectDag": 30, "highlight": 40, "uLnTx": 50, "uLn": 50, "uFillTx": 60, "uFill": 60,
    "latin": 70, "ea": 80, "cs": 90, "sym": 100, "hlinkClick": 110, "hlinkMouseOver": 120, "rtl": 130, "extLst": 140,
}

REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
CT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
P_NS = "http://schemas.openxmlformats.org/presentationml/2006/main"
A_NS = "http://schemas.openxmlformats.org/drawingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

RT_SLIDE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide"
RT_SLIDE_MASTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster"
RT_SLIDE_LAYOUT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout"
RT_NOTES_MASTER = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster"
RT_NOTES_SLIDE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide"
RT_THEME = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme"
RT_IMAGE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
RT_OFFICE_DOC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
RT_CORE = "http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties"
RT_EXT = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties"
RT_PRES_PROPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps"
RT_VIEW_PROPS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/viewProps"
RT_TABLE_STYLES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/tableStyles"

CT_SLIDE = "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"
CT_NOTES_SLIDE = "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"
CT_NOTES_MASTER = "application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"


def _hex(color: str, fallback: str = "1F2937") -> str:
    c = (color or "").strip().lstrip("#").upper()
    return c if re.match(r"^[0-9A-F]{6}$", c) else fallback


def _pt_to_emu(pt: float) -> int:
    return int(round(pt * EMU_PER_PT))


def _pick_lang_attr(text: str) -> str:
    return "zh-CN" if re.search(r"[\u4e00-\u9fff]", text or "") else "en-US"


def _fit_image_box(img_w: int, img_h: int, bx: float, by: float, bw: float, bh: float) -> tuple[float, float, float, float]:
    if img_w <= 0 or img_h <= 0:
        return bx, by, bw, bh
    sc = min(bw / img_w, bh / img_h)
    nw, nh = img_w * sc, img_h * sc
    return bx + (bw - nw) / 2, by + (bh - nh) / 2, nw, nh


def _resolve_deck_fonts(template_latin: str = "", template_ea: str = "") -> tuple[str, str, str]:
    detected = detect_cjk_and_latin_fonts()
    installed = set(detected.get("installed_families_lower") or [])
    has_probe = detected.get("source") != "default" and bool(installed)
    notes: list[str] = []
    latin, ea = template_latin or detected["latin"], template_ea or detected["ea"]
    if template_latin and has_probe and template_latin.lower() not in installed and detected.get("latin_installed"):
        notes.append(f"latin:{template_latin}->{detected['latin']}")
        latin = detected["latin"]
    if template_ea and has_probe and template_ea.lower() not in installed and detected.get("ea_installed"):
        notes.append(f"ea:{template_ea}->{detected['ea']}")
        ea = detected["ea"]
    sub_note = f"模板字体本机缺失已自动替换以防方块乱码（{', '.join(notes)}）" if notes else ""
    return latin, ea, sub_note


def _build_footer_text(ev0: dict[str, Any], lang: str) -> str:
    parts = [str(ev0.get("source_file", "")), str(ev0.get("section", ""))]
    if ev0.get("page"):
        parts.append(f"p.{ev0['page']}")
    if ev0.get("fig_display"):
        parts.append(str(ev0["fig_display"]))
    txt = ("来源: " if lang == "zh" else "Source: ") + " | ".join(p for p in parts if p)
    return txt if len(txt) <= 105 else txt[:102] + "…"


# ==================== 统一 Scene IR：双通道共用一套布局坐标与 DP 字号求解 ====================

def compose_slide_scene(
    slide_spec: dict[str, Any],
    total_slides: int,
    slide_cx: int,
    slide_cy: int,
    palette: dict[str, str],
    lang: str,
    has_template_bg: bool = False,
    allow_chart: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """生成单页与后端无关的图元列表（rect/textbox/table/picture/chart）与排版指标。"""
    W, H = slide_cx / EMU_PER_PT, slide_cy / EMU_PER_PT
    sx, sy = W / 960.0, H / 540.0
    role = slide_spec.get("role", "result")
    role_label = slide_spec.get("role_label", role.upper())
    title = slide_spec.get("title", "")
    bullets = slide_spec.get("bullets", [])
    visual = slide_spec.get("visual")
    ev0 = (slide_spec.get("evidence_refs") or [{}])[0]
    snum = int(slide_spec.get("slide_number", 1))

    els: list[dict[str, Any]] = []
    meta: dict[str, Any] = {
        "slide_number": snum, "role": role, "title_font_pt": None, "body_font_pt": None,
        "font_shrunk": False, "dp_line_count": 0, "line_width_variance": 0.0,
        "overflow_risk": False, "embedded_image": "", "embedded_chart": False,
    }

    def rect(name: str, x: float, y: float, w: float, h: float, fill: str | None = None, border: str | None = None, border_pt: float = 0.8, rounded: bool = False) -> None:
        els.append({"kind": "rect", "name": name, "x": x, "y": y, "w": w, "h": h, "fill": fill, "border": border, "border_pt": border_pt, "rounded": rounded})

    def tbox(name: str, x: float, y: float, w: float, h: float, paras: list[dict[str, Any]], anchor: str = "t", pad_lr: float = 4, pad_tb: float = 2, fill: str | None = None, border: str | None = None) -> None:
        els.append({"kind": "textbox", "name": name, "x": x, "y": y, "w": w, "h": h, "paras": paras, "anchor": anchor, "pad_lr": pad_lr, "pad_tb": pad_tb, "fill": fill, "border": border})

    if role == "cover":
        if not has_template_bg:
            rect("CoverBg", 0, 0, W, H, fill=palette["primary"])
            t_clr, s_clr = "FFFFFF", palette["cover_sub"]
        else:
            rect("CoverAccentBar", 0, 0, 14 * sx, H, fill=palette["accent"])
            t_clr, s_clr = palette["primary"], palette["muted"]
        rect("CoverTopBar", 60 * sx, 92 * sy, 120 * sx, 5 * sy, fill=palette["accent"])
        tbox("CoverBadge", 60 * sx, 108 * sy, 230 * sx, 28 * sy, [{"align": "ctr", "runs": [{"text": role_label, "size_pt": 11, "bold": True, "color": "FFFFFF"}]}], anchor="ctr", fill=palette["accent"])
        tsz, _, shrunk = solve_font_size_binary(title, 820 * sx, 165 * sy, 30.0, 20.0, 1.22)
        meta["title_font_pt"], meta["font_shrunk"] = tsz, shrunk
        tbox("CoverTitle", 60 * sx, 155 * sy, 820 * sx, 165 * sy, [{"space_after_pt": 6, "line_spacing": 1.22, "runs": [{"text": title, "size_pt": tsz, "bold": True, "color": t_clr}]}])
        if slide_spec.get("subtitle"):
            ssz, _, _ = solve_font_size_binary(str(slide_spec["subtitle"]), 820 * sx, 64 * sy, 16.0, 11.0)
            tbox("CoverAuthors", 60 * sx, 338 * sy, 820 * sx, 60 * sy, [{"runs": [{"text": str(slide_spec["subtitle"]), "size_pt": ssz, "color": s_clr}]}])
        if slide_spec.get("meta_line"):
            tbox("CoverMeta", 60 * sx, 418 * sy, 820 * sx, 34 * sy, [{"runs": [{"text": str(slide_spec["meta_line"]), "size_pt": 12, "color": s_clr}]}], anchor="ctr")
        src_hint = (f"证据溯源：{ev0.get('source_file', '')}  |  全部页级主张与数值映射见 evidence_map.csv" if lang == "zh" else f"Source: {ev0.get('source_file', '')}  |  Full claim-to-source trace in evidence_map.csv")
        tbox("CoverFooter", 60 * sx, H - 52 * sy, 840 * sx, 28 * sy, [{"runs": [{"text": src_hint, "size_pt": 9.5, "color": s_clr}]}], anchor="ctr")
        return els, meta

    if not has_template_bg:
        rect("SlideBg", 0, 0, W, H, fill=palette["bg"])
    rect("TopBar", 0, 0, W, 6 * sy, fill=palette["primary"])
    rect("TopAccent", 0, 0, 190 * sx, 6 * sy, fill=palette["accent"])

    badge_bg = palette["warn_fg"] if role == "limitation" else (palette["primary"] if role in ("conclusion", "qa") else palette["accent"])
    tbox("RoleBadge", 44 * sx, 16 * sy, 134 * sx, 22 * sy, [{"align": "ctr", "runs": [{"text": role_label, "size_pt": 9.5, "bold": True, "color": "FFFFFF"}]}], anchor="ctr", pad_lr=2, pad_tb=1, fill=badge_bg)
    if ev0.get("section"):
        tbox("DeckHeaderTag", 610 * sx, 16 * sy, 306 * sx, 22 * sy, [{"align": "r", "runs": [{"text": str(ev0["section"])[:28], "size_pt": 9.0, "color": palette["muted"]}]}], anchor="ctr")

    tsz, _, t_shrunk = solve_font_size_binary(title, 872 * sx, 56 * sy, 21.5, 14.0, 1.18)
    meta["title_font_pt"], meta["font_shrunk"] = tsz, t_shrunk
    tbox("ActionTitle", 44 * sx, 42 * sy, 872 * sx, 56 * sy, [{"space_after_pt": 0, "line_spacing": 1.16, "runs": [{"text": title, "size_pt": tsz, "bold": True, "color": palette["primary"]}]}])
    rect("TitleDivider", 44 * sx, 102 * sy, 872 * sx, 1.5 * sy, fill=palette["border"])

    kpi_cards = slide_spec.get("kpi_cards") or []
    pipeline_steps = slide_spec.get("pipeline_steps") or []
    table_data = slide_spec.get("table_data")
    chart_data = slide_spec.get("chart_data") if allow_chart else None
    cur_y, max_bottom = 118 * sy, 478 * sy

    if kpi_cards and not table_data:
        kc = kpi_cards[:4]
        gap = 12 * sx
        cw, ch = (872 * sx - gap * (len(kc) - 1)) / len(kc), 68 * sy
        for ki, kcard in enumerate(kc):
            kx = 44 * sx + ki * (cw + gap)
            bar_clr = palette["accent"] if ki % 2 == 0 else palette["primary"]
            rect(f"KpiCard_{ki + 1}", kx, cur_y, cw, ch, fill="FFFFFF", border=palette["border"], rounded=True)
            rect(f"KpiAccent_{ki + 1}", kx, cur_y, 5 * sx, ch, fill=bar_clr)
            kval, klbl = str(kcard.get("value", "")), str(kcard.get("label", ""))
            vsz, _, _ = solve_font_size_binary(kval, cw - 18 * sx, 38 * sy, 21.0, 14.0, 1.1)
            tbox("KpiValue", kx + 12 * sx, cur_y + 8 * sy, cw - 18 * sx, 34 * sy, [{"space_after_pt": 0, "runs": [{"text": kval, "size_pt": vsz, "bold": True, "color": bar_clr}]}], anchor="ctr")
            tbox("KpiLabel", kx + 12 * sx, cur_y + 42 * sy, cw - 18 * sx, 20 * sy, [{"space_after_pt": 0, "runs": [{"text": klbl, "size_pt": 9.5, "bold": True, "color": palette["muted"]}]}], anchor="ctr")
        cur_y += ch + 14 * sy

    if pipeline_steps and not visual and not table_data:
        ps = pipeline_steps[:4]
        arrow_w = 22 * sx
        cw, ch = (872 * sx - arrow_w * (len(ps) - 1)) / len(ps), 96 * sy
        for pi, st in enumerate(ps):
            px = 44 * sx + pi * (cw + arrow_w)
            bar_clr = palette["primary"] if pi % 2 == 0 else palette["accent"]
            rect(f"PipelineCard_{pi + 1}", px, cur_y, cw, ch, fill="FFFFFF", border=palette["border"], rounded=True)
            rect(f"PipelineTop_{pi + 1}", px, cur_y, cw, 5 * sy, fill=bar_clr)
            tbox("PipelineStepNum", px + 10 * sx, cur_y + 10 * sy, 34 * sx, 18 * sy, [{"align": "ctr", "runs": [{"text": str(st.get("step", f"{pi + 1:02d}")), "size_pt": 9.5, "bold": True, "color": "FFFFFF"}]}], anchor="ctr", pad_lr=1, pad_tb=0, fill=bar_clr)
            tbox("PipelineTitle", px + 10 * sx, cur_y + 32 * sy, cw - 20 * sx, 22 * sy, [{"space_after_pt": 0, "runs": [{"text": str(st.get("title", "")), "size_pt": 11.5, "bold": True, "color": palette["primary"]}]}], anchor="ctr")
            tbox("PipelineDesc", px + 10 * sx, cur_y + 54 * sy, cw - 20 * sx, 36 * sy, [{"space_after_pt": 0, "line_spacing": 1.15, "runs": [{"text": str(st.get("desc", "")), "size_pt": 9.5, "color": palette["muted"]}]}])
            if pi < len(ps) - 1:
                tbox("PipelineArrow", px + cw, cur_y, arrow_w, ch, [{"align": "ctr", "runs": [{"text": "→", "size_pt": 16, "bold": True, "color": palette["accent"]}]}], anchor="ctr")
        cur_y += ch + 14 * sy

    body_y = cur_y
    body_h = max(120 * sy, max_bottom - body_y)

    if table_data and table_data.get("headers") and table_data.get("rows"):
        top_bh = min(116 * sy, max(78 * sy, len(bullets) * 30 * sy + 20 * sy))
        rect("BodyCard", 44 * sx, body_y, 872 * sx, top_bh, fill=palette["warn_bg"] if role == "limitation" else palette["card"], border="F59E0B" if role == "limitation" else palette["border"], rounded=True)
        rect("BodyAccent", 44 * sx, body_y, 5 * sx, top_bh, fill=palette["accent"])
        joined_b = "\n".join(bullets)
        bsz, dp_lines, bshr = solve_font_size_binary(joined_b, 840 * sx, top_bh - 14 * sy, 13.0, BODY_FONT_FLOOR_PT, 1.24)
        meta.update({"body_font_pt": bsz, "font_shrunk": bool(meta["font_shrunk"] or bshr), "dp_line_count": len(dp_lines), "line_width_variance": line_width_variance(dp_lines, bsz)})
        tbox("BodyBullets", 58 * sx, body_y + 8 * sy, 844 * sx, top_bh - 12 * sy, [{"bullet": True, "bullet_color": palette["accent"], "space_after_pt": 5, "line_spacing": 1.16, "runs": [{"text": b, "size_pt": bsz, "color": palette["text"]}]} for b in bullets], anchor="ctr")

        tbl_y = body_y + top_bh + 12 * sy
        cap_txt = table_data.get("caption") or (visual.get("caption", "") if visual else "")
        cap_res = 26 * sy if cap_txt else 0
        tbl_h = max(110 * sy, max_bottom - tbl_y - cap_res)
        headers = [str(c) for c in table_data["headers"]][:5]
        rows = [[str(c) for c in r][:len(headers)] for r in table_data["rows"]][:6]
        max_cell = max((len(c) for r in ([headers] + rows) for c in r), default=8)
        est_sz = 11.0 if (max_cell <= 18 and len(headers) <= 4) else (10.5 if max_cell <= 24 else TABLE_FONT_FLOOR_PT)
        els.append({"kind": "table", "name": "AcademicThreeLineTable", "x": 44 * sx, "y": tbl_y, "w": 872 * sx, "h": tbl_h, "headers": headers, "rows": rows, "font_pt": est_sz, "row_h_pt": max(24.0, min(36.0, tbl_h / max(len(rows) + 1, 1)))})
        if cap_txt:
            tbox("VisualCaption", 44 * sx, max_bottom - 24 * sy, 872 * sx, 22 * sy, [{"runs": [{"text": cap_txt[:130], "size_pt": 9.5, "italic": True, "color": palette["muted"]}]}], anchor="ctr")
    else:
        has_right = bool(visual or chart_data)
        left_x, left_w = (44 * sx, 452 * sx) if has_right else (44 * sx, 872 * sx)
        card_fill = palette["warn_bg"] if role == "limitation" else palette["card"]
        card_border = "F59E0B" if role == "limitation" else palette["border"]
        acc_clr = palette["warn_fg"] if role == "limitation" else (palette["primary"] if role == "conclusion" else palette["accent"])
        rect("BodyCard", left_x, body_y, left_w, body_h, fill=card_fill, border=card_border, rounded=True)
        rect("BodyAccent", left_x, body_y, 5 * sx, body_h, fill=acc_clr)
        joined_b = "\n".join(bullets)
        bsz, dp_lines, bshr = solve_font_size_binary(joined_b, left_w - 34 * sx, body_h - 24 * sy, 14.5, BODY_FONT_FLOOR_PT, 1.30)
        meta.update({
            "body_font_pt": bsz, "font_shrunk": bool(meta["font_shrunk"] or bshr),
            "dp_line_count": len(dp_lines), "line_width_variance": line_width_variance(dp_lines, bsz),
            "overflow_risk": bool(len(dp_lines) * bsz * 1.25 > body_h - 14 * sy),
        })
        tbox("BodyBullets", left_x + 18 * sx, body_y + 14 * sy, left_w - 30 * sx, body_h - 24 * sy, [{"bullet": True, "bullet_color": acc_clr, "space_after_pt": 10 if len(bullets) <= 4 else 6, "line_spacing": 1.22, "runs": [{"text": b, "size_pt": bsz, "color": palette["text"]}]} for b in bullets])

        if has_right:
            right_x, right_w = 516 * sx, 400 * sx
            if chart_data and not (visual and visual.get("image_path")):
                rect("VisualPanel", right_x, body_y, right_w, body_h, fill="FFFFFF", border=palette["accent"], rounded=True)
                els.append({"kind": "chart", "name": "AcademicChart", "x": right_x + 10 * sx, "y": body_y + 12 * sy, "w": right_w - 20 * sx, "h": body_h - 24 * sy, "chart_data": chart_data})
                meta["embedded_chart"] = True
            elif visual:
                v_disp = visual.get("display_label") or visual.get("ref_id", "")
                v_cap, v_warn = visual.get("caption", ""), visual.get("warning", "")
                is_schem = visual.get("visual_type") == "schematic"
                p_border, p_fill = ("D97706", "FFFBEB") if is_schem else (palette["accent"], "FFFFFF")
                rect("VisualPanel", right_x, body_y, right_w, body_h, fill=p_fill, border=p_border, border_pt=1.0, rounded=True)
                hdr = f"{v_disp}" + (f" · {'示意图/非实验数据' if lang == 'zh' else 'SCHEMATIC'}" if is_schem else (f" · {'原论文证据图' if lang == 'zh' else 'SOURCE EVIDENCE'}"))
                tbox("VisualHeader", right_x + 12 * sx, body_y + 10 * sy, right_w - 24 * sx, 24 * sy, [{"runs": [{"text": hdr, "size_pt": 10.5, "bold": True, "color": "FFFFFF"}]}], anchor="ctr", pad_lr=6, pad_tb=1, fill=p_border)
                img_area_h = max(110 * sy, body_h - 130 * sy)
                img_p = Path(visual["image_path"]) if visual.get("image_path") else None
                isz = get_image_size(img_p) if (img_p and img_p.exists() and img_p.suffix.lower() in (".png", ".jpg", ".jpeg")) else None
                if img_p and isz:
                    px, py, pw, ph = _fit_image_box(isz[0], isz[1], right_x + 14 * sx, body_y + 42 * sy, right_w - 28 * sx, img_area_h)
                    els.append({"kind": "picture", "name": f"Pic_{v_disp}", "x": px, "y": py, "w": pw, "h": ph, "img_path": img_p, "descr": v_cap})
                    meta["embedded_image"] = img_p.name
                else:
                    ph_t = f"[引用锚点] {v_disp}（原文第 {visual.get('page') or '?'} 页）" if lang == "zh" else f"[Source Anchor] {v_disp} (p. {visual.get('page') or '?'})"
                    ph_n = "未在输入目录检测到对应位图文件；请放映或精修时直接贴入原论文裁剪图，保持坐标轴与图例完整。" if lang == "zh" else "No standalone bitmap file found in /input; insert the cropped source figure here when polishing."
                    rect("VisualPlaceholder", right_x + 16 * sx, body_y + 46 * sy, right_w - 32 * sx, img_area_h - 10 * sy, fill=palette["card"], border=palette["border"])
                    tbox("VisualPlaceholderText", right_x + 26 * sx, body_y + 56 * sy, right_w - 52 * sx, img_area_h - 28 * sy, [{"align": "ctr", "space_after_pt": 8, "runs": [{"text": ph_t, "size_pt": 11.5, "bold": True, "color": palette["primary"]}]}, {"align": "ctr", "runs": [{"text": ph_n, "size_pt": 10.0, "color": palette["muted"]}]}], anchor="ctr")
                cap_y = body_y + 46 * sy + img_area_h + 4 * sy
                cap_h = max(32 * sy, body_y + body_h - cap_y - 8 * sy)
                cap_paras: list[dict[str, Any]] = []
                if v_cap:
                    csz, _, _ = solve_font_size_binary(v_cap, right_w - 28 * sx, max(cap_h - (20 * sy if v_warn else 0), 24), 10.5, 9.5, 1.2)
                    cap_paras.append({"space_after_pt": 3, "runs": [{"text": v_cap, "size_pt": csz, "italic": True, "color": palette["muted"]}]})
                if v_warn:
                    cap_paras.append({"space_after_pt": 0, "runs": [{"text": v_warn, "size_pt": 9.5, "bold": True, "color": palette["warn_fg"]}]})
                if cap_paras:
                    tbox("VisualCaption", right_x + 14 * sx, cap_y, right_w - 28 * sx, cap_h, cap_paras)

    rect("FooterLine", 44 * sx, H - 46 * sy, 872 * sx, 1.0 * sy, fill=palette["border"])
    tbox("EvidenceFooter", 44 * sx, H - 40 * sy, 780 * sx, 24 * sy, [{"runs": [{"text": _build_footer_text(ev0, lang), "size_pt": 9.0, "color": palette["muted"]}]}], anchor="ctr")
    tbox("SlideNumber", 836 * sx, H - 40 * sy, 80 * sx, 24 * sy, [{"align": "r", "runs": [{"text": f"{snum} / {total_slides}", "size_pt": 9.5, "bold": True, "color": palette["primary"]}]}], anchor="ctr")
    return els, meta


# ==================== 后端 1：纯标准库 OpenXML 序列化 ====================

def _xml_text_runs(paragraphs: list[dict[str, Any]], latin_font: str, ea_font: str) -> str:
    out: list[str] = []
    for p in paragraphs:
        align = p.get("align", "l")
        spc_a = int(round(p.get("space_after_pt", 4) * 100))
        ln_pct = int(round(p.get("line_spacing", 1.18) * 100000))
        bul = p.get("bullet", False)
        ppr = f'<a:pPr algn="{align}"' + (' marL="205740" indent="-152400"' if bul else "") + f'><a:lnSpc><a:spcPct val="{ln_pct}"/></a:lnSpc><a:spcAft><a:spcPts val="{spc_a}"/></a:spcAft>'
        ppr += (f'<a:buClr><a:srgbClr val="{_hex(p.get("bullet_color", "0E7C7B"))}"/></a:buClr><a:buChar char="▪"/>' if bul else "<a:buNone/>") + "</a:pPr>"
        runs: list[str] = []
        for r in p.get("runs", []):
            txt = str(r.get("text", ""))
            lf, ef = quoteattr(latin_font), quoteattr(ea_font)
            runs.append(
                f'<a:r><a:rPr lang="{_pick_lang_attr(txt)}" sz="{int(round(float(r.get("size_pt", 12)) * 100))}" '
                f'b="{"1" if r.get("bold") else "0"}" i="{"1" if r.get("italic") else "0"}" dirty="0">'
                f'<a:solidFill><a:srgbClr val="{_hex(r.get("color", "1F2937"))}"/></a:solidFill>'
                f'<a:latin typeface={lf}/><a:ea typeface={ef}/><a:cs typeface={lf}/></a:rPr><a:t>{escape(txt)}</a:t></a:r>'
            )
        out.append(f"<a:p>{ppr}{''.join(runs) or '<a:endParaRPr lang=\"zh-CN\" sz=\"1200\"/>'}</a:p>")
    return "".join(out)


def _xml_ln(tag: str, color_hex: str | None, pt_w: float = 0.8) -> str:
    return f'<a:{tag} w="{_pt_to_emu(pt_w)}"><a:solidFill><a:srgbClr val="{_hex(color_hex)}"/></a:solidFill></a:{tag}>' if color_hex else f'<a:{tag} w="0"><a:noFill/></a:{tag}>'


def _render_scene_xml(
    els: list[dict[str, Any]],
    palette: dict[str, str],
    latin_font: str,
    ea_font: str,
    media_counter: list[int],
    media_files: dict[str, bytes],
    default_exts: set[str],
) -> tuple[str, list[tuple[str, str, str]]]:
    shapes: list[str] = []
    rels: list[tuple[str, str, str]] = []
    nid = 2
    for el in els:
        k = el["kind"]
        x, y, w, h = _pt_to_emu(el["x"]), _pt_to_emu(el["y"]), _pt_to_emu(el["w"]), _pt_to_emu(el["h"])
        if k == "rect":
            prst = "roundRect" if el["rounded"] else "rect"
            av = '<a:avLst><a:gd name="adj" fmla="val 6000"/></a:avLst>' if el["rounded"] else "<a:avLst/>"
            fill_x = f'<a:solidFill><a:srgbClr val="{_hex(el["fill"])}"/></a:solidFill>' if el["fill"] else "<a:noFill/>"
            shapes.append(
                f'<p:sp><p:nvSpPr><p:cNvPr id="{nid}" name={quoteattr(el["name"])}/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
                f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
                f'<a:prstGeom prst="{prst}">{av}</a:prstGeom>{fill_x}{_xml_ln("ln", el["border"], el["border_pt"])}</p:spPr>'
                f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="zh-CN"/></a:p></p:txBody></p:sp>'
            )
        elif k == "textbox":
            fill_x = f'<a:solidFill><a:srgbClr val="{_hex(el["fill"])}"/></a:solidFill>' if el["fill"] else "<a:noFill/>"
            li, ti = _pt_to_emu(el["pad_lr"]), _pt_to_emu(el["pad_tb"])
            shapes.append(
                f'<p:sp><p:nvSpPr><p:cNvPr id="{nid}" name={quoteattr(el["name"])}/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
                f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
                f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>{fill_x}{_xml_ln("ln", el["border"], 0.75)}</p:spPr>'
                f'<p:txBody><a:bodyPr wrap="square" lIns="{li}" rIns="{li}" tIns="{ti}" bIns="{ti}" anchor="{el["anchor"]}"/>'
                f'<a:lstStyle/>{_xml_text_runs(el["paras"], latin_font, ea_font)}</p:txBody></p:sp>'
            )
        elif k == "table":
            headers, rows, fsz, rh_emu = el["headers"], el["rows"], el["font_pt"], _pt_to_emu(el["row_h_pt"])
            cw_emu = _pt_to_emu(el["w"] / len(headers))
            all_r = [headers] + rows
            trs: list[str] = []
            for ri, rvals in enumerate(all_r):
                is_h, is_l = (ri == 0), (ri == len(all_r) - 1)
                top_b = _xml_ln("lnT", palette["primary"], 1.5 if is_h else (1.0 if ri == 1 else 0.5)) if ri <= 1 else _xml_ln("lnT", palette["rule_soft"], 0.5)
                bot_b = _xml_ln("lnB", palette["primary"], 1.0 if is_h else (1.5 if is_l else 0.5)) if (is_h or is_l) else _xml_ln("lnB", palette["rule_soft"], 0.5)
                fill_h = palette["table_hdr"] if is_h else (palette["table_alt"] if ri % 2 == 0 else "FFFFFF")
                tcs = [
                    f'<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>{_xml_text_runs([{"align": "l" if ci == 0 else "ctr", "space_after_pt": 0, "line_spacing": 1.12, "runs": [{"text": val, "size_pt": fsz, "bold": is_h, "color": palette["primary"] if is_h else palette["text"]}]}], latin_font, ea_font)}</a:txBody>'
                    f'<a:tcPr marL="63500" marR="63500" marT="38100" marB="38100" anchor="ctr">{_xml_ln("lnL", None)}{_xml_ln("lnR", None)}{top_b}{bot_b}<a:solidFill><a:srgbClr val="{_hex(fill_h)}"/></a:solidFill></a:tcPr></a:tc>'
                    for ci, val in enumerate(rvals)
                ]
                trs.append(f'<a:tr h="{rh_emu}">{"".join(tcs)}</a:tr>')
            grid = "".join(f'<a:gridCol w="{cw_emu}"/>' for _ in headers)
            shapes.append(
                f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{nid}" name={quoteattr(el["name"])}/>'
                f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
                f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{rh_emu * len(all_r)}"/></p:xfrm>'
                f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
                f'<a:tbl><a:tblPr firstRow="1" bandRow="0"/><a:tblGrid>{grid}</a:tblGrid>{"".join(trs)}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
            )
        elif k == "picture":
            img_p: Path = el["img_path"]
            ext = "jpg" if img_p.suffix.lower() == ".jpeg" else img_p.suffix.lower().lstrip(".")
            media_counter[0] += 1
            mname = f"image{media_counter[0]}.{ext}"
            media_files[f"ppt/media/{mname}"] = img_p.read_bytes()
            default_exts.add(ext)
            rid = f"rIdImg{media_counter[0]}"
            rels.append((rid, RT_IMAGE, f"../media/{mname}"))
            shapes.append(
                f'<p:pic><p:nvPicPr><p:cNvPr id="{nid}" name={quoteattr(el["name"])} descr={quoteattr(str(el["descr"])[:160])}/>'
                f'<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
                f'<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
                f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
            )
        nid += 1

    sxml = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sld xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'{"".join(shapes)}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'
    )
    return sxml, rels


def _build_notes_slide_xml(notes_text: str, slide_num: int, latin_font: str, ea_font: str) -> str:
    paras = [{"space_after_pt": 6, "line_spacing": 1.2, "runs": [{"text": ln, "size_pt": 12, "color": "1F2937"}]} for ln in (notes_text or "").splitlines()]
    paras = paras or [{"runs": [{"text": f"Slide {slide_num} notes.", "size_pt": 12, "color": "1F2937"}]}]
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:notes xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/><p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="381000" y="685800"/><a:ext cx="6096000" cy="3429000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="685800" y="4343400"/><a:ext cx="5486400" cy="4114800"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/>{_xml_text_runs(paras, latin_font, ea_font)}</p:txBody></p:sp>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number Placeholder 3"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldNum" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr>'
        f'<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="zh-CN" sz="1200"/><a:t>{slide_num}</a:t></a:r></a:p></p:txBody></p:sp>'
        '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:notes>'
    )


def _rels_xml(entries: list[tuple[str, str, str]]) -> str:
    return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + f'<Relationships xmlns="{REL_NS}">' + "".join(
        f'<Relationship Id={quoteattr(r)} Type={quoteattr(t)} Target={quoteattr(g)}/>' for r, t, g in entries
    ) + "</Relationships>"


def _minimal_theme_xml(latin_font: str, ea_font: str, p: dict[str, str]) -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><a:theme xmlns:a="{A_NS}" name="AcademicTheme"><a:themeElements>'
        f'<a:clrScheme name="Academic"><a:dk1><a:srgbClr val="{p["text"]}"/></a:dk1><a:lt1><a:srgbClr val="{p["bg"]}"/></a:lt1>'
        f'<a:dk2><a:srgbClr val="{p["primary"]}"/></a:dk2><a:lt2><a:srgbClr val="{p["card"]}"/></a:lt2>'
        f'<a:accent1><a:srgbClr val="{p["primary"]}"/></a:accent1><a:accent2><a:srgbClr val="{p["accent"]}"/></a:accent2>'
        '<a:accent3><a:srgbClr val="D97706"/></a:accent3><a:accent4><a:srgbClr val="475569"/></a:accent4>'
        '<a:accent5><a:srgbClr val="2563EB"/></a:accent5><a:accent6><a:srgbClr val="059669"/></a:accent6>'
        '<a:hlink><a:srgbClr val="0E7C7B"/></a:hlink><a:folHlink><a:srgbClr val="64748B"/></a:folHlink></a:clrScheme>'
        f'<a:fontScheme name="AcademicFonts"><a:majorFont><a:latin typeface={quoteattr(latin_font)}/><a:ea typeface={quoteattr(ea_font)}/><a:cs typeface={quoteattr(latin_font)}/></a:majorFont>'
        f'<a:minorFont><a:latin typeface={quoteattr(latin_font)}/><a:ea typeface={quoteattr(ea_font)}/><a:cs typeface={quoteattr(latin_font)}/></a:minorFont></a:fontScheme>'
        '<a:fmtScheme name="AcademicFmt"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="25400"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
        '</a:fmtScheme></a:themeElements><a:objectDefaults/><a:extraClrSchemeLst/></a:theme>'
    )


def _minimal_slide_master_xml() -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sldMaster xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/><p:sldLayoutId id="2147483650" r:id="rId2"/></p:sldLayoutIdLst>'
        '<p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles></p:sldMaster>'
    )


def _minimal_slide_layout_xml(name: str, ltype: str) -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:sldLayout xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}" type={quoteattr(ltype)} preserve="1">'
        f'<p:cSld name={quoteattr(name)}><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree></p:cSld>'
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
    )


def _minimal_notes_master_xml() -> str:
    return (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:notesMaster xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/><p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="381000" y="685800"/><a:ext cx="6096000" cy="3429000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="685800" y="4343400"/><a:ext cx="5486400" cy="4114800"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number Placeholder 3"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldNum" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="3886200" y="8686800"/><a:ext cx="2971800" cy="457200"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
        '</p:spTree></p:cSld><p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/><p:notesStyle/></p:notesMaster>'
    )


def _extract_template_theme(files: dict[str, bytes]) -> tuple[dict[str, str], str, str, str, str]:
    palette = dict(DEFAULT_PALETTE)
    latin_font, ea_font = DEFAULT_LATIN_FONT, DEFAULT_EA_FONT
    ns = {"a": A_NS, "p": P_NS}
    theme_keys = sorted(k for k in files if re.match(r"^ppt/theme/theme\d+\.xml$", k))
    if theme_keys:
        troot = ET.fromstring(files[theme_keys[0]])
        clr = troot.find(".//a:clrScheme", ns)
        if clr is not None:
            for src_t, dst_k in (("accent1", "primary"), ("accent2", "accent"), ("dk1", "text"), ("lt1", "bg"), ("lt2", "card")):
                node = clr.find(f"a:{src_t}", ns)
                if node is None:
                    continue
                srgb, sysc = node.find("a:srgbClr", ns), node.find("a:sysClr", ns)
                val = (srgb.attrib.get("val") if srgb is not None else (sysc.attrib.get("lastClr") if sysc is not None else "")) or ""
                if val:
                    palette[dst_k] = val.upper()
        mn = troot.find(".//a:fontScheme/a:minorFont", ns)
        if mn is not None:
            l, e = mn.find("a:latin", ns), mn.find("a:ea", ns)
            if l is not None and l.attrib.get("typeface"):
                latin_font = l.attrib["typeface"]
            if e is not None and e.attrib.get("typeface"):
                ea_font = e.attrib["typeface"]

    lkeys = sorted(k for k in files if re.match(r"^ppt/slideLayouts/slideLayout\d+\.xml$", k))
    t_lay = b_lay = lkeys[0] if lkeys else "ppt/slideLayouts/slideLayout1.xml"
    for lk in lkeys:
        try:
            lt = ET.fromstring(files[lk]).attrib.get("type", "").lower()
            if lt in ("title", "ctrtitle"):
                t_lay = lk
            elif lt in ("blank", "obj", "tx", "titleonly"):
                b_lay = lk
        except Exception:
            continue
    return palette, latin_font, ea_font, t_lay, b_lay


def _write_pptx_zip(out_pptx: Path, files: dict[str, bytes]) -> None:
    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_pptx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arc in sorted(files):
            zf.writestr(arc, files[arc])


def _write_pptx_from_scratch_stdlib(spec: dict[str, Any], out_pptx: Path, latin_font: str = "", ea_font: str = "") -> dict[str, Any]:
    latin_font, ea_font, font_sub = _resolve_deck_fonts(latin_font, ea_font)
    slides, lang, palette = spec.get("slides", []), spec.get("language", "zh"), dict(DEFAULT_PALETTE)
    total, media_ctr, media_files, exts, applied = len(slides), [0], {}, {"rels", "xml"}, []

    files: dict[str, bytes] = {
        "ppt/theme/theme1.xml": _minimal_theme_xml(latin_font, ea_font, palette).encode("utf-8"),
        "ppt/slideMasters/slideMaster1.xml": _minimal_slide_master_xml().encode("utf-8"),
        "ppt/slideMasters/_rels/slideMaster1.xml.rels": _rels_xml([("rId1", RT_SLIDE_LAYOUT, "../slideLayouts/slideLayout1.xml"), ("rId2", RT_SLIDE_LAYOUT, "../slideLayouts/slideLayout2.xml"), ("rId3", RT_THEME, "../theme/theme1.xml")]).encode("utf-8"),
        "ppt/slideLayouts/slideLayout1.xml": _minimal_slide_layout_xml("Title Slide", "title").encode("utf-8"),
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels": _rels_xml([("rId1", RT_SLIDE_MASTER, "../slideMasters/slideMaster1.xml")]).encode("utf-8"),
        "ppt/slideLayouts/slideLayout2.xml": _minimal_slide_layout_xml("Academic Content", "blank").encode("utf-8"),
        "ppt/slideLayouts/_rels/slideLayout2.xml.rels": _rels_xml([("rId1", RT_SLIDE_MASTER, "../slideMasters/slideMaster1.xml")]).encode("utf-8"),
        "ppt/notesMasters/notesMaster1.xml": _minimal_notes_master_xml().encode("utf-8"),
        "ppt/notesMasters/_rels/notesMaster1.xml.rels": _rels_xml([("rId1", RT_THEME, "../theme/theme1.xml")]).encode("utf-8"),
        "ppt/presProps.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:presentationPr xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"/>'.encode("utf-8"),
        "ppt/viewProps.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:viewPr xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"/>'.encode("utf-8"),
        "ppt/tableStyles.xml": f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><a:tblStyleLst xmlns:a="{A_NS}" def="{{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}}"/>'.encode("utf-8"),
    }
    pres_rels = [
        ("rId1", RT_SLIDE_MASTER, "slideMasters/slideMaster1.xml"), ("rId2", RT_NOTES_MASTER, "notesMasters/notesMaster1.xml"),
        ("rId3", RT_PRES_PROPS, "presProps.xml"), ("rId4", RT_VIEW_PROPS, "viewProps.xml"),
        ("rId5", RT_THEME, "theme/theme1.xml"), ("rId6", RT_TABLE_STYLES, "tableStyles.xml"),
    ]
    overrides = [
        ("/ppt/presentation.xml", "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"),
        ("/ppt/slideMasters/slideMaster1.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"),
        ("/ppt/slideLayouts/slideLayout1.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"),
        ("/ppt/slideLayouts/slideLayout2.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"),
        ("/ppt/notesMasters/notesMaster1.xml", CT_NOTES_MASTER), ("/ppt/theme/theme1.xml", "application/vnd.openxmlformats-officedocument.theme+xml"),
        ("/ppt/presProps.xml", "application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"),
        ("/ppt/viewProps.xml", "application/vnd.openxmlformats-officedocument.presentationml.viewProps+xml"),
        ("/ppt/tableStyles.xml", "application/vnd.openxmlformats-officedocument.presentationml.tableStyles+xml"),
        ("/docProps/core.xml", "application/vnd.openxmlformats-package.core-properties+xml"),
        ("/docProps/app.xml", "application/vnd.openxmlformats-officedocument.extended-properties+xml"),
    ]
    sld_ids: list[str] = []
    for idx, sl in enumerate(slides, 1):
        els, meta = compose_slide_scene(sl, total, DEFAULT_SLIDE_CX, DEFAULT_SLIDE_CY, palette, lang, has_template_bg=False)
        sxml, img_rels = _render_scene_xml(els, palette, latin_font, ea_font, media_ctr, media_files, exts)
        applied.append(meta)
        lay = "../slideLayouts/slideLayout1.xml" if sl.get("role") == "cover" else "../slideLayouts/slideLayout2.xml"
        files[f"ppt/slides/slide{idx}.xml"] = sxml.encode("utf-8")
        files[f"ppt/slides/_rels/slide{idx}.xml.rels"] = _rels_xml([("rId1", RT_SLIDE_LAYOUT, lay), ("rId2", RT_NOTES_SLIDE, f"../notesSlides/notesSlide{idx}.xml")] + img_rels).encode("utf-8")
        files[f"ppt/notesSlides/notesSlide{idx}.xml"] = _build_notes_slide_xml(sl.get("speaker_notes", ""), idx, latin_font, ea_font).encode("utf-8")
        files[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = _rels_xml([("rId1", RT_NOTES_MASTER, "../notesMasters/notesMaster1.xml"), ("rId2", RT_SLIDE, f"../slides/slide{idx}.xml")]).encode("utf-8")
        rid = f"rIdSld{idx}"
        pres_rels.append((rid, RT_SLIDE, f"slides/slide{idx}.xml"))
        sld_ids.append(f'<p:sldId id="{255 + idx}" r:id="{rid}"/>')
        overrides.extend([(f"/ppt/slides/slide{idx}.xml", CT_SLIDE), (f"/ppt/notesSlides/notesSlide{idx}.xml", CT_NOTES_SLIDE)])

    files.update(media_files)
    now = utc_now_iso()
    files["ppt/_rels/presentation.xml.rels"] = _rels_xml(pres_rels).encode("utf-8")
    files["ppt/presentation.xml"] = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:presentation xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}" saveSubsetFonts="1">'
        f'<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst><p:notesMasterIdLst><p:notesMasterId r:id="rId2"/></p:notesMasterIdLst>'
        f'<p:sldIdLst>{"".join(sld_ids)}</p:sldIdLst><p:sldSz cx="{DEFAULT_SLIDE_CX}" cy="{DEFAULT_SLIDE_CY}"/><p:notesSz cx="6858000" cy="9144000"/><p:defaultTextStyle/></p:presentation>'
    ).encode("utf-8")
    files["docProps/core.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f'<dc:title>{escape(spec.get("paper_title") or "Academic Presentation")}</dc:title><dc:creator>paper-to-academic-ppt</dc:creator>'
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified></cp:coreProperties>'
    ).encode("utf-8")
    files["docProps/app.xml"] = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>paper-to-academic-ppt</Application><Slides>{total}</Slides><Notes>{total}</Notes></Properties>'.encode("utf-8")
    files["_rels/.rels"] = _rels_xml([("rId1", RT_OFFICE_DOC, "ppt/presentation.xml"), ("rId2", RT_CORE, "docProps/core.xml"), ("rId3", RT_EXT, "docProps/app.xml")]).encode("utf-8")
    mime = {"rels": "application/vnd.openxmlformats-package.relationships+xml", "xml": "application/xml", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}
    files["[Content_Types].xml"] = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="{CT_NS}">'
        + "".join(f'<Default Extension="{e}" ContentType="{mime[e]}"/>' for e in sorted(exts) if e in mime)
        + "".join(f'<Override PartName={quoteattr(pn)} ContentType={quoteattr(ct)}/>' for pn, ct in overrides) + "</Types>"
    ).encode("utf-8")
    _write_pptx_zip(out_pptx, files)
    return {"backend": "stdlib_openxml", "template_inherited": False, "slide_size_emu": {"cx": DEFAULT_SLIDE_CX, "cy": DEFAULT_SLIDE_CY}, "fonts_used": [latin_font, ea_font], "font_substitution_note": font_sub, "embedded_images": len(media_files), "applied_slides": applied}


def _write_pptx_inherit_template_stdlib(template_path: Path, spec: dict[str, Any], out_pptx: Path) -> dict[str, Any]:
    with zipfile.ZipFile(template_path, "r") as zf:
        files: dict[str, bytes] = {n: zf.read(n) for n in zf.namelist()}
    for k in [k for k in files if re.match(r"^ppt/(?:slides|notesSlides)/(?:_rels/)?(?:slide|notesSlide)\d+\.xml(?:\.rels)?$", k)]:
        files.pop(k, None)

    palette, tpl_l, tpl_e, title_lay, body_lay = _extract_template_theme(files)
    latin_font, ea_font, font_sub = _resolve_deck_fonts(tpl_l, tpl_e)
    pres_root = ET.fromstring(files["ppt/presentation.xml"])
    sld_sz = pres_root.find("p:sldSz", {"p": P_NS})
    cx = int(sld_sz.attrib.get("cx", str(DEFAULT_SLIDE_CX))) if sld_sz is not None else DEFAULT_SLIDE_CX
    cy = int(sld_sz.attrib.get("cy", str(DEFAULT_SLIDE_CY))) if sld_sz is not None else DEFAULT_SLIDE_CY

    nm_parts = sorted(k for k in files if re.match(r"^ppt/notesMasters/notesMaster\d+\.xml$", k))
    has_nm = bool(nm_parts)
    nm_part = nm_parts[0] if has_nm else "ppt/notesMasters/notesMaster1.xml"
    if not has_nm:
        files[nm_part] = _minimal_notes_master_xml().encode("utf-8")
        tks = sorted(k for k in files if re.match(r"^ppt/theme/theme\d+\.xml$", k))
        files["ppt/notesMasters/_rels/notesMaster1.xml.rels"] = _rels_xml([("rId1", RT_THEME, f"../theme/{Path(tks[0]).name}" if tks else "../theme/theme1.xml")]).encode("utf-8")

    kept_rels, used_rids, nm_rid = [], set(), ""
    for rel in ET.fromstring(files["ppt/_rels/presentation.xml.rels"]):
        rid, rtype, target = rel.attrib.get("Id", ""), rel.attrib.get("Type", ""), rel.attrib.get("Target", "")
        if rtype in (RT_SLIDE, RT_NOTES_SLIDE):
            continue
        if rtype == RT_NOTES_MASTER:
            nm_rid = rid
        kept_rels.append((rid, rtype, target))
        used_rids.add(rid)

    def alloc_rid(pref: str) -> str:
        n = 1
        while f"{pref}{n}" in used_rids:
            n += 1
        used_rids.add(f"{pref}{n}")
        return f"{pref}{n}"

    if not nm_rid:
        nm_rid = alloc_rid("rIdNM")
        kept_rels.append((nm_rid, RT_NOTES_MASTER, nm_part.replace("ppt/", "", 1)))

    ex_nums = [int(m.group(1)) for k in files for m in [re.match(r"^ppt/media/image(\d+)\.", k)] if m]
    media_ctr, media_files, exts = [max(ex_nums, default=0)], {}, set()
    slides, lang, applied, new_sids, new_ov = spec.get("slides", []), spec.get("language", "zh"), [], [], []

    for idx, sl in enumerate(slides, 1):
        els, meta = compose_slide_scene(sl, len(slides), cx, cy, palette, lang, has_template_bg=True)
        sxml, img_rels = _render_scene_xml(els, palette, latin_font, ea_font, media_ctr, media_files, exts)
        applied.append(meta)
        lay_rel = posixpath.relpath(title_lay if sl.get("role") == "cover" else body_lay, "ppt/slides")
        files[f"ppt/slides/slide{idx}.xml"] = sxml.encode("utf-8")
        files[f"ppt/slides/_rels/slide{idx}.xml.rels"] = _rels_xml([("rId1", RT_SLIDE_LAYOUT, lay_rel), ("rId2", RT_NOTES_SLIDE, f"../notesSlides/notesSlide{idx}.xml")] + img_rels).encode("utf-8")
        files[f"ppt/notesSlides/notesSlide{idx}.xml"] = _build_notes_slide_xml(sl.get("speaker_notes", ""), idx, latin_font, ea_font).encode("utf-8")
        files[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = _rels_xml([("rId1", RT_NOTES_MASTER, posixpath.relpath(nm_part, "ppt/notesSlides")), ("rId2", RT_SLIDE, f"../slides/slide{idx}.xml")]).encode("utf-8")
        srid = alloc_rid("rIdSld")
        kept_rels.append((srid, RT_SLIDE, f"slides/slide{idx}.xml"))
        new_sids.append(f'<p:sldId id="{255 + idx}" r:id="{srid}"/>')
        new_ov.extend([(f"/ppt/slides/slide{idx}.xml", CT_SLIDE), (f"/ppt/notesSlides/notesSlide{idx}.xml", CT_NOTES_SLIDE)])

    files.update(media_files)
    files["ppt/_rels/presentation.xml.rels"] = _rels_xml(kept_rels).encode("utf-8")
    pres_txt = files["ppt/presentation.xml"].decode("utf-8")
    new_lst = f'<p:sldIdLst>{"".join(new_sids)}</p:sldIdLst>'
    if re.search(r"<p:sldIdLst\b[^>]*/>", pres_txt):
        pres_txt = re.sub(r"<p:sldIdLst\b[^>]*/>", new_lst, pres_txt, count=1)
    elif re.search(r"<p:sldIdLst\b[^>]*>.*?</p:sldIdLst>", pres_txt, re.S):
        pres_txt = re.sub(r"<p:sldIdLst\b[^>]*>.*?</p:sldIdLst>", new_lst, pres_txt, count=1, flags=re.S)
    else:
        pres_txt = pres_txt.replace("</p:sldMasterIdLst>", f"</p:sldMasterIdLst>{new_lst}", 1)
    if not has_nm and "notesMasterIdLst" not in pres_txt:
        pres_txt = pres_txt.replace("<p:sldIdLst>", f'<p:notesMasterIdLst><p:notesMasterId r:id="{nm_rid}"/></p:notesMasterIdLst><p:sldIdLst>', 1)
    ET.fromstring(pres_txt.encode("utf-8"))
    files["ppt/presentation.xml"] = pres_txt.encode("utf-8")

    ex_def, kept_ov = {}, []
    for ch in ET.fromstring(files["[Content_Types].xml"]):
        tg = ch.tag.split("}")[-1]
        if tg == "Default":
            ex_def[ch.attrib["Extension"].lower()] = ch.attrib["ContentType"]
        elif tg == "Override" and not re.match(r"^/ppt/(?:slides/slide|notesSlides/notesSlide)\d+\.xml$", ch.attrib.get("PartName", "")):
            kept_ov.append((ch.attrib["PartName"], ch.attrib.get("ContentType", "")))
    if not has_nm and all(p != "/" + nm_part for p, _ in kept_ov):
        kept_ov.append(("/" + nm_part, CT_NOTES_MASTER))
    for ext in exts:
        if ext in ("png", "jpg", "jpeg") and ext not in ex_def:
            ex_def[ext] = "image/png" if ext == "png" else "image/jpeg"
    ct_xml = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="{CT_NS}">' + "".join(f'<Default Extension={quoteattr(e)} ContentType={quoteattr(c)}/>' for e, c in sorted(ex_def.items())) + "".join(f'<Override PartName={quoteattr(p)} ContentType={quoteattr(c)}/>' for p, c in kept_ov + new_ov) + "</Types>"
    ET.fromstring(ct_xml.encode("utf-8"))
    files["[Content_Types].xml"] = ct_xml.encode("utf-8")
    _write_pptx_zip(out_pptx, files)
    return {"backend": "stdlib_openxml_template_inherit", "template_inherited": True, "template_path": str(template_path), "title_layout": title_lay, "body_layout": body_lay, "slide_size_emu": {"cx": cx, "cy": cy}, "fonts_used": [latin_font, ea_font], "font_substitution_note": font_sub, "embedded_images": len(media_files), "applied_slides": applied}


# ==================== 后端 2：原生 python-pptx（复用同一套 Scene IR） ====================

def _apply_run_rpr_fonts(run: Any, latin_font: str, ea_font: str, lang_attr: str = "zh-CN") -> None:
    """严格按 OOXML 顺序写入 a:latin / a:ea / a:cs（保证 a:solidFill 在前）。"""
    from pptx.oxml.ns import qn  # type: ignore
    from pptx.oxml.xmlchemy import OxmlElement  # type: ignore

    rPr = run._r.get_or_add_rPr()
    rPr.set("lang", lang_attr)
    rPr.set("dirty", "0")
    for tag in ("a:latin", "a:ea", "a:cs"):
        for old in list(rPr.findall(qn(tag))):
            rPr.remove(old)
    for tag, local, fam in (("a:latin", "latin", latin_font), ("a:ea", "ea", ea_font), ("a:cs", "cs", latin_font)):
        el = OxmlElement(tag)
        el.set("typeface", fam)
        wt = _RPR_ORDER.get(local, 95)
        pos = next((i for i, ch in enumerate(list(rPr)) if _RPR_ORDER.get(ch.tag.split("}")[-1], 95) > wt), len(rPr))
        rPr.insert(pos, el)


def _pptx_set_cell_borders(cell: Any, top: tuple[str, float] | None, bottom: tuple[str, float] | None) -> None:
    from pptx.oxml.ns import qn  # type: ignore
    from pptx.oxml.xmlchemy import OxmlElement  # type: ignore

    tcPr = cell._tc.get_or_add_tcPr()
    for tag in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
        for old in list(tcPr.findall(qn(tag))):
            tcPr.remove(old)
    fill_tags = {"noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill"}
    ins_idx = next((i for i, ch in enumerate(list(tcPr)) if ch.tag.split("}")[-1] in fill_tags), len(tcPr))
    for off, (tg, sp_b) in enumerate((("a:lnL", None), ("a:lnR", None), ("a:lnT", top), ("a:lnB", bottom))):
        ln = OxmlElement(tg)
        if sp_b is None:
            ln.set("w", "0")
            ln.append(OxmlElement("a:noFill"))
        else:
            ln.set("w", str(_pt_to_emu(sp_b[1])))
            sf, sc = OxmlElement("a:solidFill"), OxmlElement("a:srgbClr")
            sc.set("val", _hex(sp_b[0]))
            sf.append(sc)
            ln.append(sf)
        tcPr.insert(ins_idx + off, ln)


def _try_write_pptx_python_pptx(spec: dict[str, Any], out_pptx: Path, template_path: Path | None = None) -> dict[str, Any]:
    from pptx import Presentation  # type: ignore
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.shapes import MSO_SHAPE  # type: ignore
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore
    from pptx.oxml import parse_xml  # type: ignore
    from pptx.util import Pt  # type: ignore

    def rgb(hx: str) -> RGBColor:
        h = _hex(hx)
        return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))

    has_tpl = bool(template_path and template_path.exists())
    palette, tpl_l, tpl_e = dict(DEFAULT_PALETTE), "", ""
    if has_tpl and template_path is not None:
        try:
            with zipfile.ZipFile(template_path, "r") as zf:
                t_files = {n: zf.read(n) for n in zf.namelist() if n.startswith(("ppt/theme/", "ppt/slideLayouts/"))}
            palette, tpl_l, tpl_e, _, _ = _extract_template_theme(t_files)
        except Exception:
            pass
    latin_font, ea_font, font_sub = _resolve_deck_fonts(tpl_l, tpl_e)

    prs = Presentation(str(template_path)) if has_tpl else Presentation()
    if not has_tpl:
        prs.slide_width, prs.slide_height = DEFAULT_SLIDE_CX, DEFAULT_SLIDE_CY
    try:
        prs.core_properties.title = spec.get("paper_title") or "Academic Presentation"
        prs.core_properties.author = "paper-to-academic-ppt"
    except Exception:
        pass
    if has_tpl and len(prs.slides) > 0:
        sld_lst = prs.slides._sldIdLst
        for sid in list(sld_lst):
            rid = getattr(sid, "rId", None) or sid.get(f"{{{R_NS}}}id")
            if rid and rid in prs.part.rels:
                try:
                    prs.part.drop_rel(rid)
                except KeyError:
                    pass
            sld_lst.remove(sid)
    if len(prs.slide_layouts) == 0:
        raise RuntimeError("模板不包含任何 slideLayout")

    title_lay = prs.slide_layouts[0]
    blank_lay = max(
        prs.slide_layouts,
        key=lambda lay: (50 if ("blank" in (lay.name or "").lower() or "空白" in (lay.name or "")) else (20 if "title only" in (lay.name or "").lower() else 0)) - len(list(lay.placeholders)) * 3,
    )

    def _align(c: str) -> Any:
        return {"ctr": PP_ALIGN.CENTER, "r": PP_ALIGN.RIGHT}.get(c, PP_ALIGN.LEFT)

    def _anchor(c: str) -> Any:
        return {"ctr": MSO_ANCHOR.MIDDLE, "b": MSO_ANCHOR.BOTTOM}.get(c, MSO_ANCHOR.TOP)

    lang, slides_list, applied, img_cnt = spec.get("language", "zh"), spec.get("slides", []), [], 0
    total = len(slides_list)

    for sl in slides_list:
        is_cover = sl.get("role") == "cover"
        slide = prs.slides.add_slide(title_lay if is_cover else blank_lay)
        snum = int(sl.get("slide_number", 1))
        # 清理非保护占位符（保护页脚 15、页码 13、页眉 14、日期 16）
        for sp in list(slide.shapes):
            if sp.is_placeholder:
                try:
                    if not is_cover and int(sp.placeholder_format.type) in (13, 14, 15, 16):
                        continue
                except Exception:
                    pass
                el_p = sp._element
                if el_p.getparent() is not None:
                    el_p.getparent().remove(el_p)

        els, meta = compose_slide_scene(sl, total, int(prs.slide_width), int(prs.slide_height), palette, lang, has_template_bg=has_tpl, allow_chart=True)
        for el in els:
            k = el["kind"]
            x, y, w, h = _pt_to_emu(el["x"]), _pt_to_emu(el["y"]), _pt_to_emu(el["w"]), _pt_to_emu(el["h"])
            if k == "rect":
                sh = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE if el["rounded"] else MSO_SHAPE.RECTANGLE, x, y, w, h)
                sh.name = el["name"]
                if el["rounded"]:
                    try:
                        sh.adjustments[0] = 0.06
                    except Exception:
                        pass
                if el["fill"]:
                    sh.fill.solid()
                    sh.fill.fore_color.rgb = rgb(el["fill"])
                else:
                    sh.fill.background()
                if el["border"]:
                    sh.line.color.rgb = rgb(el["border"])
                    sh.line.width = Pt(el["border_pt"])
                else:
                    sh.line.fill.background()
                sh.shadow.inherit = False
            elif k == "textbox":
                tb = slide.shapes.add_textbox(x, y, w, h)
                tb.name = el["name"]
                if el["fill"]:
                    tb.fill.solid()
                    tb.fill.fore_color.rgb = rgb(el["fill"])
                else:
                    tb.fill.background()
                if el["border"]:
                    tb.line.color.rgb = rgb(el["border"])
                    tb.line.width = Pt(0.8)
                else:
                    tb.line.fill.background()
                tf = tb.text_frame
                tf.word_wrap = True
                tf.vertical_anchor = _anchor(el["anchor"])
                tf.margin_left = tf.margin_right = _pt_to_emu(el["pad_lr"])
                tf.margin_top = tf.margin_bottom = _pt_to_emu(el["pad_tb"])
                for pi, ps in enumerate(el["paras"]):
                    p = tf.paragraphs[0] if pi == 0 else tf.add_paragraph()
                    p.alignment = _align(ps.get("align", "l"))
                    p.space_after = Pt(ps.get("space_after_pt", 3))
                    p.line_spacing = ps.get("line_spacing", 1.18)
                    prefix = "▪ " if ps.get("bullet") else ""
                    for ri, rs in enumerate(ps.get("runs", [])):
                        r = p.add_run()
                        txt = (prefix if ri == 0 else "") + str(rs.get("text", ""))
                        r.text = txt
                        r.font.size = Pt(float(rs.get("size_pt", 12)))
                        r.font.bold = bool(rs.get("bold"))
                        r.font.italic = bool(rs.get("italic"))
                        r.font.color.rgb = rgb(rs.get("color", palette["text"]))
                        _apply_run_rpr_fonts(r, latin_font, ea_font, _pick_lang_attr(txt))
            elif k == "table":
                all_r = [el["headers"]] + el["rows"]
                gf = slide.shapes.add_table(len(all_r), len(el["headers"]), x, y, w, _pt_to_emu(el["row_h_pt"] * len(all_r)))
                gf.name = el["name"]
                tbl = gf.table
                tpr = tbl._tbl.tblPr
                if tpr is not None:
                    for attr in ("firstRow", "bandRow", "firstCol", "lastCol", "lastRow", "bandCol"):
                        tpr.set(attr, "1" if attr == "firstRow" else "0")
                    for ch in list(tpr):
                        if ch.tag.split("}")[-1] == "tableStyleId":
                            tpr.remove(ch)
                for ci in range(len(el["headers"])):
                    tbl.columns[ci].width = _pt_to_emu(el["w"] / len(el["headers"]))
                for ri, rvals in enumerate(all_r):
                    is_h, is_l = (ri == 0), (ri == len(all_r) - 1)
                    tbl.rows[ri].height = _pt_to_emu(el["row_h_pt"])
                    fill_h = palette["table_hdr"] if is_h else (palette["table_alt"] if ri % 2 == 0 else "FFFFFF")
                    top_b = (palette["primary"], 1.5 if is_h else 1.0) if ri <= 1 else (palette["rule_soft"], 0.5)
                    bot_b = (palette["primary"], 1.0 if is_h else 1.5) if (is_h or is_l) else (palette["rule_soft"], 0.5)
                    for ci, val in enumerate(rvals):
                        cell = tbl.cell(ri, ci)
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = rgb(fill_h)
                        _pptx_set_cell_borders(cell, top_b, bot_b)
                        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                        cell.margin_left = cell.margin_right = _pt_to_emu(5)
                        cell.margin_top = cell.margin_bottom = _pt_to_emu(3)
                        cell.text_frame.word_wrap = True
                        p = cell.text_frame.paragraphs[0]
                        p.alignment = PP_ALIGN.LEFT if ci == 0 else PP_ALIGN.CENTER
                        r = p.add_run()
                        r.text = val
                        r.font.size = Pt(el["font_pt"])
                        r.font.bold = is_h
                        r.font.color.rgb = rgb(palette["primary"] if is_h else palette["text"])
                        _apply_run_rpr_fonts(r, latin_font, ea_font, _pick_lang_attr(val))
            elif k == "picture":
                pic = slide.shapes.add_picture(str(el["img_path"]), x, y, w, h)
                pic.name = el["name"]
                img_cnt += 1
            elif k == "chart":
                try:
                    from pptx.chart.data import CategoryChartData  # type: ignore
                    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION  # type: ignore
                    cs = el["chart_data"]
                    cd = CategoryChartData()
                    cd.categories = [str(c) for c in (cs.get("categories") or [])]
                    for s_it in (cs.get("series") or []):
                        cd.add_series(str(s_it.get("name", "Series")), [float(v) for v in (s_it.get("values") or [])])
                    ct_map = {"COLUMN_CLUSTERED": XL_CHART_TYPE.COLUMN_CLUSTERED, "BAR_CLUSTERED": XL_CHART_TYPE.BAR_CLUSTERED, "LINE": XL_CHART_TYPE.LINE_MARKERS}
                    cf = slide.shapes.add_chart(ct_map.get(str(cs.get("chart_type", "COLUMN_CLUSTERED")).upper(), XL_CHART_TYPE.COLUMN_CLUSTERED), x, y, w, h, cd)
                    cf.name = el["name"]
                    ch = cf.chart
                    ch.has_legend = len(cs.get("series") or []) > 1
                    if ch.has_legend:
                        ch.legend.position = XL_LEGEND_POSITION.TOP
                        ch.legend.font.size = Pt(9.5)
                    ch.has_title = bool(cs.get("title"))
                    if ch.has_title:
                        ch.chart_title.text_frame.text = str(cs["title"])
                        for r in ch.chart_title.text_frame.paragraphs[0].runs:
                            r.font.size, r.font.bold, r.font.color.rgb = Pt(11), True, rgb(palette["primary"])
                            _apply_run_rpr_fonts(r, latin_font, ea_font, _pick_lang_attr(r.text))
                    ch.plots[0].has_data_labels = True
                except Exception:
                    meta["embedded_chart"] = False

        # 演讲备注（无 body 占位符时补建标准占位符，双字体写入）
        try:
            ns = slide.notes_slide
            ntf = ns.notes_text_frame
            if ntf is None:
                ns.shapes._spTree.append(parse_xml(
                    f'<p:sp xmlns:p="{P_NS}" xmlns:a="{A_NS}"><p:nvSpPr><p:cNvPr id="99" name="Notes Placeholder 2"/>'
                    '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
                    '<p:spPr><a:xfrm><a:off x="685800" y="4343400"/><a:ext cx="5486400" cy="4114800"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
                    '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
                ))
                ntf = ns.notes_text_frame
            if ntf is not None:
                ntf.clear()
                for li, ln_s in enumerate((sl.get("speaker_notes") or f"Slide {snum} notes.").splitlines()):
                    np = ntf.paragraphs[0] if li == 0 else ntf.add_paragraph()
                    np.space_after = Pt(6)
                    nr = np.add_run()
                    nr.text, nr.font.size, nr.font.color.rgb = ln_s, Pt(12), rgb("1F2937")
                    _apply_run_rpr_fonts(nr, latin_font, ea_font, _pick_lang_attr(ln_s))
        except Exception:
            pass
        applied.append(meta)

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_pptx))
    return {"backend": "python-pptx", "template_inherited": has_tpl, "template_path": str(template_path) if has_tpl else "", "slide_size_emu": {"cx": int(prs.slide_width), "cy": int(prs.slide_height)}, "fonts_used": [latin_font, ea_font], "font_substitution_note": font_sub, "embedded_images": img_cnt, "applied_slides": applied}


# ==================== 证据映射导出、构建入口与 --auto 全链路 ====================

def export_evidence_maps(spec: dict[str, Any], out_dir: Path) -> dict[str, str]:
    rows: list[dict[str, Any]] = []
    for sl in spec.get("slides", []):
        ov = sl.get("notes_overlap_check") or {}
        for ev in sl.get("evidence_refs", []):
            rows.append({
                "slide_number": sl["slide_number"], "role": sl.get("role", ""), "action_title": sl.get("title", ""),
                "source_file": ev.get("source_file", ""), "page": ev.get("page", ""), "section": ev.get("section", ""),
                "fig_or_table_id": ev.get("fig_or_table_id", ""), "fig_display": ev.get("fig_display", ""),
                "visual_type": ev.get("visual_type", ""), "quote_anchor": ev.get("quote_anchor", ""),
                "numbers": "; ".join(ev.get("numbers", [])),
                "notes_overlap_jaccard": ov.get("jaccard", ""), "notes_overlap_containment": ov.get("containment", ""),
                "notes_tfidf_cosine": ov.get("tfidf_cosine", ""),
            })
    json_p, csv_p, md_p = out_dir / "evidence_map.json", out_dir / "evidence_map.csv", out_dir / "evidence_map.md"
    write_json(json_p, {"case_id": spec.get("case_id", ""), "rows": rows})
    fields = ["slide_number", "role", "action_title", "source_file", "page", "section", "fig_or_table_id", "fig_display", "visual_type", "quote_anchor", "numbers", "notes_overlap_jaccard", "notes_overlap_containment", "notes_tfidf_cosine"]
    with csv_p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    md_lines = [
        "# 页级证据映射表（Evidence Map）", "",
        "| 页码 | 角色 | 主张标题 | 源文件 | 页 | 章节 | 图表编号 | 类型 | 关键数字 | 备注 Jaccard | 备注 Cosine |",
        "|---:|---|---|---|---:|---|---|---|---|---:|---:|",
    ] + [
        f"| {r['slide_number']} | {r['role']} | {str(r['action_title']).replace('|', '/')} | {r['source_file']} | {r['page']} | {str(r['section']).replace('|', '/')} | {r['fig_display'] or '-'} | {r['visual_type']} | {r['numbers'] or '-'} | {r['notes_overlap_jaccard']} | {r['notes_tfidf_cosine']} |"
        for r in rows
    ]
    md_p.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return {"json": str(json_p), "csv": str(csv_p), "md": str(md_p)}


def build_from_spec(spec: dict[str, Any], out_dir: Path, template_override: str = "", input_hashes: dict[str, str] | None = None) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pptx, tools = out_dir / "presentation.pptx", detect_tools()
    tpl_str = template_override or spec.get("template_path", "")
    tpl_path = Path(tpl_str) if tpl_str and Path(tpl_str).exists() else None
    fallback_note = ""
    if tools["has_pptx_lib"]:
        try:
            build_info = _try_write_pptx_python_pptx(spec, out_pptx, template_path=tpl_path)
        except Exception as exc:
            fallback_note = f"python-pptx 后端异常已回退 stdlib_openxml: {exc}"
            build_info = _write_pptx_inherit_template_stdlib(tpl_path, spec, out_pptx) if tpl_path else _write_pptx_from_scratch_stdlib(spec, out_pptx)
    else:
        build_info = _write_pptx_inherit_template_stdlib(tpl_path, spec, out_pptx) if tpl_path else _write_pptx_from_scratch_stdlib(spec, out_pptx)

    ev_paths = export_evidence_maps(spec, out_dir)
    applied_spec = dict(spec)
    applied_spec["build_info"] = {k: v for k, v in build_info.items() if k != "applied_slides"}
    applied_spec["applied_slide_metrics"] = build_info.get("applied_slides", [])
    write_json(out_dir / "deck_spec_applied.json", applied_spec)
    manifest = {
        "schema_version": "3.0", "generated_at": utc_now_iso(), "case_id": spec.get("case_id", "unknown_case"),
        "pptx_path": str(out_pptx), "slide_count": len(spec.get("slides", [])), "max_slides": spec.get("max_slides"),
        "backend": build_info["backend"], "template_inherited": build_info["template_inherited"],
        "template_path": build_info.get("template_path", ""), "fonts_used": build_info.get("fonts_used", []),
        "font_substitution_note": build_info.get("font_substitution_note", ""),
        "embedded_images": build_info.get("embedded_images", 0), "evidence_maps": ev_paths,
        "fallback_note": fallback_note, "input_hashes": input_hashes or {}, "tools_snapshot": tools,
    }
    write_json(out_dir / "build_manifest.json", manifest)
    return manifest


def run_auto_pipeline(input_dir: Path, work_dir: Path, out_dir: Path, max_slides: int | None = None, audience: str = "", duration_min: int | None = None, lang: str = "", template_override: str = "") -> int:
    from extract_paper import extract_all
    from outline_planner import plan_deck
    from render_and_preview import render_deck
    from verify_deck import verify_all

    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    cj_path = input_dir / "case.json"
    case_json = read_json_safe(cj_path) if cj_path.exists() else {}
    res_path = out_dir / "result.json"

    digest = extract_all(input_dir=input_dir, init_result_path=res_path)
    digest_path = work_dir / "paper_digest.json"
    write_json(digest_path, digest)

    spec = plan_deck(digest=digest, max_slides_override=max_slides, audience_override=audience, duration_override=duration_min, lang_override=lang)
    write_json(work_dir / "deck_spec.json", spec)

    manifest = build_from_spec(spec=spec, out_dir=out_dir, template_override=template_override, input_hashes=digest.get("input_hashes", {}))
    render_report = render_deck(pptx_path=out_dir / "presentation.pptx", preview_dir=out_dir / "preview", out_report=out_dir / "render_report.json")

    uncertainty = list(digest.get("warnings", []))
    if render_report["render_status"] != "rendered_pdf_and_png":
        uncertainty.append(f"渲染受限 ({render_report['render_status']}): {render_report.get('note', '缺少 libreoffice/pdftoppm，仅生成 SVG 线框预览')}。")
    for msg in (manifest.get("fallback_note"), manifest.get("font_substitution_note")):
        if msg:
            uncertainty.append(msg)
    if render_report.get("missing_fonts"):
        uncertainty.append(f"字体缺失风险: {render_report['missing_fonts']}")
    if render_report.get("blank_or_solid_slides") or render_report.get("low_contrast_slides"):
        uncertainty.append(f"视觉审计告警: blank={render_report.get('blank_or_solid_slides')}, low_contrast={render_report.get('low_contrast_slides')}")

    status = "complete" if (render_report["render_status"] == "rendered_pdf_and_png" and not any(w.startswith(("ENCRYPTED_PDF", "PDF_TOOL_MISSING", "OCR_REQUIRED")) for w in uncertainty)) else "partial"
    init_result_json(
        out_path=res_path, case_json=case_json, status=status, sources=digest.get("source_files", []), uncertainty=uncertainty,
        change_log=[
            {"timestamp": utc_now_iso(), "stage": "extract_paper", "summary": f"提取 {len(digest['paper']['sections'])} 个章节、{len(digest['paper']['figures_tables'])} 个图表/公式"},
            {"timestamp": utc_now_iso(), "stage": "outline_planner", "summary": f"v3 算法规划 {spec['planned_slide_count']}/{spec['max_slides']} 页（BM25+MMR+匈牙利匹配+DP分页+TF-IDF备注）"},
            {"timestamp": utc_now_iso(), "stage": "build_deck", "summary": f"{manifest['backend']} 生成 presentation.pptx (template_inherited={manifest['template_inherited']})"},
            {"timestamp": utc_now_iso(), "stage": "render_and_preview", "summary": f"render_status={render_report['render_status']}"},
        ],
        extra={
            "presentation_pptx": str(out_dir / "presentation.pptx"), "evidence_map": manifest["evidence_maps"],
            "render_status": render_report["render_status"], "render_report": str(out_dir / "render_report.json"),
            "build_manifest": str(out_dir / "build_manifest.json"), "slide_count": manifest["slide_count"],
            "narrative_arc": spec["narrative_arc"], "backend": manifest["backend"],
            "template_inherited": manifest["template_inherited"], "verification_report": str(out_dir / "verification_report.json"),
        },
    )
    vreport = verify_all(out_dir=out_dir, digest_path=digest_path, case_json_path=cj_path if cj_path.exists() else None, input_dir=input_dir, out_report=out_dir / "verification_report.json")
    print(f"[build_deck --auto] 完成: slides={manifest['slide_count']}, backend={manifest['backend']}, render={render_report['render_status']}, verify_ok={vreport['overall_passed']}")
    return 0 if vreport["overall_passed"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="构建可编辑学术汇报 .pptx 与证据映射表")
    parser.add_argument("--auto", action="store_true", help="一键执行 extract->plan->build->render->verify")
    parser.add_argument("--input-dir", default="", help="--auto 模式输入目录")
    parser.add_argument("--work-dir", default="", help="--auto 模式工作目录")
    parser.add_argument("--spec", default="", help="分步模式 deck_spec.json 路径")
    parser.add_argument("--digest", default="", help="分步模式 paper_digest.json 路径")
    parser.add_argument("--out-dir", required=True, help="输出目录")
    parser.add_argument("--case-json", default="", help="可选 case.json 路径")
    parser.add_argument("--template", default="", help="可选 .pptx 模板路径覆盖")
    parser.add_argument("--max-slides", type=int, default=None, help="显式页数上限覆盖")
    parser.add_argument("--audience", default="", help="显式受众覆盖")
    parser.add_argument("--duration-min", type=int, default=None, help="显式时长覆盖")
    parser.add_argument("--lang", default="", choices=["", "zh", "en"], help="强制语言")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    if args.auto:
        if not args.input_dir or not args.work_dir:
            parser.error("--auto 模式必须提供 --input-dir 与 --work-dir")
        return run_auto_pipeline(Path(args.input_dir), Path(args.work_dir), out_dir, args.max_slides, args.audience, args.duration_min, args.lang, args.template)
    if not args.spec:
        parser.error("分步模式必须提供 --spec")
    spec = read_json_safe(Path(args.spec))
    hashes = read_json_safe(Path(args.digest)).get("input_hashes", {}) if (args.digest and Path(args.digest).exists()) else {}
    manifest = build_from_spec(spec=spec, out_dir=out_dir, template_override=args.template, input_hashes=hashes)
    print(f"[build_deck] 完成: {manifest['pptx_path']} ({manifest['backend']}, slides={manifest['slide_count']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
