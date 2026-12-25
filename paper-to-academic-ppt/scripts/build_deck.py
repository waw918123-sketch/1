#!/usr/bin/env python3
"""双通道学术 PPTX 构建脚本（原生 python-pptx 优先，纯标准库 OpenXML 兜底）。

支持：
1. --auto 一键直跑：extract_paper -> outline_planner -> build_deck -> render_and_preview -> verify_deck
2. 分步精修：--spec deck_spec.json --digest paper_digest.json --out-dir /app/output
3. 模板继承：保留真实 .pptx 模板的母版、主题色、主题字体、版式与页脚；无模板时生成 16:9 宽屏可编辑 .pptx。
同步导出 presentation.pptx、evidence_map.{json,csv,md}、deck_spec_applied.json、build_manifest.json。
"""

from __future__ import annotations

import argparse
import csv
import math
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
    estimate_text_wrap_lines,
    extract_case_constraints,
    get_image_size,
    init_result_json,
    read_json_safe,
    read_text_safe,
    snapshot_input_hashes,
    utc_now_iso,
    write_json,
)

EMU_PER_PT = 12700
DEFAULT_SLIDE_CX = 12192000  # 960 pt (13.333 in, 16:9)
DEFAULT_SLIDE_CY = 6858000   # 540 pt (7.500 in, 16:9)

# 学术配色默认值（可被模板 theme1.xml 覆盖）
DEFAULT_PALETTE = {
    "primary": "1B365D",      # 深海蓝（标题/主色）
    "accent": "0E7C7B",       # 科研青（强调条/徽标）
    "bg": "FFFFFF",           # 画布背景
    "card": "F4F6F9",         # 浅灰卡片底
    "table_hdr": "EEF2F7",    # 三线表表头浅底
    "table_alt": "F8FAFC",    # 三线表斑马行
    "border": "CBD5E1",       # 细边框
    "rule_soft": "E2E8F0",    # 表格内部弱横线
    "text": "1F2937",         # 正文深灰
    "muted": "4B5563",        # 次级/脚注灰
    "warn_bg": "FEF3C7",      # 局限/示意图提示底
    "warn_fg": "92400E",      # 局限/示意图提示字
    "cover_sub": "E2E8F0",    # 封面副标题
}

# OOXML CT_TextCharacterProperties 子元素顺序权重（a:solidFill 必须先于 a:latin/a:ea/a:cs）
_RPR_ORDER: dict[str, int] = {
    "ln": 10,
    "noFill": 20, "solidFill": 20, "gradFill": 20, "blipFill": 20, "pattFill": 20, "grpFill": 20,
    "effectLst": 30, "effectDag": 30,
    "highlight": 40,
    "uLnTx": 50, "uLn": 50,
    "uFillTx": 60, "uFill": 60,
    "latin": 70,
    "ea": 80,
    "cs": 90,
    "sym": 100,
    "hlinkClick": 110,
    "hlinkMouseOver": 120,
    "rtl": 130,
    "extLst": 140,
}

# 正文字号绝对下限（pt），绝不压小硬塞
BODY_FONT_FLOOR_PT = 11.0
TABLE_FONT_FLOOR_PT = 10.0


def _pick_lang_attr(text: str) -> str:
    return "zh-CN" if re.search(r"[\u4e00-\u9fff]", text or "") else "en-US"


def _resolve_deck_fonts(
    template_latin: str = "",
    template_ea: str = "",
) -> tuple[str, str, str]:
    """返回 (latin_font, ea_font, substitution_note)，优先采用本机已安装的 CJK/Latin 字体。"""
    detected = detect_cjk_and_latin_fonts()
    installed = set(detected.get("installed_families_lower") or [])
    has_probe = detected.get("source") != "default" and bool(installed)
    notes: list[str] = []

    latin = template_latin or detected["latin"]
    ea = template_ea or detected["ea"]

    if template_latin and has_probe and template_latin.lower() not in installed and detected.get("latin_installed"):
        notes.append(f"latin:{template_latin}->{detected['latin']}")
        latin = detected["latin"]
    if template_ea and has_probe and template_ea.lower() not in installed and detected.get("ea_installed"):
        notes.append(f"ea:{template_ea}->{detected['ea']}")
        ea = detected["ea"]
    elif not template_ea:
        ea = detected["ea"]
    if not template_latin:
        latin = detected["latin"]

    sub_note = ""
    if notes:
        sub_note = f"模板字体本机缺失已自动替换以防方块乱码（{', '.join(notes)}）"
    return latin, ea, sub_note


def _build_footer_text(ev0: dict[str, Any], lang: str) -> str:
    src_parts = [f"{ev0.get('source_file', '')}"]
    if ev0.get("section"):
        src_parts.append(str(ev0["section"]))
    if ev0.get("page"):
        src_parts.append(f"p.{ev0['page']}")
    if ev0.get("fig_display"):
        src_parts.append(str(ev0["fig_display"]))
    ev_footer = ("来源: " if lang == "zh" else "Source: ") + " | ".join(p for p in src_parts if p)
    return ev_footer if len(ev_footer) <= 105 else ev_footer[:102] + "…"


def _xml_three_line_table(
    shape_id: int,
    name: str,
    x_pt: float,
    y_pt: float,
    w_pt: float,
    h_pt: float,
    table_data: dict[str, Any],
    palette: dict[str, str],
    latin_font: str,
    ea_font: str,
) -> tuple[str, float]:
    """生成经典学术三线表（OOXML <p:graphicFrame>//a:tbl，严格保证 a:tcPr 边框先于填充）。"""
    headers = [str(c) for c in (table_data.get("headers") or [])][:5]
    rows = [[str(c) for c in r][:len(headers)] for r in (table_data.get("rows") or [])][:6]
    if not headers or not rows:
        return "", 11.0
    n_cols = len(headers)
    n_rows = len(rows) + 1
    col_w_emu = _pt_to_emu(w_pt / n_cols)
    # 估算表体字号（尽量 >= 10.5-11pt）
    max_cell_len = max((len(c) for r in ([headers] + rows) for c in r), default=8)
    est_sz = 11.0 if (max_cell_len <= 18 and n_cols <= 4) else (10.5 if max_cell_len <= 24 else TABLE_FONT_FLOOR_PT)
    row_h_pt = max(24.0, min(36.0, h_pt / max(n_rows, 1)))
    row_h_emu = _pt_to_emu(row_h_pt)

    def _ln_xml(tag: str, color_hex: str | None, pt_w: float = 1.0) -> str:
        if not color_hex:
            return f'<a:{tag} w="0"><a:noFill/></a:{tag}>'
        w_emu = int(round(pt_w * EMU_PER_PT))
        return f'<a:{tag} w="{w_emu}"><a:solidFill><a:srgbClr val="{_hex(color_hex, "1B365D")}"/></a:solidFill></a:{tag}>'

    tr_xmls: list[str] = []
    all_rows = [headers] + rows
    for r_idx, row_vals in enumerate(all_rows):
        is_hdr = r_idx == 0
        is_last = r_idx == len(all_rows) - 1
        top_b = _ln_xml("lnT", palette["primary"], 1.5) if is_hdr else _ln_xml("lnT", palette["rule_soft"] if r_idx > 1 else palette["primary"], 0.5 if r_idx > 1 else 1.0)
        bot_b = _ln_xml("lnB", palette["primary"], 1.0) if is_hdr else (_ln_xml("lnB", palette["primary"], 1.5) if is_last else _ln_xml("lnB", palette["rule_soft"], 0.5))
        fill_hex = palette["table_hdr"] if is_hdr else (palette["table_alt"] if r_idx % 2 == 0 else "FFFFFF")
        tcs: list[str] = []
        for c_idx, val in enumerate(row_vals):
            align = "l" if c_idx == 0 else "ctr"
            clr = palette["primary"] if is_hdr else palette["text"]
            runs = _xml_text_runs(
                [{"align": align, "space_after_pt": 0, "line_spacing_pct": 112, "runs": [{"text": val, "size_pt": est_sz, "bold": is_hdr, "color": clr}]}],
                latin_font, ea_font,
            )
            tcs.append(
                f'<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>{runs}</a:txBody>'
                f'<a:tcPr marL="63500" marR="63500" marT="38100" marB="38100" anchor="ctr">'
                f'{_ln_xml("lnL", None)}{_ln_xml("lnR", None)}{top_b}{bot_b}'
                f'<a:solidFill><a:srgbClr val="{_hex(fill_hex, "FFFFFF")}"/></a:solidFill>'
                f'</a:tcPr></a:tc>'
            )
        tr_xmls.append(f'<a:tr h="{row_h_emu}">{"".join(tcs)}</a:tr>')

    grid_cols = "".join(f'<a:gridCol w="{col_w_emu}"/>' for _ in range(n_cols))
    gf_xml = (
        f'<p:graphicFrame>'
        f'<p:nvGraphicFramePr><p:cNvPr id="{shape_id}" name={quoteattr(name)}/>'
        f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{_pt_to_emu(x_pt)}" y="{_pt_to_emu(y_pt)}"/>'
        f'<a:ext cx="{_pt_to_emu(w_pt)}" cy="{row_h_emu * n_rows}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1" bandRow="0"/><a:tblGrid>{grid_cols}</a:tblGrid>{"".join(tr_xmls)}</a:tbl>'
        f'</a:graphicData></a:graphic></p:graphicFrame>'
    )
    return gf_xml, est_sz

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


def _hex(color: str, fallback: str) -> str:
    c = (color or "").strip().lstrip("#").upper()
    return c if re.match(r"^[0-9A-F]{6}$", c) else fallback


def _fit_font_size(text: str, w_pt: float, h_pt: float, max_pt: float, min_pt: float, line_spacing: float = 1.28) -> tuple[float, bool]:
    """根据文本框可用宽高自动选取不溢出的最大字号，返回 (字号pt, 是否发生缩字号)。"""
    sz = max_pt
    while sz >= min_pt - 0.01:
        lines = estimate_text_wrap_lines(text, max(w_pt - 8, 12), sz)
        needed_h = lines * sz * line_spacing + 6
        if needed_h <= h_pt:
            return round(sz, 1), (sz < max_pt - 0.05)
        sz -= 0.5
    return min_pt, True


def _fit_image_box(img_w: int, img_h: int, box_x: float, box_y: float, box_w: float, box_h: float) -> tuple[float, float, float, float]:
    """等比缩放图像，居中放入目标矩形框（单位 pt）。"""
    if img_w <= 0 or img_h <= 0:
        return box_x, box_y, box_w, box_h
    scale = min(box_w / img_w, box_h / img_h)
    nw = img_w * scale
    nh = img_h * scale
    nx = box_x + (box_w - nw) / 2
    ny = box_y + (box_h - nh) / 2
    return nx, ny, nw, nh


def _pt_to_emu(pt: float) -> int:
    return int(round(pt * EMU_PER_PT))


def _xml_text_runs(
    paragraphs: list[dict[str, Any]],
    latin_font: str,
    ea_font: str,
) -> str:
    """生成 <a:p> 列表 XML（干净无多余前缀）。"""
    out: list[str] = []
    for p in paragraphs:
        align = p.get("align", "l")
        space_after = int(round(p.get("space_after_pt", 4) * 100))
        ln_spc = int(round(p.get("line_spacing_pct", 118) * 1000))
        p_bullet = p.get("bullet", False)
        p_pr = f'<a:pPr algn="{align}"'
        if p_bullet:
            p_pr += ' marL="205740" indent="-152400"'
        p_pr += f'><a:lnSpc><a:spcPct val="{ln_spc}"/></a:lnSpc><a:spcAft><a:spcPts val="{space_after}"/></a:spcAft>'
        if p_bullet:
            bclr = _hex(p.get("bullet_color", "0E7C7B"), "0E7C7B")
            p_pr += f'<a:buClr><a:srgbClr val="{bclr}"/></a:buClr><a:buChar char="▪"/>'
        else:
            p_pr += "<a:buNone/>"
        p_pr += "</a:pPr>"

        runs_xml: list[str] = []
        for r in p.get("runs", []):
            txt = r.get("text", "")
            sz = int(round(float(r.get("size_pt", 14)) * 100))
            bold = "1" if r.get("bold") else "0"
            italic = "1" if r.get("italic") else "0"
            clr = _hex(r.get("color", "1F2937"), "1F2937")
            lf = quoteattr(r.get("latin_font", latin_font))
            ef = quoteattr(r.get("ea_font", ea_font))
            lang_attr = _pick_lang_attr(txt)
            runs_xml.append(
                f'<a:r><a:rPr lang="{lang_attr}" sz="{sz}" b="{bold}" i="{italic}" dirty="0">'
                f'<a:solidFill><a:srgbClr val="{clr}"/></a:solidFill>'
                f'<a:latin typeface={lf}/><a:ea typeface={ef}/><a:cs typeface={lf}/>'
                f'</a:rPr><a:t>{escape(txt)}</a:t></a:r>'
            )
        if not runs_xml:
            runs_xml.append('<a:endParaRPr lang="zh-CN" sz="1200"/>')
        out.append(f"<a:p>{p_pr}{''.join(runs_xml)}</a:p>")
    return "".join(out)


def _xml_shape_rect(
    shape_id: int,
    name: str,
    x_pt: float,
    y_pt: float,
    w_pt: float,
    h_pt: float,
    fill_hex: str | None = None,
    border_hex: str | None = None,
    border_pt: float = 0.75,
    rounded: bool = False,
) -> str:
    prst = "roundRect" if rounded else "rect"
    fill_xml = (
        f'<a:solidFill><a:srgbClr val="{_hex(fill_hex, "FFFFFF")}"/></a:solidFill>'
        if fill_hex else "<a:noFill/>"
    )
    if border_hex:
        ln_w = int(round(border_pt * EMU_PER_PT))
        ln_xml = f'<a:ln w="{ln_w}"><a:solidFill><a:srgbClr val="{_hex(border_hex, "CBD5E1")}"/></a:solidFill></a:ln>'
    else:
        ln_xml = "<a:ln><a:noFill/></a:ln>"
    av_lst = '<a:avLst><a:gd name="adj" fmla="val 6000"/></a:avLst>' if rounded else "<a:avLst/>"
    return (
        f'<p:sp>'
        f'<p:nvSpPr><p:cNvPr id="{shape_id}" name={quoteattr(name)}/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{_pt_to_emu(x_pt)}" y="{_pt_to_emu(y_pt)}"/>'
        f'<a:ext cx="{_pt_to_emu(w_pt)}" cy="{_pt_to_emu(h_pt)}"/></a:xfrm>'
        f'<a:prstGeom prst="{prst}">{av_lst}</a:prstGeom>{fill_xml}{ln_xml}</p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="zh-CN"/></a:p></p:txBody>'
        f'</p:sp>'
    )


def _xml_textbox(
    shape_id: int,
    name: str,
    x_pt: float,
    y_pt: float,
    w_pt: float,
    h_pt: float,
    paragraphs: list[dict[str, Any]],
    latin_font: str,
    ea_font: str,
    anchor: str = "t",
    pad_lr_pt: float = 4,
    pad_tb_pt: float = 2,
    fill_hex: str | None = None,
    border_hex: str | None = None,
) -> str:
    l_ins = _pt_to_emu(pad_lr_pt)
    t_ins = _pt_to_emu(pad_tb_pt)
    fill_xml = (
        f'<a:solidFill><a:srgbClr val="{_hex(fill_hex, "FFFFFF")}"/></a:solidFill>'
        if fill_hex else "<a:noFill/>"
    )
    ln_xml = (
        f'<a:ln w="9525"><a:solidFill><a:srgbClr val="{_hex(border_hex, "CBD5E1")}"/></a:solidFill></a:ln>'
        if border_hex else "<a:ln><a:noFill/></a:ln>"
    )
    return (
        f'<p:sp>'
        f'<p:nvSpPr><p:cNvPr id="{shape_id}" name={quoteattr(name)}/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{_pt_to_emu(x_pt)}" y="{_pt_to_emu(y_pt)}"/>'
        f'<a:ext cx="{_pt_to_emu(w_pt)}" cy="{_pt_to_emu(h_pt)}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>{fill_xml}{ln_xml}</p:spPr>'
        f'<p:txBody>'
        f'<a:bodyPr wrap="square" lIns="{l_ins}" rIns="{l_ins}" tIns="{t_ins}" bIns="{t_ins}" anchor="{anchor}"/>'
        f'<a:lstStyle/>'
        f'{_xml_text_runs(paragraphs, latin_font, ea_font)}'
        f'</p:txBody>'
        f'</p:sp>'
    )


def _xml_picture(
    shape_id: int,
    name: str,
    r_id: str,
    x_pt: float,
    y_pt: float,
    w_pt: float,
    h_pt: float,
    descr: str = "",
) -> str:
    return (
        f'<p:pic>'
        f'<p:nvPicPr>'
        f'<p:cNvPr id="{shape_id}" name={quoteattr(name)} descr={quoteattr(descr[:160])}/>'
        f'<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/>'
        f'</p:nvPicPr>'
        f'<p:blipFill><a:blip r:embed="{r_id}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr><a:xfrm><a:off x="{_pt_to_emu(x_pt)}" y="{_pt_to_emu(y_pt)}"/>'
        f'<a:ext cx="{_pt_to_emu(w_pt)}" cy="{_pt_to_emu(h_pt)}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f'</p:pic>'
    )


def _build_slide_xml_and_media(
    slide_spec: dict[str, Any],
    total_slides: int,
    slide_cx: int,
    slide_cy: int,
    palette: dict[str, str],
    latin_font: str,
    ea_font: str,
    lang: str,
    media_counter: list[int],
    media_files: dict[str, bytes],
    default_exts: set[str],
    has_template_bg: bool = False,
) -> tuple[str, list[tuple[str, str, str]], dict[str, Any]]:
    """构造单张幻灯片 XML、关系列表 [(rId, type, target)] 及实际渲染参数记录。"""
    W = slide_cx / EMU_PER_PT
    H = slide_cy / EMU_PER_PT
    sx = W / 960.0
    sy = H / 540.0

    role = slide_spec.get("role", "result")
    role_label = slide_spec.get("role_label", role.upper())
    title = slide_spec.get("title", "")
    bullets = slide_spec.get("bullets", [])
    visual = slide_spec.get("visual")
    ev0 = (slide_spec.get("evidence_refs") or [{}])[0]
    snum = int(slide_spec.get("slide_number", 1))

    shapes: list[str] = []
    img_rels: list[tuple[str, str, str]] = []
    next_id = 2
    applied_meta: dict[str, Any] = {
        "slide_number": snum,
        "role": role,
        "title_font_pt": None,
        "body_font_pt": None,
        "font_shrunk": False,
        "embedded_image": "",
    }

    if role == "cover":
        # 封面：有模板时保持背景透明度尊重母版，仅铺设结构化浅色卡片/强调条；无模板用深海蓝底
        if not has_template_bg:
            shapes.append(_xml_shape_rect(next_id, "CoverBg", 0, 0, W, H, fill_hex=palette["primary"]))
            next_id += 1
            title_clr = "FFFFFF"
            sub_clr = palette["cover_sub"]
            badge_fill = palette["accent"]
        else:
            shapes.append(_xml_shape_rect(next_id, "CoverAccentBar", 0, 0, 14 * sx, H, fill_hex=palette["accent"]))
            next_id += 1
            title_clr = palette["primary"]
            sub_clr = palette["muted"]
            badge_fill = palette["accent"]

        # 顶部青色装饰线
        shapes.append(_xml_shape_rect(next_id, "CoverTopBar", 60 * sx, 92 * sy, 120 * sx, 5 * sy, fill_hex=badge_fill))
        next_id += 1
        # 徽标
        shapes.append(_xml_textbox(
            next_id, "CoverBadge", 60 * sx, 108 * sy, 260 * sx, 28 * sy,
            [{"runs": [{"text": role_label, "size_pt": 11, "bold": True, "color": "FFFFFF"}]}],
            latin_font, ea_font, anchor="ctr", fill_hex=badge_fill,
        ))
        next_id += 1
        # 主标题
        tw, th = 820 * sx, 165 * sy
        tsz, shrunk = _fit_font_size(title, tw, th, max_pt=30, min_pt=20, line_spacing=1.22)
        applied_meta["title_font_pt"] = tsz
        applied_meta["font_shrunk"] = shrunk
        shapes.append(_xml_textbox(
            next_id, "CoverTitle", 60 * sx, 155 * sy, tw, th,
            [{"space_after_pt": 6, "line_spacing_pct": 122, "runs": [{"text": title, "size_pt": tsz, "bold": True, "color": title_clr}]}],
            latin_font, ea_font, anchor="t",
        ))
        next_id += 1
        # 作者/副标题
        subtitle = slide_spec.get("subtitle", "")
        if subtitle:
            ssz, _ = _fit_font_size(subtitle, tw, 64 * sy, max_pt=16, min_pt=11)
            shapes.append(_xml_textbox(
                next_id, "CoverAuthors", 60 * sx, 340 * sy, tw, 64 * sy,
                [{"runs": [{"text": subtitle, "size_pt": ssz, "color": sub_clr}]}],
                latin_font, ea_font, anchor="t",
            ))
            next_id += 1
        # 元信息栏（年份/受众/时长）
        meta_line = slide_spec.get("meta_line", "")
        if meta_line:
            shapes.append(_xml_textbox(
                next_id, "CoverMeta", 60 * sx, 425 * sy, tw, 36 * sy,
                [{"runs": [{"text": meta_line, "size_pt": 12, "color": sub_clr}]}],
                latin_font, ea_font, anchor="ctr",
            ))
            next_id += 1
        # 溯源提示
        src_hint = (
            f"证据溯源：{ev0.get('source_file', '')}  |  全部页级主张与数值映射见 evidence_map.csv"
            if lang == "zh"
            else f"Source: {ev0.get('source_file', '')}  |  Full claim-to-source trace in evidence_map.csv"
        )
        shapes.append(_xml_textbox(
            next_id, "CoverFooter", 60 * sx, H - 52 * sy, 840 * sx, 28 * sy,
            [{"runs": [{"text": src_hint, "size_pt": 9.5, "color": sub_clr}]}],
            latin_font, ea_font, anchor="ctr",
        ))
        next_id += 1
    else:
        # 内容页背景（仅在无模板时绘制纯白背景，避免遮盖母版logo/页脚！）
        if not has_template_bg:
            shapes.append(_xml_shape_rect(next_id, "SlideBg", 0, 0, W, H, fill_hex=palette["bg"]))
            next_id += 1
        # 顶部细色条
        shapes.append(_xml_shape_rect(next_id, "TopBar", 0, 0, W, 6 * sy, fill_hex=palette["primary"]))
        next_id += 1
        shapes.append(_xml_shape_rect(next_id, "TopAccent", 0, 0, 180 * sx, 6 * sy, fill_hex=palette["accent"]))
        next_id += 1

        # 角色徽标
        badge_bg = palette["warn_fg"] if role == "limitation" else (palette["primary"] if role in ("conclusion", "qa") else palette["accent"])
        shapes.append(_xml_textbox(
            next_id, "RoleBadge", 44 * sx, 16 * sy, 134 * sx, 22 * sy,
            [{"align": "ctr", "runs": [{"text": role_label, "size_pt": 9.5, "bold": True, "color": "FFFFFF"}]}],
            latin_font, ea_font, anchor="ctr", pad_lr_pt=2, pad_tb_pt=1, fill_hex=badge_bg,
        ))
        next_id += 1

        # 右上角低调页序标签（辅助定位章节位置）
        hdr_tag = f"{ev0.get('section', '')[:28]}" if ev0.get("section") else ""
        if hdr_tag:
            shapes.append(_xml_textbox(
                next_id, "DeckHeaderTag", 610 * sx, 16 * sy, 306 * sx, 22 * sy,
                [{"align": "r", "runs": [{"text": hdr_tag, "size_pt": 9.0, "color": palette["muted"]}]}],
                latin_font, ea_font, anchor="ctr",
            ))
            next_id += 1

        # Action Title 标题区
        tw, th = 872 * sx, 56 * sy
        tsz, t_shrunk = _fit_font_size(title, tw, th, max_pt=21.5, min_pt=14.0, line_spacing=1.18)
        applied_meta["title_font_pt"] = tsz
        applied_meta["font_shrunk"] = t_shrunk
        shapes.append(_xml_textbox(
            next_id, "ActionTitle", 44 * sx, 42 * sy, tw, th,
            [{"space_after_pt": 0, "line_spacing_pct": 116, "runs": [{"text": title, "size_pt": tsz, "bold": True, "color": palette["primary"]}]}],
            latin_font, ea_font, anchor="t",
        ))
        next_id += 1

        # 标题下分割线
        shapes.append(_xml_shape_rect(next_id, "TitleDivider", 44 * sx, 102 * sy, 872 * sx, 1.5 * sy, fill_hex=palette["border"]))
        next_id += 1

        # 结构化组件数据
        kpi_cards = slide_spec.get("kpi_cards") or []
        pipeline_steps = slide_spec.get("pipeline_steps") or []
        table_data = slide_spec.get("table_data")
        has_visual = bool(visual)
        cur_y = 118 * sy
        max_body_bottom = 478 * sy

        # 1) KPI 关键数值卡片条
        if kpi_cards and not table_data:
            kc = kpi_cards[:4]
            gap = 12 * sx
            cw = (872 * sx - gap * (len(kc) - 1)) / len(kc)
            ch = 68 * sy
            for ki, kcard in enumerate(kc):
                kx = 44 * sx + ki * (cw + gap)
                bar_clr = palette["accent"] if ki % 2 == 0 else palette["primary"]
                shapes.append(_xml_shape_rect(next_id, f"KpiCard_{ki + 1}", kx, cur_y, cw, ch, fill_hex="FFFFFF", border_hex=palette["border"], border_pt=0.8, rounded=True))
                next_id += 1
                shapes.append(_xml_shape_rect(next_id, f"KpiAccent_{ki + 1}", kx, cur_y, 5 * sx, ch, fill_hex=bar_clr))
                next_id += 1
                kval = str(kcard.get("value", ""))
                klbl = str(kcard.get("label", ""))
                vsz, _ = _fit_font_size(kval, cw - 18 * sx, 38 * sy, max_pt=21.0, min_pt=14.0, line_spacing=1.1)
                shapes.append(_xml_textbox(
                    next_id, "KpiValue", kx + 12 * sx, cur_y + 8 * sy, cw - 18 * sx, 34 * sy,
                    [{"space_after_pt": 0, "runs": [{"text": kval, "size_pt": vsz, "bold": True, "color": bar_clr}]}],
                    latin_font, ea_font, anchor="ctr",
                ))
                next_id += 1
                shapes.append(_xml_textbox(
                    next_id, "KpiLabel", kx + 12 * sx, cur_y + 42 * sy, cw - 18 * sx, 20 * sy,
                    [{"space_after_pt": 0, "runs": [{"text": klbl, "size_pt": 9.5, "bold": True, "color": palette["muted"]}]}],
                    latin_font, ea_font, anchor="ctr",
                ))
                next_id += 1
            cur_y += ch + 14 * sy

        # 2) 方法阶段流程卡片条
        if pipeline_steps and not has_visual and not table_data:
            ps = pipeline_steps[:4]
            arrow_w = 22 * sx
            cw = (872 * sx - arrow_w * (len(ps) - 1)) / len(ps)
            ch = 96 * sy
            for pi, st in enumerate(ps):
                px = 44 * sx + pi * (cw + arrow_w)
                bar_clr = palette["primary"] if pi % 2 == 0 else palette["accent"]
                shapes.append(_xml_shape_rect(next_id, f"PipelineCard_{pi + 1}", px, cur_y, cw, ch, fill_hex="FFFFFF", border_hex=palette["border"], border_pt=0.8, rounded=True))
                next_id += 1
                shapes.append(_xml_shape_rect(next_id, f"PipelineTop_{pi + 1}", px, cur_y, cw, 5 * sy, fill_hex=bar_clr))
                next_id += 1
                shapes.append(_xml_textbox(
                    next_id, "PipelineStepNum", px + 10 * sx, cur_y + 10 * sy, 34 * sx, 18 * sy,
                    [{"align": "ctr", "runs": [{"text": str(st.get("step", f"{pi + 1:02d}")), "size_pt": 9.5, "bold": True, "color": "FFFFFF"}]}],
                    latin_font, ea_font, anchor="ctr", pad_lr_pt=1, pad_tb_pt=0, fill_hex=bar_clr,
                ))
                next_id += 1
                shapes.append(_xml_textbox(
                    next_id, "PipelineTitle", px + 10 * sx, cur_y + 32 * sy, cw - 20 * sx, 22 * sy,
                    [{"space_after_pt": 0, "runs": [{"text": str(st.get("title", "")), "size_pt": 11.5, "bold": True, "color": palette["primary"]}]}],
                    latin_font, ea_font, anchor="ctr",
                ))
                next_id += 1
                shapes.append(_xml_textbox(
                    next_id, "PipelineDesc", px + 10 * sx, cur_y + 54 * sy, cw - 20 * sx, 36 * sy,
                    [{"space_after_pt": 0, "line_spacing_pct": 115, "runs": [{"text": str(st.get("desc", "")), "size_pt": 9.5, "color": palette["muted"]}]}],
                    latin_font, ea_font, anchor="t",
                ))
                next_id += 1
                if pi < len(ps) - 1:
                    shapes.append(_xml_textbox(
                        next_id, "PipelineArrow", px + cw, cur_y, arrow_w, ch,
                        [{"align": "ctr", "runs": [{"text": "→", "size_pt": 16, "bold": True, "color": palette["accent"]}]}],
                        latin_font, ea_font, anchor="ctr",
                    ))
                    next_id += 1
            cur_y += ch + 14 * sy

        body_y = cur_y
        body_h = max(120 * sy, max_body_bottom - body_y)

        # 3) 三线对比表布局（若存在真实表格数据，优先全宽排布确保表内文字清晰 >= 10-11pt）
        if table_data and (table_data.get("headers") and table_data.get("rows")):
            top_bullets_h = min(116 * sy, max(78 * sy, len(bullets) * 30 * sy + 20 * sy))
            card_fill = palette["warn_bg"] if role == "limitation" else palette["card"]
            card_border = "F59E0B" if role == "limitation" else palette["border"]
            shapes.append(_xml_shape_rect(next_id, "BodyCard", 44 * sx, body_y, 872 * sx, top_bullets_h, fill_hex=card_fill, border_hex=card_border, border_pt=0.8, rounded=True))
            next_id += 1
            shapes.append(_xml_shape_rect(next_id, "BodyAccent", 44 * sx, body_y, 5 * sx, top_bullets_h, fill_hex=palette["accent"]))
            next_id += 1
            joined_b = "\n".join(bullets)
            bsz, b_shrunk = _fit_font_size(joined_b, 840 * sx, top_bullets_h - 14 * sy, max_pt=13.0, min_pt=BODY_FONT_FLOOR_PT, line_spacing=1.24)
            applied_meta["body_font_pt"] = bsz
            applied_meta["font_shrunk"] = bool(applied_meta["font_shrunk"] or b_shrunk)
            b_paras = [
                {
                    "bullet": True, "bullet_color": palette["accent"],
                    "space_after_pt": 5, "line_spacing_pct": 116,
                    "runs": [{"text": b, "size_pt": bsz, "color": palette["text"]}],
                }
                for b in bullets
            ]
            shapes.append(_xml_textbox(next_id, "BodyBullets", 58 * sx, body_y + 8 * sy, 844 * sx, top_bullets_h - 12 * sy, b_paras, latin_font, ea_font, anchor="ctr"))
            next_id += 1

            tbl_y = body_y + top_bullets_h + 12 * sy
            cap_text = table_data.get("caption") or (visual.get("caption", "") if visual else "")
            cap_reserve = 26 * sy if cap_text else 0
            tbl_h = max(110 * sy, max_body_bottom - tbl_y - cap_reserve)
            tbl_xml, _ = _xml_three_line_table(
                next_id, "AcademicThreeLineTable", 44 * sx, tbl_y, 872 * sx, tbl_h,
                table_data, palette, latin_font, ea_font,
            )
            if tbl_xml:
                shapes.append(tbl_xml)
                next_id += 1
            if cap_text:
                shapes.append(_xml_textbox(
                    next_id, "VisualCaption", 44 * sx, max_body_bottom - 24 * sy, 872 * sx, 22 * sy,
                    [{"runs": [{"text": cap_text[:130], "size_pt": 9.5, "italic": True, "color": palette["muted"]}]}],
                    latin_font, ea_font, anchor="ctr",
                ))
                next_id += 1
            # 若存在配套独立图片，记录在 manifest 中；此处不再硬塞覆盖表格
            has_visual = False
        else:
            # 常规单栏或左文右图双栏布局
            if has_visual:
                left_x, left_w = 44 * sx, 452 * sx
                right_x, right_w = 516 * sx, 400 * sx
            else:
                left_x, left_w = 44 * sx, 872 * sx
                right_x, right_w = 0, 0

            # 要点卡片容器（加左侧强调细条提升学术层级）
            card_fill = palette["warn_bg"] if role == "limitation" else palette["card"]
            card_border = "F59E0B" if role == "limitation" else palette["border"]
            accent_strip_clr = palette["warn_fg"] if role == "limitation" else (palette["primary"] if role == "conclusion" else palette["accent"])
            shapes.append(_xml_shape_rect(next_id, "BodyCard", left_x, body_y, left_w, body_h, fill_hex=card_fill, border_hex=card_border, border_pt=0.8, rounded=True))
            next_id += 1
            shapes.append(_xml_shape_rect(next_id, "BodyAccent", left_x, body_y, 5 * sx, body_h, fill_hex=accent_strip_clr))
            next_id += 1

            joined_bullets = "\n".join(bullets)
            bsz, b_shrunk = _fit_font_size(joined_bullets, left_w - 34 * sx, body_h - 24 * sy, max_pt=14.5, min_pt=BODY_FONT_FLOOR_PT, line_spacing=1.30)
            est_l = estimate_text_wrap_lines(joined_bullets, max(left_w - 42 * sx, 12), bsz)
            applied_meta["body_font_pt"] = bsz
            applied_meta["font_shrunk"] = bool(applied_meta["font_shrunk"] or b_shrunk)
            applied_meta["overflow_risk"] = bool(est_l * bsz * 1.25 > body_h - 14 * sy)
            b_paras = [
                {
                    "bullet": True,
                    "bullet_color": accent_strip_clr,
                    "space_after_pt": 10 if len(bullets) <= 4 else 6,
                    "line_spacing_pct": 122,
                    "runs": [{"text": b, "size_pt": bsz, "color": palette["text"]}],
                }
                for b in bullets
            ]
            shapes.append(_xml_textbox(
                next_id, "BodyBullets", left_x + 18 * sx, body_y + 14 * sy, left_w - 30 * sx, body_h - 24 * sy,
                b_paras, latin_font, ea_font, anchor="t",
            ))
            next_id += 1

            # 右侧证据图表区（真实插图或规范证据锚点框）
            if has_visual and visual is not None:
                v_disp = visual.get("display_label") or visual.get("ref_id", "")
                v_type = visual.get("visual_type", "")
                v_cap = visual.get("caption", "")
                v_warn = visual.get("warning", "")
                is_schem = v_type == "schematic"
                panel_border = "D97706" if is_schem else palette["accent"]
                panel_fill = "FFFBEB" if is_schem else "FFFFFF"
                shapes.append(_xml_shape_rect(next_id, "VisualPanel", right_x, body_y, right_w, body_h, fill_hex=panel_fill, border_hex=panel_border, border_pt=1.0, rounded=True))
                next_id += 1

                header_txt = f"{v_disp}" + (f" · {'示意图/非实验数据' if lang == 'zh' else 'SCHEMATIC'}" if is_schem else (f" · {'原论文证据图' if lang == 'zh' else 'SOURCE EVIDENCE'}"))
                shapes.append(_xml_textbox(
                    next_id, "VisualHeader", right_x + 12 * sx, body_y + 10 * sy, right_w - 24 * sx, 24 * sy,
                    [{"runs": [{"text": header_txt, "size_pt": 10.5, "bold": True, "color": "FFFFFF"}]}],
                    latin_font, ea_font, anchor="ctr", pad_lr_pt=6, pad_tb_pt=1, fill_hex=panel_border,
                ))
                next_id += 1

                img_area_h = max(110 * sy, body_h - 130 * sy)
                img_path_str = visual.get("image_path", "")
                img_path = Path(img_path_str) if img_path_str else None
                img_embedded = False
                if img_path and img_path.exists() and img_path.suffix.lower() in (".png", ".jpg", ".jpeg"):
                    isz = get_image_size(img_path)
                    if isz:
                        ext = img_path.suffix.lower().lstrip(".")
                        if ext == "jpeg":
                            ext = "jpg"
                        media_counter[0] += 1
                        mname = f"image{media_counter[0]}.{ext}"
                        media_files[f"ppt/media/{mname}"] = img_path.read_bytes()
                        default_exts.add(ext)
                        rid = f"rIdImg{media_counter[0]}"
                        img_rels.append((rid, RT_IMAGE, f"../media/{mname}"))
                        px, py, pw, ph = _fit_image_box(
                            isz[0], isz[1],
                            right_x + 14 * sx, body_y + 42 * sy, right_w - 28 * sx, img_area_h,
                        )
                        shapes.append(_xml_picture(next_id, f"Pic_{v_disp}", rid, px, py, pw, ph, descr=v_cap))
                        next_id += 1
                        applied_meta["embedded_image"] = img_path.name
                        img_embedded = True

                if not img_embedded:
                    ph_title = (
                        f"[引用锚点] {v_disp}（原文第 {visual.get('page') or '?'} 页）"
                        if lang == "zh"
                        else f"[Source Anchor] {v_disp} (p. {visual.get('page') or '?'})"
                    )
                    ph_note = (
                        "未在输入目录检测到对应位图文件；请放映或精修时直接贴入原论文裁剪图，保持坐标轴与图例完整。"
                        if lang == "zh"
                        else "No standalone bitmap file found in /input; insert the cropped source figure here when polishing."
                    )
                    shapes.append(_xml_shape_rect(next_id, "VisualPlaceholder", right_x + 16 * sx, body_y + 46 * sy, right_w - 32 * sx, img_area_h - 10 * sy, fill_hex=palette["card"], border_hex=palette["border"], border_pt=0.8))
                    next_id += 1
                    shapes.append(_xml_textbox(
                        next_id, "VisualPlaceholderText", right_x + 26 * sx, body_y + 56 * sy, right_w - 52 * sx, img_area_h - 28 * sy,
                        [
                            {"align": "ctr", "space_after_pt": 8, "runs": [{"text": ph_title, "size_pt": 11.5, "bold": True, "color": palette["primary"]}]},
                            {"align": "ctr", "runs": [{"text": ph_note, "size_pt": 10.0, "color": palette["muted"]}]},
                        ],
                        latin_font, ea_font, anchor="ctr",
                    ))
                    next_id += 1

                cap_y = body_y + 46 * sy + img_area_h + 4 * sy
                cap_h = max(32 * sy, body_y + body_h - cap_y - 8 * sy)
                cap_paras = []
                if v_cap:
                    csz, _ = _fit_font_size(v_cap, right_w - 28 * sx, max(cap_h - (20 * sy if v_warn else 0), 24), max_pt=10.5, min_pt=9.5, line_spacing=1.2)
                    cap_paras.append({"space_after_pt": 3, "runs": [{"text": v_cap, "size_pt": csz, "italic": True, "color": palette["muted"]}]})
                if v_warn:
                    cap_paras.append({"space_after_pt": 0, "runs": [{"text": v_warn, "size_pt": 9.5, "bold": True, "color": palette["warn_fg"]}]})
                if cap_paras:
                    shapes.append(_xml_textbox(
                        next_id, "VisualCaption", right_x + 14 * sx, cap_y, right_w - 28 * sx, cap_h,
                        cap_paras, latin_font, ea_font, anchor="t",
                    ))
                    next_id += 1

        # 底部证据溯源栏 + 页码
        shapes.append(_xml_shape_rect(next_id, "FooterLine", 44 * sx, H - 46 * sy, 872 * sx, 1.0 * sy, fill_hex=palette["border"]))
        next_id += 1
        ev_footer = _build_footer_text(ev0, lang)
        shapes.append(_xml_textbox(
            next_id, "EvidenceFooter", 44 * sx, H - 40 * sy, 780 * sx, 24 * sy,
            [{"runs": [{"text": ev_footer, "size_pt": 9.0, "color": palette["muted"]}]}],
            latin_font, ea_font, anchor="ctr",
        ))
        next_id += 1
        shapes.append(_xml_textbox(
            next_id, "SlideNumber", 836 * sx, H - 40 * sy, 80 * sx, 24 * sy,
            [{"align": "r", "runs": [{"text": f"{snum} / {total_slides}", "size_pt": 9.5, "bold": True, "color": palette["primary"]}]}],
            latin_font, ea_font, anchor="ctr",
        ))
        next_id += 1

    slide_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sld xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'{"".join(shapes)}'
        '</p:spTree></p:cSld>'
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
        '</p:sld>'
    )
    return slide_xml, img_rels, applied_meta


def _build_notes_slide_xml(notes_text: str, slide_num: int, latin_font: str, ea_font: str) -> str:
    paras = []
    for ln in (notes_text or "").splitlines():
        paras.append({
            "space_after_pt": 6,
            "line_spacing_pct": 120,
            "runs": [{"text": ln, "size_pt": 12, "color": "1F2937"}],
        })
    if not paras:
        paras = [{"runs": [{"text": f"Slide {slide_num} notes.", "size_pt": 12, "color": "1F2937"}]}]

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:notes xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="381000" y="685800"/><a:ext cx="6096000" cy="3429000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="685800" y="4343400"/><a:ext cx="5486400" cy="4114800"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/>{_xml_text_runs(paras, latin_font, ea_font)}</p:txBody></p:sp>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number Placeholder 3"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="sldNum" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr>'
        '<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/>'
        f'<a:p><a:r><a:rPr lang="zh-CN" sz="1200"/><a:t>{slide_num}</a:t></a:r></a:p>'
        '</p:txBody></p:sp>'
        '</p:spTree></p:cSld>'
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
        '</p:notes>'
    )


def _minimal_theme_xml(latin_font: str, ea_font: str, palette: dict[str, str]) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<a:theme xmlns:a="{A_NS}" name="AcademicTheme">'
        '<a:themeElements>'
        '<a:clrScheme name="Academic">'
        f'<a:dk1><a:srgbClr val="{palette["text"]}"/></a:dk1>'
        f'<a:lt1><a:srgbClr val="{palette["bg"]}"/></a:lt1>'
        f'<a:dk2><a:srgbClr val="{palette["primary"]}"/></a:dk2>'
        f'<a:lt2><a:srgbClr val="{palette["card"]}"/></a:lt2>'
        f'<a:accent1><a:srgbClr val="{palette["primary"]}"/></a:accent1>'
        f'<a:accent2><a:srgbClr val="{palette["accent"]}"/></a:accent2>'
        '<a:accent3><a:srgbClr val="D97706"/></a:accent3>'
        '<a:accent4><a:srgbClr val="475569"/></a:accent4>'
        '<a:accent5><a:srgbClr val="2563EB"/></a:accent5>'
        '<a:accent6><a:srgbClr val="059669"/></a:accent6>'
        '<a:hlink><a:srgbClr val="0E7C7B"/></a:hlink>'
        '<a:folHlink><a:srgbClr val="64748B"/></a:folHlink>'
        '</a:clrScheme>'
        '<a:fontScheme name="AcademicFonts">'
        f'<a:majorFont><a:latin typeface={quoteattr(latin_font)}/><a:ea typeface={quoteattr(ea_font)}/><a:cs typeface={quoteattr(latin_font)}/></a:majorFont>'
        f'<a:minorFont><a:latin typeface={quoteattr(latin_font)}/><a:ea typeface={quoteattr(ea_font)}/><a:cs typeface={quoteattr(latin_font)}/></a:minorFont>'
        '</a:fontScheme>'
        '<a:fmtScheme name="AcademicFmt">'
        '<a:fillStyleLst>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '</a:fillStyleLst>'
        '<a:lnStyleLst>'
        '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
        '<a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
        '<a:ln w="25400"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
        '</a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle>'
        '<a:effectStyle><a:effectLst/></a:effectStyle>'
        '<a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '</a:bgFillStyleLst>'
        '</a:fmtScheme>'
        '</a:themeElements><a:objectDefaults/><a:extraClrSchemeLst/>'
        '</a:theme>'
    )


def _minimal_slide_master_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldMaster xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg>'
        '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst>'
        '<p:sldLayoutId id="2147483649" r:id="rId1"/>'
        '<p:sldLayoutId id="2147483650" r:id="rId2"/>'
        '</p:sldLayoutIdLst>'
        '<p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles>'
        '</p:sldMaster>'
    )


def _minimal_slide_layout_xml(name: str, layout_type: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldLayout xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}" type={quoteattr(layout_type)} preserve="1">'
        f'<p:cSld name={quoteattr(name)}><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '</p:spTree></p:cSld>'
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
        '</p:sldLayout>'
    )


def _minimal_notes_master_xml() -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:notesMaster xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}">'
        '<p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg>'
        '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder 1"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="381000" y="685800"/><a:ext cx="6096000" cy="3429000"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder 2"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="685800" y="4343400"/><a:ext cx="5486400" cy="4114800"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
        '<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number Placeholder 3"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="sldNum" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="3886200" y="8686800"/><a:ext cx="2971800" cy="457200"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
        '</p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:notesStyle/>'
        '</p:notesMaster>'
    )


def _rels_xml(entries: list[tuple[str, str, str]]) -> str:
    items = [
        f'<Relationship Id={quoteattr(rid)} Type={quoteattr(rtype)} Target={quoteattr(target)}/>'
        for rid, rtype, target in entries
    ]
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Relationships xmlns="{REL_NS}">{"".join(items)}</Relationships>'
    )


def _write_pptx_from_scratch_stdlib(
    spec: dict[str, Any],
    out_pptx: Path,
    latin_font: str = "",
    ea_font: str = "",
) -> dict[str, Any]:
    """使用纯 Python 3 标准库从零生成完整合法 16:9 宽屏可编辑 .pptx。"""
    latin_font, ea_font, font_sub_note = _resolve_deck_fonts(latin_font, ea_font)
    slides = spec.get("slides", [])
    total = len(slides)
    lang = spec.get("language", "zh")
    palette = dict(DEFAULT_PALETTE)
    media_counter = [0]
    media_files: dict[str, bytes] = {}
    default_exts: set[str] = {"rels", "xml"}
    applied_slides: list[dict[str, Any]] = []

    files: dict[str, bytes] = {}
    files["ppt/theme/theme1.xml"] = _minimal_theme_xml(latin_font, ea_font, palette).encode("utf-8")
    files["ppt/slideMasters/slideMaster1.xml"] = _minimal_slide_master_xml().encode("utf-8")
    files["ppt/slideMasters/_rels/slideMaster1.xml.rels"] = _rels_xml([
        ("rId1", RT_SLIDE_LAYOUT, "../slideLayouts/slideLayout1.xml"),
        ("rId2", RT_SLIDE_LAYOUT, "../slideLayouts/slideLayout2.xml"),
        ("rId3", RT_THEME, "../theme/theme1.xml"),
    ]).encode("utf-8")
    files["ppt/slideLayouts/slideLayout1.xml"] = _minimal_slide_layout_xml("Title Slide", "title").encode("utf-8")
    files["ppt/slideLayouts/_rels/slideLayout1.xml.rels"] = _rels_xml([
        ("rId1", RT_SLIDE_MASTER, "../slideMasters/slideMaster1.xml"),
    ]).encode("utf-8")
    files["ppt/slideLayouts/slideLayout2.xml"] = _minimal_slide_layout_xml("Academic Content", "blank").encode("utf-8")
    files["ppt/slideLayouts/_rels/slideLayout2.xml.rels"] = _rels_xml([
        ("rId1", RT_SLIDE_MASTER, "../slideMasters/slideMaster1.xml"),
    ]).encode("utf-8")
    files["ppt/notesMasters/notesMaster1.xml"] = _minimal_notes_master_xml().encode("utf-8")
    files["ppt/notesMasters/_rels/notesMaster1.xml.rels"] = _rels_xml([
        ("rId1", RT_THEME, "../theme/theme1.xml"),
    ]).encode("utf-8")

    files["ppt/presProps.xml"] = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:presentationPr xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"/>'
    ).encode("utf-8")
    files["ppt/viewProps.xml"] = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:viewPr xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}"/>'
    ).encode("utf-8")
    files["ppt/tableStyles.xml"] = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><a:tblStyleLst xmlns:a="{A_NS}" def="{{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}}"/>'
    ).encode("utf-8")

    pres_rels: list[tuple[str, str, str]] = [
        ("rId1", RT_SLIDE_MASTER, "slideMasters/slideMaster1.xml"),
        ("rId2", RT_NOTES_MASTER, "notesMasters/notesMaster1.xml"),
        ("rId3", RT_PRES_PROPS, "presProps.xml"),
        ("rId4", RT_VIEW_PROPS, "viewProps.xml"),
        ("rId5", RT_THEME, "theme/theme1.xml"),
        ("rId6", RT_TABLE_STYLES, "tableStyles.xml"),
    ]
    sld_id_xmls: list[str] = []
    overrides: list[tuple[str, str]] = [
        ("/ppt/presentation.xml", "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"),
        ("/ppt/slideMasters/slideMaster1.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"),
        ("/ppt/slideLayouts/slideLayout1.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"),
        ("/ppt/slideLayouts/slideLayout2.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"),
        ("/ppt/notesMasters/notesMaster1.xml", CT_NOTES_MASTER),
        ("/ppt/theme/theme1.xml", "application/vnd.openxmlformats-officedocument.theme+xml"),
        ("/ppt/presProps.xml", "application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"),
        ("/ppt/viewProps.xml", "application/vnd.openxmlformats-officedocument.presentationml.viewProps+xml"),
        ("/ppt/tableStyles.xml", "application/vnd.openxmlformats-officedocument.presentationml.tableStyles+xml"),
        ("/docProps/core.xml", "application/vnd.openxmlformats-package.core-properties+xml"),
        ("/docProps/app.xml", "application/vnd.openxmlformats-officedocument.extended-properties+xml"),
    ]

    for idx, sl in enumerate(slides, 1):
        sl_xml, img_rels, app_meta = _build_slide_xml_and_media(
            sl, total, DEFAULT_SLIDE_CX, DEFAULT_SLIDE_CY,
            palette, latin_font, ea_font, lang,
            media_counter, media_files, default_exts, has_template_bg=False,
        )
        applied_slides.append(app_meta)
        layout_target = "../slideLayouts/slideLayout1.xml" if sl.get("role") == "cover" else "../slideLayouts/slideLayout2.xml"
        files[f"ppt/slides/slide{idx}.xml"] = sl_xml.encode("utf-8")
        s_rels = [
            ("rId1", RT_SLIDE_LAYOUT, layout_target),
            ("rId2", RT_NOTES_SLIDE, f"../notesSlides/notesSlide{idx}.xml"),
        ] + img_rels
        files[f"ppt/slides/_rels/slide{idx}.xml.rels"] = _rels_xml(s_rels).encode("utf-8")

        n_xml = _build_notes_slide_xml(sl.get("speaker_notes", ""), idx, latin_font, ea_font)
        files[f"ppt/notesSlides/notesSlide{idx}.xml"] = n_xml.encode("utf-8")
        files[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = _rels_xml([
            ("rId1", RT_NOTES_MASTER, "../notesMasters/notesMaster1.xml"),
            ("rId2", RT_SLIDE, f"../slides/slide{idx}.xml"),
        ]).encode("utf-8")

        rid = f"rIdSld{idx}"
        pres_rels.append((rid, RT_SLIDE, f"slides/slide{idx}.xml"))
        sld_id_xmls.append(f'<p:sldId id="{255 + idx}" r:id="{rid}"/>')
        overrides.append((f"/ppt/slides/slide{idx}.xml", CT_SLIDE))
        overrides.append((f"/ppt/notesSlides/notesSlide{idx}.xml", CT_NOTES_SLIDE))

    files.update(media_files)
    files["ppt/_rels/presentation.xml.rels"] = _rels_xml(pres_rels).encode("utf-8")
    files["ppt/presentation.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:presentation xmlns:a="{A_NS}" xmlns:r="{R_NS}" xmlns:p="{P_NS}" saveSubsetFonts="1">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        '<p:notesMasterIdLst><p:notesMasterId r:id="rId2"/></p:notesMasterIdLst>'
        f'<p:sldIdLst>{"".join(sld_id_xmls)}</p:sldIdLst>'
        f'<p:sldSz cx="{DEFAULT_SLIDE_CX}" cy="{DEFAULT_SLIDE_CY}"/>'
        '<p:notesSz cx="6858000" cy="9144000"/>'
        '<p:defaultTextStyle/>'
        '</p:presentation>'
    ).encode("utf-8")

    now = utc_now_iso()
    title_esc = escape(spec.get("paper_title") or "Academic Presentation")
    files["docProps/core.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f'<dc:title>{title_esc}</dc:title><dc:creator>paper-to-academic-ppt</dc:creator>'
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified>'
        '</cp:coreProperties>'
    ).encode("utf-8")
    files["docProps/app.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
        f'<Application>paper-to-academic-ppt</Application><Slides>{total}</Slides><Notes>{total}</Notes>'
        '</Properties>'
    ).encode("utf-8")
    files["_rels/.rels"] = _rels_xml([
        ("rId1", RT_OFFICE_DOC, "ppt/presentation.xml"),
        ("rId2", RT_CORE, "docProps/core.xml"),
        ("rId3", RT_EXT, "docProps/app.xml"),
    ]).encode("utf-8")

    ext_mime = {
        "rels": "application/vnd.openxmlformats-package.relationships+xml",
        "xml": "application/xml",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
    }
    defaults_xml = "".join(
        f'<Default Extension="{e}" ContentType="{ext_mime[e]}"/>'
        for e in sorted(default_exts) if e in ext_mime
    )
    overrides_xml = "".join(
        f'<Override PartName={quoteattr(pn)} ContentType={quoteattr(ct)}/>'
        for pn, ct in overrides
    )
    files["[Content_Types].xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{CT_NS}">{defaults_xml}{overrides_xml}</Types>'
    ).encode("utf-8")

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_pptx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname in sorted(files.keys()):
            zf.writestr(arcname, files[arcname])

    return {
        "backend": "stdlib_openxml",
        "template_inherited": False,
        "slide_size_emu": {"cx": DEFAULT_SLIDE_CX, "cy": DEFAULT_SLIDE_CY},
        "fonts_used": [latin_font, ea_font],
        "font_substitution_note": font_sub_note,
        "embedded_images": len(media_files),
        "applied_slides": applied_slides,
    }


def _extract_template_theme(files: dict[str, bytes]) -> tuple[dict[str, str], str, str, str, str]:
    """从模板 ZIP 字典读取主题色、主次字体、标题版式路径与内容版式路径。"""
    palette = dict(DEFAULT_PALETTE)
    latin_font = DEFAULT_LATIN_FONT
    ea_font = DEFAULT_EA_FONT
    ns = {"a": A_NS, "p": P_NS}

    theme_keys = sorted(k for k in files if re.match(r"^ppt/theme/theme\d+\.xml$", k))
    if theme_keys:
        troot = ET.fromstring(files[theme_keys[0]])
        clr = troot.find(".//a:clrScheme", ns)
        if clr is not None:
            def _pick(tag: str) -> str:
                n = clr.find(f"a:{tag}", ns)
                if n is None:
                    return ""
                srgb = n.find("a:srgbClr", ns)
                if srgb is not None and srgb.attrib.get("val"):
                    return srgb.attrib["val"].upper()
                sysc = n.find("a:sysClr", ns)
                if sysc is not None and sysc.attrib.get("lastClr"):
                    return sysc.attrib["lastClr"].upper()
                return ""
            if _pick("accent1"):
                palette["primary"] = _pick("accent1")
            if _pick("accent2"):
                palette["accent"] = _pick("accent2")
            if _pick("dk1"):
                palette["text"] = _pick("dk1")
            if _pick("lt1"):
                palette["bg"] = _pick("lt1")
            if _pick("lt2"):
                palette["card"] = _pick("lt2")
        fsc = troot.find(".//a:fontScheme", ns)
        if fsc is not None:
            mn = fsc.find("a:minorFont", ns)
            if mn is not None:
                l = mn.find("a:latin", ns)
                e = mn.find("a:ea", ns)
                if l is not None and l.attrib.get("typeface"):
                    latin_font = l.attrib["typeface"]
                if e is not None and e.attrib.get("typeface"):
                    ea_font = e.attrib["typeface"]

    layout_keys = sorted(k for k in files if re.match(r"^ppt/slideLayouts/slideLayout\d+\.xml$", k))
    title_layout = layout_keys[0] if layout_keys else "ppt/slideLayouts/slideLayout1.xml"
    body_layout = layout_keys[0] if layout_keys else "ppt/slideLayouts/slideLayout1.xml"
    for lk in layout_keys:
        try:
            lroot = ET.fromstring(files[lk])
            lt = lroot.attrib.get("type", "").lower()
            if lt in ("title", "ctrtitle"):
                title_layout = lk
            elif lt in ("blank", "obj", "tx", "titleonly"):
                body_layout = lk
        except Exception:
            continue
    return palette, latin_font, ea_font, title_layout, body_layout


def _write_pptx_inherit_template_stdlib(
    template_path: Path,
    spec: dict[str, Any],
    out_pptx: Path,
) -> dict[str, Any]:
    """纯标准库 OpenXML 模板继承：保留模板母版/版式/主题/docProps，替换幻灯片内容。"""
    with zipfile.ZipFile(template_path, "r") as zf:
        files: dict[str, bytes] = {name: zf.read(name) for name in zf.namelist()}

    # 移除模板中原有示例 slide / notesSlide（保留母版/版式/主题/媒体等核心资产）
    old_slide_parts = {
        k for k in files
        if re.match(r"^ppt/slides/slide\d+\.xml$", k)
        or re.match(r"^ppt/slides/_rels/slide\d+\.xml\.rels$", k)
        or re.match(r"^ppt/notesSlides/notesSlide\d+\.xml$", k)
        or re.match(r"^ppt/notesSlides/_rels/notesSlide\d+\.xml\.rels$", k)
    }
    for k in old_slide_parts:
        files.pop(k, None)

    palette, tpl_latin, tpl_ea, title_layout, body_layout = _extract_template_theme(files)
    latin_font, ea_font, font_sub_note = _resolve_deck_fonts(tpl_latin, tpl_ea)
    pres_root = ET.fromstring(files["ppt/presentation.xml"])
    ns = {"p": P_NS, "a": A_NS, "r": R_NS}
    sld_sz = pres_root.find("p:sldSz", ns)
    cx = int(sld_sz.attrib.get("cx", str(DEFAULT_SLIDE_CX))) if sld_sz is not None else DEFAULT_SLIDE_CX
    cy = int(sld_sz.attrib.get("cy", str(DEFAULT_SLIDE_CY))) if sld_sz is not None else DEFAULT_SLIDE_CY

    # 检查并补齐 notesMaster1.xml（若模板原本无 notesMaster）
    has_notes_master = any(re.match(r"^ppt/notesMasters/notesMaster\d+\.xml$", k) for k in files)
    notes_master_part = sorted(
        k for k in files if re.match(r"^ppt/notesMasters/notesMaster\d+\.xml$", k)
    )[0] if has_notes_master else "ppt/notesMasters/notesMaster1.xml"
    if not has_notes_master:
        files[notes_master_part] = _minimal_notes_master_xml().encode("utf-8")
        theme_keys = sorted(k for k in files if re.match(r"^ppt/theme/theme\d+\.xml$", k))
        t_rel = f"../theme/{Path(theme_keys[0]).name}" if theme_keys else "../theme/theme1.xml"
        files["ppt/notesMasters/_rels/notesMaster1.xml.rels"] = _rels_xml([
            ("rId1", RT_THEME, t_rel),
        ]).encode("utf-8")

    # 解析现有 presentation.xml.rels（去掉旧 slide 与旧 notesSlide 引用）
    pres_rels_raw = ET.fromstring(files["ppt/_rels/presentation.xml.rels"])
    kept_rels: list[tuple[str, str, str]] = []
    used_rids: set[str] = set()
    notes_master_rid = ""
    for rel in pres_rels_raw:
        rid = rel.attrib.get("Id", "")
        rtype = rel.attrib.get("Type", "")
        target = rel.attrib.get("Target", "")
        if rtype in (RT_SLIDE, RT_NOTES_SLIDE):
            continue
        if rtype == RT_NOTES_MASTER:
            notes_master_rid = rid
        kept_rels.append((rid, rtype, target))
        used_rids.add(rid)

    def alloc_rid(prefix: str = "rIdSld") -> str:
        n = 1
        while f"{prefix}{n}" in used_rids:
            n += 1
        r = f"{prefix}{n}"
        used_rids.add(r)
        return r

    if not notes_master_rid:
        notes_master_rid = alloc_rid("rIdNM")
        kept_rels.append((notes_master_rid, RT_NOTES_MASTER, notes_master_part.replace("ppt/", "", 1)))

    # 收集媒体编号避免覆盖模板既有媒体
    existing_media_nums = [
        int(m.group(1))
        for k in files
        for m in [re.match(r"^ppt/media/image(\d+)\.", k)]
        if m
    ]
    media_counter = [max(existing_media_nums, default=0)]
    media_files: dict[str, bytes] = {}
    default_exts: set[str] = set()

    slides = spec.get("slides", [])
    total = len(slides)
    lang = spec.get("language", "zh")
    applied_slides: list[dict[str, Any]] = []
    new_sld_ids: list[str] = []
    new_overrides: list[tuple[str, str]] = []

    for idx, sl in enumerate(slides, 1):
        sl_xml, img_rels, app_meta = _build_slide_xml_and_media(
            sl, total, cx, cy, palette, latin_font, ea_font, lang,
            media_counter, media_files, default_exts, has_template_bg=True,
        )
        applied_slides.append(app_meta)
        chosen_layout = title_layout if sl.get("role") == "cover" else body_layout
        layout_rel_target = posixpath.relpath(chosen_layout, "ppt/slides")
        files[f"ppt/slides/slide{idx}.xml"] = sl_xml.encode("utf-8")
        files[f"ppt/slides/_rels/slide{idx}.xml.rels"] = _rels_xml([
            ("rId1", RT_SLIDE_LAYOUT, layout_rel_target),
            ("rId2", RT_NOTES_SLIDE, f"../notesSlides/notesSlide{idx}.xml"),
        ] + img_rels).encode("utf-8")

        files[f"ppt/notesSlides/notesSlide{idx}.xml"] = _build_notes_slide_xml(
            sl.get("speaker_notes", ""), idx, latin_font, ea_font
        ).encode("utf-8")
        files[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = _rels_xml([
            ("rId1", RT_NOTES_MASTER, posixpath.relpath(notes_master_part, "ppt/notesSlides")),
            ("rId2", RT_SLIDE, f"../slides/slide{idx}.xml"),
        ]).encode("utf-8")

        srid = alloc_rid("rIdSld")
        kept_rels.append((srid, RT_SLIDE, f"slides/slide{idx}.xml"))
        new_sld_ids.append(f'<p:sldId id="{255 + idx}" r:id="{srid}"/>')
        new_overrides.append((f"/ppt/slides/slide{idx}.xml", CT_SLIDE))
        new_overrides.append((f"/ppt/notesSlides/notesSlide{idx}.xml", CT_NOTES_SLIDE))

    files.update(media_files)
    files["ppt/_rels/presentation.xml.rels"] = _rels_xml(kept_rels).encode("utf-8")

    # 精确替换 presentation.xml 的 <p:sldIdLst>（保留原有命名空间与前缀！）
    pres_txt = files["ppt/presentation.xml"].decode("utf-8")
    new_lst_xml = f'<p:sldIdLst>{"".join(new_sld_ids)}</p:sldIdLst>'
    if re.search(r"<p:sldIdLst\b[^>]*/>", pres_txt):
        pres_txt = re.sub(r"<p:sldIdLst\b[^>]*/>", new_lst_xml, pres_txt, count=1)
    elif re.search(r"<p:sldIdLst\b[^>]*>.*?</p:sldIdLst>", pres_txt, re.S):
        pres_txt = re.sub(r"<p:sldIdLst\b[^>]*>.*?</p:sldIdLst>", new_lst_xml, pres_txt, count=1, flags=re.S)
    else:
        pres_txt = pres_txt.replace("</p:sldMasterIdLst>", f"</p:sldMasterIdLst>{new_lst_xml}", 1)
    if not has_notes_master and "notesMasterIdLst" not in pres_txt:
        nm_xml = f'<p:notesMasterIdLst><p:notesMasterId r:id="{notes_master_rid}"/></p:notesMasterIdLst>'
        pres_txt = pres_txt.replace("<p:sldIdLst>", f"{nm_xml}<p:sldIdLst>", 1)
    # 校验 XML 合法性
    ET.fromstring(pres_txt.encode("utf-8"))
    files["ppt/presentation.xml"] = pres_txt.encode("utf-8")

    # 更新 [Content_Types].xml（清理旧 slide/notesSlide override，补齐新增 override 与图片 Default）
    ct_root = ET.fromstring(files["[Content_Types].xml"])
    existing_defaults: dict[str, str] = {}
    kept_overrides: list[tuple[str, str]] = []
    for child in ct_root:
        tag = child.tag.split("}")[-1]
        if tag == "Default":
            existing_defaults[child.attrib["Extension"].lower()] = child.attrib["ContentType"]
        elif tag == "Override":
            pn = child.attrib.get("PartName", "")
            if re.match(r"^/ppt/(?:slides/slide|notesSlides/notesSlide)\d+\.xml$", pn):
                continue
            kept_overrides.append((pn, child.attrib.get("ContentType", "")))
    if not has_notes_master:
        pn_nm = "/" + notes_master_part
        if all(p != pn_nm for p, _ in kept_overrides):
            kept_overrides.append((pn_nm, CT_NOTES_MASTER))
    for ext in default_exts:
        if ext == "png" and "png" not in existing_defaults:
            existing_defaults["png"] = "image/png"
        elif ext in ("jpg", "jpeg") and ext not in existing_defaults:
            existing_defaults[ext] = "image/jpeg"
    kept_overrides.extend(new_overrides)
    ct_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<Types xmlns="{CT_NS}">'
        + "".join(f'<Default Extension={quoteattr(e)} ContentType={quoteattr(ct)}/>' for e, ct in sorted(existing_defaults.items()))
        + "".join(f'<Override PartName={quoteattr(pn)} ContentType={quoteattr(ct)}/>' for pn, ct in kept_overrides)
        + "</Types>"
    )
    ET.fromstring(ct_xml.encode("utf-8"))
    files["[Content_Types].xml"] = ct_xml.encode("utf-8")

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_pptx, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname in sorted(files.keys()):
            zf.writestr(arcname, files[arcname])

    return {
        "backend": "stdlib_openxml_template_inherit",
        "template_inherited": True,
        "template_path": str(template_path),
        "title_layout": title_layout,
        "body_layout": body_layout,
        "slide_size_emu": {"cx": cx, "cy": cy},
        "fonts_used": [latin_font, ea_font],
        "font_substitution_note": font_sub_note,
        "embedded_images": len(media_files),
        "applied_slides": applied_slides,
    }


def _apply_run_rpr_fonts(run: Any, latin_font: str, ea_font: str, lang_attr: str = "zh-CN") -> None:
    """为 python-pptx Run 按严格 OOXML schema 顺序写入 a:latin / a:ea / a:cs（保证 a:solidFill 在前）。"""
    from pptx.oxml.ns import qn  # type: ignore
    from pptx.oxml.xmlchemy import OxmlElement  # type: ignore

    rPr = run._r.get_or_add_rPr()
    rPr.set("lang", lang_attr)
    rPr.set("dirty", "0")

    for tag in ("a:latin", "a:ea", "a:cs"):
        for old in list(rPr.findall(qn(tag))):
            rPr.remove(old)

    def _insert_ordered(el: Any, local_name: str) -> None:
        weight = _RPR_ORDER.get(local_name, 95)
        insert_pos = len(rPr)
        for i, child in enumerate(list(rPr)):
            cname = child.tag.split("}")[-1]
            if _RPR_ORDER.get(cname, 95) > weight:
                insert_pos = i
                break
        rPr.insert(insert_pos, el)

    latin_el = OxmlElement("a:latin")
    latin_el.set("typeface", latin_font)
    _insert_ordered(latin_el, "latin")

    ea_el = OxmlElement("a:ea")
    ea_el.set("typeface", ea_font)
    _insert_ordered(ea_el, "ea")

    cs_el = OxmlElement("a:cs")
    cs_el.set("typeface", latin_font)
    _insert_ordered(cs_el, "cs")


def _pptx_set_shape_border(shape: Any, color_hex: str | None, width_pt: float = 0.8) -> None:
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.util import Pt  # type: ignore

    if not color_hex:
        shape.line.fill.background()
        return
    h = _hex(color_hex, "CBD5E1")
    shape.line.color.rgb = RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))
    shape.line.width = Pt(width_pt)


def _pptx_set_cell_borders(cell: Any, top: tuple[str, float] | None, bottom: tuple[str, float] | None) -> None:
    """在 python-pptx 表格单元格 <a:tcPr> 中按 schema 顺序设置学术三线表横线（无竖线）。"""
    from pptx.oxml.ns import qn  # type: ignore
    from pptx.oxml.xmlchemy import OxmlElement  # type: ignore

    tcPr = cell._tc.get_or_add_tcPr()
    for tag in ("a:lnL", "a:lnR", "a:lnT", "a:lnB"):
        for old in list(tcPr.findall(qn(tag))):
            tcPr.remove(old)

    def _mk_ln(tag: str, spec_b: tuple[str, float] | None) -> Any:
        ln = OxmlElement(tag)
        if spec_b is None:
            ln.set("w", "0")
            ln.append(OxmlElement("a:noFill"))
        else:
            clr_h, pt_w = spec_b
            ln.set("w", str(int(round(pt_w * EMU_PER_PT))))
            sf = OxmlElement("a:solidFill")
            sc = OxmlElement("a:srgbClr")
            sc.set("val", _hex(clr_h, "1B365D"))
            sf.append(sc)
            ln.append(sf)
        return ln

    # a:lnL/lnR/lnT/lnB 必须插入在 a:solidFill 等填充元素之前
    fill_tags = {"noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill"}
    ins_idx = 0
    for i, ch in enumerate(list(tcPr)):
        if ch.tag.split("}")[-1] in fill_tags:
            ins_idx = i
            break
        ins_idx = i + 1
    for offset, (tg, sp_b) in enumerate((("a:lnL", None), ("a:lnR", None), ("a:lnT", top), ("a:lnB", bottom))):
        tcPr.insert(ins_idx + offset, _mk_ln(tg, sp_b))


def _try_write_pptx_python_pptx(
    spec: dict[str, Any],
    out_pptx: Path,
    template_path: Path | None = None,
) -> dict[str, Any]:
    """原生 python-pptx 高保真学术排版后端（与 stdlib 引擎视觉全量对齐，双字体严格排序）。"""
    from pptx import Presentation  # type: ignore
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.shapes import MSO_SHAPE  # type: ignore
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore
    from pptx.util import Pt  # type: ignore

    has_tpl = bool(template_path and template_path.exists())
    tpl_latin = ""
    tpl_ea = ""
    palette = dict(DEFAULT_PALETTE)
    if has_tpl and template_path is not None:
        try:
            with zipfile.ZipFile(template_path, "r") as zf:
                t_files = {n: zf.read(n) for n in zf.namelist() if n.startswith("ppt/theme/") or n.startswith("ppt/slideLayouts/")}
            palette, tpl_latin, tpl_ea, _, _ = _extract_template_theme(t_files)
        except Exception:
            pass
    latin_font, ea_font, font_sub_note = _resolve_deck_fonts(tpl_latin, tpl_ea)

    prs = Presentation(str(template_path)) if has_tpl else Presentation()
    if not has_tpl:
        prs.slide_width = DEFAULT_SLIDE_CX
        prs.slide_height = DEFAULT_SLIDE_CY

    try:
        prs.core_properties.title = spec.get("paper_title") or "Academic Presentation"
        prs.core_properties.author = "paper-to-academic-ppt"
    except Exception:
        pass

    # 若模板含旧示例页，安全移除 sldIdLst 与对应关系（保留母版与主题）
    if has_tpl and len(prs.slides) > 0:
        sld_lst = prs.slides._sldIdLst
        for sld_id in list(sld_lst):
            rid = getattr(sld_id, "rId", None) or sld_id.get(f"{{{R_NS}}}id")
            if rid and rid in prs.part.rels:
                try:
                    prs.part.drop_rel(rid)
                except KeyError:
                    pass
            sld_lst.remove(sld_id)

    if len(prs.slide_layouts) == 0:
        raise RuntimeError("模板不包含任何 slideLayout")

    title_layout = prs.slide_layouts[0]
    blank_layout = prs.slide_layouts[-1]
    best_blank_score = -100
    for lay in prs.slide_layouts:
        lname = (lay.name or "").lower()
        score = 0
        if "blank" in lname or "空白" in lname:
            score += 50
        if "title only" in lname or "仅标题" in lname:
            score += 20
        try:
            ph_cnt = len(list(lay.placeholders))
            score -= ph_cnt * 3
        except Exception:
            pass
        if score > best_blank_score:
            best_blank_score = score
            blank_layout = lay

    def rgb(hx: str) -> RGBColor:
        h = _hex(hx, "1F2937")
        return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))

    def _align(code: str) -> Any:
        return {"ctr": PP_ALIGN.CENTER, "r": PP_ALIGN.RIGHT}.get(code, PP_ALIGN.LEFT)

    def _anchor(code: str) -> Any:
        return {"ctr": MSO_ANCHOR.MIDDLE, "b": MSO_ANCHOR.BOTTOM}.get(code, MSO_ANCHOR.TOP)

    W = prs.slide_width / EMU_PER_PT
    H = prs.slide_height / EMU_PER_PT
    sx, sy = W / 960.0, H / 540.0
    lang = spec.get("language", "zh")
    slides_list = spec.get("slides", [])
    total = len(slides_list)
    applied_slides: list[dict[str, Any]] = []
    img_count = 0

    def add_rect(slide: Any, name: str, x: float, y: float, w: float, h: float, fill: str | None = None, border: str | None = None, border_pt: float = 0.8, rounded: bool = False) -> Any:
        st = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
        sh = slide.shapes.add_shape(st, _pt_to_emu(x), _pt_to_emu(y), _pt_to_emu(w), _pt_to_emu(h))
        sh.name = name
        if rounded:
            try:
                sh.adjustments[0] = 0.06
            except Exception:
                pass
        if fill:
            sh.fill.solid()
            sh.fill.fore_color.rgb = rgb(fill)
        else:
            sh.fill.background()
        _pptx_set_shape_border(sh, border, border_pt)
        sh.shadow.inherit = False
        return sh

    def add_text_box(
        slide: Any, name: str, x: float, y: float, w: float, h: float,
        paras: list[dict[str, Any]], anchor: str = "t",
        pad_lr: float = 4, pad_tb: float = 2,
        fill: str | None = None, border: str | None = None,
    ) -> Any:
        tb = slide.shapes.add_textbox(_pt_to_emu(x), _pt_to_emu(y), _pt_to_emu(w), _pt_to_emu(h))
        tb.name = name
        if fill:
            tb.fill.solid()
            tb.fill.fore_color.rgb = rgb(fill)
        else:
            tb.fill.background()
        if border:
            _pptx_set_shape_border(tb, border, 0.8)
        else:
            tb.line.fill.background()
        tf = tb.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = _anchor(anchor)
        tf.margin_left = _pt_to_emu(pad_lr)
        tf.margin_right = _pt_to_emu(pad_lr)
        tf.margin_top = _pt_to_emu(pad_tb)
        tf.margin_bottom = _pt_to_emu(pad_tb)
        for pi, pspec in enumerate(paras):
            p = tf.paragraphs[0] if pi == 0 else tf.add_paragraph()
            p.alignment = _align(pspec.get("align", "l"))
            p.space_after = Pt(pspec.get("space_after_pt", 3))
            p.line_spacing = pspec.get("line_spacing", 1.18)
            for rspec in pspec.get("runs", []):
                r = p.add_run()
                txt = str(rspec.get("text", ""))
                r.text = txt
                r.font.size = Pt(float(rspec.get("size_pt", 12)))
                r.font.bold = bool(rspec.get("bold"))
                r.font.italic = bool(rspec.get("italic"))
                # 先写 a:solidFill，再按 schema 顺序插入 a:latin / a:ea / a:cs！
                r.font.color.rgb = rgb(rspec.get("color", palette["text"]))
                _apply_run_rpr_fonts(r, latin_font, ea_font, _pick_lang_attr(txt))
        return tb

    def add_three_line_table(slide: Any, x: float, y: float, w: float, h: float, table_data: dict[str, Any]) -> None:
        headers = [str(c) for c in (table_data.get("headers") or [])][:5]
        rows = [[str(c) for c in r][:len(headers)] for r in (table_data.get("rows") or [])][:6]
        if not headers or not rows:
            return
        n_rows, n_cols = len(rows) + 1, len(headers)
        row_h_pt = max(24.0, min(36.0, h / max(n_rows, 1)))
        gf = slide.shapes.add_table(n_rows, n_cols, _pt_to_emu(x), _pt_to_emu(y), _pt_to_emu(w), _pt_to_emu(row_h_pt * n_rows))
        gf.name = "AcademicThreeLineTable"
        tbl = gf.table
        # 清理默认 PowerPoint 蓝主题样式标记，避免覆写三线配色
        tbl_pr = tbl._tbl.tblPr
        if tbl_pr is not None:
            for attr in ("firstRow", "bandRow", "firstCol", "lastCol", "lastRow", "bandCol"):
                tbl_pr.set(attr, "1" if attr == "firstRow" else "0")
            for ch in list(tbl_pr):
                if ch.tag.split("}")[-1] == "tableStyleId":
                    tbl_pr.remove(ch)
        col_w_emu = _pt_to_emu(w / n_cols)
        for ci in range(n_cols):
            tbl.columns[ci].width = col_w_emu
        max_cell_len = max((len(c) for r in ([headers] + rows) for c in r), default=8)
        est_sz = 11.0 if (max_cell_len <= 18 and n_cols <= 4) else (10.5 if max_cell_len <= 24 else TABLE_FONT_FLOOR_PT)
        all_rows = [headers] + rows
        for ri, rvals in enumerate(all_rows):
            is_hdr = ri == 0
            is_last = ri == len(all_rows) - 1
            tbl.rows[ri].height = _pt_to_emu(row_h_pt)
            fill_h = palette["table_hdr"] if is_hdr else (palette["table_alt"] if ri % 2 == 0 else "FFFFFF")
            top_b = (palette["primary"], 1.5) if is_hdr else ((palette["primary"], 1.0) if ri == 1 else (palette["rule_soft"], 0.5))
            bot_b = (palette["primary"], 1.0) if is_hdr else ((palette["primary"], 1.5) if is_last else (palette["rule_soft"], 0.5))
            for ci, val in enumerate(rvals):
                cell = tbl.cell(ri, ci)
                cell.fill.solid()
                cell.fill.fore_color.rgb = rgb(fill_h)
                _pptx_set_cell_borders(cell, top_b, bot_b)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                cell.margin_left = _pt_to_emu(5)
                cell.margin_right = _pt_to_emu(5)
                cell.margin_top = _pt_to_emu(3)
                cell.margin_bottom = _pt_to_emu(3)
                tf = cell.text_frame
                tf.word_wrap = True
                p = tf.paragraphs[0]
                p.alignment = PP_ALIGN.LEFT if ci == 0 else PP_ALIGN.CENTER
                r = p.add_run()
                r.text = val
                r.font.size = Pt(est_sz)
                r.font.bold = is_hdr
                r.font.color.rgb = rgb(palette["primary"] if is_hdr else palette["text"])
                _apply_run_rpr_fonts(r, latin_font, ea_font, _pick_lang_attr(val))

    def add_optional_chart(slide: Any, x: float, y: float, w: float, h: float, chart_data_spec: dict[str, Any]) -> bool:
        try:
            from pptx.chart.data import CategoryChartData  # type: ignore
            from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION  # type: ignore
            cats = [str(c) for c in (chart_data_spec.get("categories") or [])]
            series_list = chart_data_spec.get("series") or []
            if not cats or not series_list:
                return False
            cd = CategoryChartData()
            cd.categories = cats
            for s_item in series_list:
                cd.add_series(str(s_item.get("name", "Series")), [float(v) for v in (s_item.get("values") or [])])
            ctype_map = {
                "COLUMN_CLUSTERED": XL_CHART_TYPE.COLUMN_CLUSTERED,
                "BAR_CLUSTERED": XL_CHART_TYPE.BAR_CLUSTERED,
                "LINE": XL_CHART_TYPE.LINE_MARKERS,
            }
            ctype = ctype_map.get(str(chart_data_spec.get("chart_type", "COLUMN_CLUSTERED")).upper(), XL_CHART_TYPE.COLUMN_CLUSTERED)
            cf = slide.shapes.add_chart(ctype, _pt_to_emu(x), _pt_to_emu(y), _pt_to_emu(w), _pt_to_emu(h), cd)
            cf.name = "AcademicChart"
            ch = cf.chart
            ch.has_legend = len(series_list) > 1
            if ch.has_legend:
                ch.legend.position = XL_LEGEND_POSITION.TOP
                ch.legend.font.size = Pt(9.5)
            ch.has_title = bool(chart_data_spec.get("title"))
            if ch.has_title:
                ch.chart_title.text_frame.text = str(chart_data_spec["title"])
                for r in ch.chart_title.text_frame.paragraphs[0].runs:
                    r.font.size = Pt(11)
                    r.font.bold = True
                    r.font.color.rgb = rgb(palette["primary"])
                    _apply_run_rpr_fonts(r, latin_font, ea_font, _pick_lang_attr(r.text))
            ch.plots[0].has_data_labels = True
            return True
        except Exception:
            return False

    for sl in slides_list:
        role = sl.get("role", "result")
        role_label = sl.get("role_label", role.upper())
        is_cover = role == "cover"
        layout = title_layout if is_cover else blank_layout
        slide = prs.slides.add_slide(layout)
        ev0 = (sl.get("evidence_refs") or [{}])[0]
        snum = int(sl.get("slide_number", 1))
        title = sl.get("title", "")
        meta: dict[str, Any] = {
            "slide_number": snum,
            "role": role,
            "title_font_pt": None,
            "body_font_pt": None,
            "font_shrunk": False,
            "embedded_image": "",
            "used_placeholder": False,
        }

        if is_cover:
            if not has_tpl:
                add_rect(slide, "CoverBg", 0, 0, W, H, fill=palette["primary"])
                title_clr = "FFFFFF"
                sub_clr = palette["cover_sub"]
            else:
                add_rect(slide, "CoverAccentBar", 0, 0, 14 * sx, H, fill=palette["accent"])
                title_clr = palette["primary"]
                sub_clr = palette["muted"]

            # 检查能否安全使用模板封面占位符（仍确保写入双字体 + 颜色）
            used_ph = False
            if has_tpl:
                try:
                    tph = slide.shapes.title
                except Exception:
                    tph = None
                if tph is not None:
                    try:
                        tsz, shrunk = _fit_font_size(title, 800 * sx, 160 * sy, 30.0, 20.0, 1.2)
                        tph.text = ""
                        tp = tph.text_frame.paragraphs[0]
                        tr = tp.add_run()
                        tr.text = title
                        tr.font.size = Pt(tsz)
                        tr.font.bold = True
                        tr.font.color.rgb = rgb(title_clr)
                        _apply_run_rpr_fonts(tr, latin_font, ea_font, _pick_lang_attr(title))
                        meta["title_font_pt"] = tsz
                        meta["font_shrunk"] = shrunk
                        used_ph = True
                        sub_txt = sl.get("subtitle", "")
                        if sl.get("meta_line"):
                            sub_txt = (sub_txt + "\n" + sl["meta_line"]).strip()
                        for ph in list(slide.placeholders):
                            try:
                                pf_type = ph.placeholder_format.type
                                pf_idx = ph.placeholder_format.idx
                            except Exception:
                                continue
                            if pf_idx == 1 or pf_type in (2, 4):
                                ph.text = ""
                                for li, ln_s in enumerate(sub_txt.splitlines()):
                                    sp_p = ph.text_frame.paragraphs[0] if li == 0 else ph.text_frame.add_paragraph()
                                    sr = sp_p.add_run()
                                    sr.text = ln_s
                                    sr.font.size = Pt(14 if li == 0 else 12)
                                    sr.font.color.rgb = rgb(sub_clr)
                                    _apply_run_rpr_fonts(sr, latin_font, ea_font, _pick_lang_attr(ln_s))
                                break
                    except Exception:
                        used_ph = False
            if not used_ph:
                # 清理空白占位符避免重叠
                for sp in list(slide.shapes):
                    if sp.is_placeholder:
                        try:
                            el = sp._element
                            if el.getparent() is not None:
                                el.getparent().remove(el)
                        except Exception:
                            pass
                add_rect(slide, "CoverTopBar", 60 * sx, 92 * sy, 120 * sx, 5 * sy, fill=palette["accent"])
                add_text_box(
                    slide, "CoverBadge", 60 * sx, 108 * sy, 220 * sx, 28 * sy,
                    [{"align": "ctr", "runs": [{"text": role_label, "size_pt": 11, "bold": True, "color": "FFFFFF"}]}],
                    anchor="ctr", fill=palette["accent"],
                )
                tsz, shrunk = _fit_font_size(title, 820 * sx, 165 * sy, 30.0, 20.0, 1.22)
                meta["title_font_pt"] = tsz
                meta["font_shrunk"] = shrunk
                add_text_box(
                    slide, "CoverTitle", 60 * sx, 155 * sy, 820 * sx, 165 * sy,
                    [{"space_after_pt": 6, "line_spacing": 1.22, "runs": [{"text": title, "size_pt": tsz, "bold": True, "color": title_clr}]}],
                )
                sub = sl.get("subtitle", "")
                if sub:
                    ssz, _ = _fit_font_size(sub, 820 * sx, 64 * sy, 16.0, 11.0)
                    add_text_box(slide, "CoverAuthors", 60 * sx, 338 * sy, 820 * sx, 60 * sy, [{"runs": [{"text": sub, "size_pt": ssz, "color": sub_clr}]}])
                meta_ln = sl.get("meta_line", "")
                if meta_ln:
                    add_text_box(slide, "CoverMeta", 60 * sx, 418 * sy, 820 * sx, 34 * sy, [{"runs": [{"text": meta_ln, "size_pt": 12, "color": sub_clr}]}], anchor="ctr")
            src_hint = (
                f"证据溯源：{ev0.get('source_file', '')}  |  全部页级主张与数值映射见 evidence_map.csv"
                if lang == "zh"
                else f"Source: {ev0.get('source_file', '')}  |  Full claim-to-source trace in evidence_map.csv"
            )
            add_text_box(slide, "CoverFooter", 60 * sx, H - 52 * sy, 840 * sx, 28 * sy, [{"runs": [{"text": src_hint, "size_pt": 9.5, "color": sub_clr}]}], anchor="ctr")
            meta["used_placeholder"] = used_ph
            applied_slides.append(meta)
        else:
            # 清理空占位符（保护页脚 15、页码 13、页眉 14、日期 16！）
            for sp in list(slide.shapes):
                if sp.is_placeholder:
                    try:
                        pht = sp.placeholder_format.type
                        if int(pht) in (13, 14, 15, 16):
                            continue
                    except Exception:
                        pass
                    try:
                        el = sp._element
                        if el.getparent() is not None:
                            el.getparent().remove(el)
                    except Exception:
                        pass

            if not has_tpl:
                add_rect(slide, "SlideBg", 0, 0, W, H, fill=palette["bg"])
            add_rect(slide, "TopBar", 0, 0, W, 6 * sy, fill=palette["primary"])
            add_rect(slide, "TopAccent", 0, 0, 190 * sx, 6 * sy, fill=palette["accent"])

            badge_bg = palette["warn_fg"] if role == "limitation" else (palette["primary"] if role in ("conclusion", "qa") else palette["accent"])
            add_text_box(
                slide, "RoleBadge", 44 * sx, 16 * sy, 134 * sx, 22 * sy,
                [{"align": "ctr", "runs": [{"text": role_label, "size_pt": 9.5, "bold": True, "color": "FFFFFF"}]}],
                anchor="ctr", pad_lr=2, pad_tb=1, fill=badge_bg,
            )
            if ev0.get("section"):
                add_text_box(
                    slide, "DeckHeaderTag", 610 * sx, 16 * sy, 306 * sx, 22 * sy,
                    [{"align": "r", "runs": [{"text": str(ev0["section"])[:28], "size_pt": 9.0, "color": palette["muted"]}]}],
                    anchor="ctr",
                )
            tsz, t_shrunk = _fit_font_size(title, 872 * sx, 56 * sy, 21.5, 14.0, 1.18)
            meta["title_font_pt"] = tsz
            meta["font_shrunk"] = t_shrunk
            add_text_box(
                slide, "ActionTitle", 44 * sx, 42 * sy, 872 * sx, 56 * sy,
                [{"space_after_pt": 0, "line_spacing": 1.16, "runs": [{"text": title, "size_pt": tsz, "bold": True, "color": palette["primary"]}]}],
            )
            add_rect(slide, "TitleDivider", 44 * sx, 102 * sy, 872 * sx, 1.5 * sy, fill=palette["border"])

            kpi_cards = sl.get("kpi_cards") or []
            pipeline_steps = sl.get("pipeline_steps") or []
            table_data = sl.get("table_data")
            chart_data = sl.get("chart_data")
            visual = sl.get("visual")
            bullets = sl.get("bullets", [])
            cur_y = 118 * sy
            max_bottom = 478 * sy

            if kpi_cards and not table_data:
                kc = kpi_cards[:4]
                gap = 12 * sx
                cw = (872 * sx - gap * (len(kc) - 1)) / len(kc)
                ch = 68 * sy
                for ki, kcard in enumerate(kc):
                    kx = 44 * sx + ki * (cw + gap)
                    bar_clr = palette["accent"] if ki % 2 == 0 else palette["primary"]
                    add_rect(slide, f"KpiCard_{ki + 1}", kx, cur_y, cw, ch, fill="FFFFFF", border=palette["border"], rounded=True)
                    add_rect(slide, f"KpiAccent_{ki + 1}", kx, cur_y, 5 * sx, ch, fill=bar_clr)
                    kval = str(kcard.get("value", ""))
                    klbl = str(kcard.get("label", ""))
                    vsz, _ = _fit_font_size(kval, cw - 18 * sx, 38 * sy, 21.0, 14.0, 1.1)
                    add_text_box(slide, "KpiValue", kx + 12 * sx, cur_y + 8 * sy, cw - 18 * sx, 34 * sy, [{"runs": [{"text": kval, "size_pt": vsz, "bold": True, "color": bar_clr}]}], anchor="ctr")
                    add_text_box(slide, "KpiLabel", kx + 12 * sx, cur_y + 42 * sy, cw - 18 * sx, 20 * sy, [{"runs": [{"text": klbl, "size_pt": 9.5, "bold": True, "color": palette["muted"]}]}], anchor="ctr")
                cur_y += ch + 14 * sy

            if pipeline_steps and not visual and not table_data:
                ps = pipeline_steps[:4]
                arrow_w = 22 * sx
                cw = (872 * sx - arrow_w * (len(ps) - 1)) / len(ps)
                ch = 96 * sy
                for pi, st in enumerate(ps):
                    px = 44 * sx + pi * (cw + arrow_w)
                    bar_clr = palette["primary"] if pi % 2 == 0 else palette["accent"]
                    add_rect(slide, f"PipelineCard_{pi + 1}", px, cur_y, cw, ch, fill="FFFFFF", border=palette["border"], rounded=True)
                    add_rect(slide, f"PipelineTop_{pi + 1}", px, cur_y, cw, 5 * sy, fill=bar_clr)
                    add_text_box(slide, "PipelineStepNum", px + 10 * sx, cur_y + 10 * sy, 34 * sx, 18 * sy, [{"align": "ctr", "runs": [{"text": str(st.get("step", f"{pi + 1:02d}")), "size_pt": 9.5, "bold": True, "color": "FFFFFF"}]}], anchor="ctr", pad_lr=1, pad_tb=0, fill=bar_clr)
                    add_text_box(slide, "PipelineTitle", px + 10 * sx, cur_y + 32 * sy, cw - 20 * sx, 22 * sy, [{"runs": [{"text": str(st.get("title", "")), "size_pt": 11.5, "bold": True, "color": palette["primary"]}]}], anchor="ctr")
                    add_text_box(slide, "PipelineDesc", px + 10 * sx, cur_y + 54 * sy, cw - 20 * sx, 36 * sy, [{"line_spacing": 1.15, "runs": [{"text": str(st.get("desc", "")), "size_pt": 9.5, "color": palette["muted"]}]}])
                    if pi < len(ps) - 1:
                        add_text_box(slide, "PipelineArrow", px + cw, cur_y, arrow_w, ch, [{"align": "ctr", "runs": [{"text": "→", "size_pt": 16, "bold": True, "color": palette["accent"]}]}], anchor="ctr")
                cur_y += ch + 14 * sy

            body_y = cur_y
            body_h = max(120 * sy, max_bottom - body_y)

            if table_data and table_data.get("headers") and table_data.get("rows"):
                top_bh = min(116 * sy, max(78 * sy, len(bullets) * 30 * sy + 20 * sy))
                add_rect(slide, "BodyCard", 44 * sx, body_y, 872 * sx, top_bh, fill=palette["card"], border=palette["border"], rounded=True)
                add_rect(slide, "BodyAccent", 44 * sx, body_y, 5 * sx, top_bh, fill=palette["accent"])
                bsz, bshr = _fit_font_size("\n".join(bullets), 840 * sx, top_bh - 14 * sy, 13.0, BODY_FONT_FLOOR_PT, 1.24)
                meta["body_font_pt"] = bsz
                meta["font_shrunk"] = bool(meta["font_shrunk"] or bshr)
                add_text_box(
                    slide, "BodyBullets", 58 * sx, body_y + 8 * sy, 844 * sx, top_bh - 12 * sy,
                    [{"space_after_pt": 5, "line_spacing": 1.16, "runs": [{"text": f"▪ {b}", "size_pt": bsz, "color": palette["text"]}]} for b in bullets],
                    anchor="ctr",
                )
                tbl_y = body_y + top_bh + 12 * sy
                cap_txt = table_data.get("caption") or (visual.get("caption", "") if visual else "")
                cap_res = 26 * sy if cap_txt else 0
                add_three_line_table(slide, 44 * sx, tbl_y, 872 * sx, max(110 * sy, max_bottom - tbl_y - cap_res), table_data)
                if cap_txt:
                    add_text_box(slide, "VisualCaption", 44 * sx, max_bottom - 24 * sy, 872 * sx, 22 * sy, [{"runs": [{"text": cap_txt[:130], "size_pt": 9.5, "italic": True, "color": palette["muted"]}]}], anchor="ctr")
            else:
                has_right = bool(visual or chart_data)
                left_x, left_w = (44 * sx, 452 * sx) if has_right else (44 * sx, 872 * sx)
                card_fill = palette["warn_bg"] if role == "limitation" else palette["card"]
                card_border = "F59E0B" if role == "limitation" else palette["border"]
                acc_clr = palette["warn_fg"] if role == "limitation" else (palette["primary"] if role == "conclusion" else palette["accent"])
                add_rect(slide, "BodyCard", left_x, body_y, left_w, body_h, fill=card_fill, border=card_border, rounded=True)
                add_rect(slide, "BodyAccent", left_x, body_y, 5 * sx, body_h, fill=acc_clr)
                bsz, bshr = _fit_font_size("\n".join(bullets), left_w - 34 * sx, body_h - 24 * sy, 14.5, BODY_FONT_FLOOR_PT, 1.30)
                est_l = estimate_text_wrap_lines("\n".join(bullets), max(left_w - 42 * sx, 12), bsz)
                meta["body_font_pt"] = bsz
                meta["font_shrunk"] = bool(meta["font_shrunk"] or bshr)
                meta["overflow_risk"] = bool(est_l * bsz * 1.25 > body_h - 14 * sy)
                add_text_box(
                    slide, "BodyBullets", left_x + 18 * sx, body_y + 14 * sy, left_w - 30 * sx, body_h - 24 * sy,
                    [{"space_after_pt": 10 if len(bullets) <= 4 else 6, "line_spacing": 1.22, "runs": [{"text": f"▪ {b}", "size_pt": bsz, "color": palette["text"]}]} for b in bullets],
                )

                if has_right:
                    right_x, right_w = 516 * sx, 400 * sx
                    if chart_data and not (visual and visual.get("image_path")):
                        add_rect(slide, "VisualPanel", right_x, body_y, right_w, body_h, fill="FFFFFF", border=palette["accent"], rounded=True)
                        chart_ok = add_optional_chart(slide, right_x + 10 * sx, body_y + 12 * sy, right_w - 20 * sx, body_h - 24 * sy, chart_data)
                        if chart_ok:
                            meta["embedded_chart"] = True
                    elif visual:
                        v_disp = visual.get("display_label") or visual.get("ref_id", "")
                        v_type = visual.get("visual_type", "")
                        v_cap = visual.get("caption", "")
                        v_warn = visual.get("warning", "")
                        is_schem = v_type == "schematic"
                        panel_border = "D97706" if is_schem else palette["accent"]
                        panel_fill = "FFFBEB" if is_schem else "FFFFFF"
                        add_rect(slide, "VisualPanel", right_x, body_y, right_w, body_h, fill=panel_fill, border=panel_border, border_pt=1.0, rounded=True)
                        header_txt = f"{v_disp}" + (f" · {'示意图/非实验数据' if lang == 'zh' else 'SCHEMATIC'}" if is_schem else (f" · {'原论文证据图' if lang == 'zh' else 'SOURCE EVIDENCE'}"))
                        add_text_box(slide, "VisualHeader", right_x + 12 * sx, body_y + 10 * sy, right_w - 24 * sx, 24 * sy, [{"runs": [{"text": header_txt, "size_pt": 10.5, "bold": True, "color": "FFFFFF"}]}], anchor="ctr", pad_lr=6, pad_tb=1, fill=panel_border)
                        img_area_h = max(110 * sy, body_h - 130 * sy)
                        img_p = Path(visual["image_path"]) if visual.get("image_path") else None
                        img_ok = False
                        if img_p and img_p.exists() and img_p.suffix.lower() in (".png", ".jpg", ".jpeg"):
                            isz = get_image_size(img_p)
                            if isz:
                                px, py, pw, ph = _fit_image_box(isz[0], isz[1], right_x + 14 * sx, body_y + 42 * sy, right_w - 28 * sx, img_area_h)
                                pic = slide.shapes.add_picture(str(img_p), _pt_to_emu(px), _pt_to_emu(py), _pt_to_emu(pw), _pt_to_emu(ph))
                                pic.name = f"Pic_{v_disp}"
                                meta["embedded_image"] = img_p.name
                                img_count += 1
                                img_ok = True
                        if not img_ok:
                            ph_t = f"[引用锚点] {v_disp}（原文第 {visual.get('page') or '?'} 页）" if lang == "zh" else f"[Source Anchor] {v_disp} (p. {visual.get('page') or '?'})"
                            ph_n = "未在输入目录检测到对应位图文件；请放映或精修时直接贴入原论文裁剪图，保持坐标轴与图例完整。" if lang == "zh" else "No standalone bitmap file found in /input; insert the cropped source figure here when polishing."
                            add_rect(slide, "VisualPlaceholder", right_x + 16 * sx, body_y + 46 * sy, right_w - 32 * sx, img_area_h - 10 * sy, fill=palette["card"], border=palette["border"])
                            add_text_box(
                                slide, "VisualPlaceholderText", right_x + 26 * sx, body_y + 56 * sy, right_w - 52 * sx, img_area_h - 28 * sy,
                                [
                                    {"align": "ctr", "space_after_pt": 8, "runs": [{"text": ph_t, "size_pt": 11.5, "bold": True, "color": palette["primary"]}]},
                                    {"align": "ctr", "runs": [{"text": ph_n, "size_pt": 10.0, "color": palette["muted"]}]},
                                ],
                                anchor="ctr",
                            )
                        cap_y = body_y + 46 * sy + img_area_h + 4 * sy
                        cap_h = max(32 * sy, body_y + body_h - cap_y - 8 * sy)
                        cap_paras = []
                        if v_cap:
                            csz, _ = _fit_font_size(v_cap, right_w - 28 * sx, max(cap_h - (20 * sy if v_warn else 0), 24), 10.5, 9.5, 1.2)
                            cap_paras.append({"space_after_pt": 3, "runs": [{"text": v_cap, "size_pt": csz, "italic": True, "color": palette["muted"]}]})
                        if v_warn:
                            cap_paras.append({"space_after_pt": 0, "runs": [{"text": v_warn, "size_pt": 9.5, "bold": True, "color": palette["warn_fg"]}]})
                        if cap_paras:
                            add_text_box(slide, "VisualCaption", right_x + 14 * sx, cap_y, right_w - 28 * sx, cap_h, cap_paras)

            add_rect(slide, "FooterLine", 44 * sx, H - 46 * sy, 872 * sx, 1.0 * sy, fill=palette["border"])
            add_text_box(slide, "EvidenceFooter", 44 * sx, H - 40 * sy, 780 * sx, 24 * sy, [{"runs": [{"text": _build_footer_text(ev0, lang), "size_pt": 9.0, "color": palette["muted"]}]}], anchor="ctr")
            add_text_box(slide, "SlideNumber", 836 * sx, H - 40 * sy, 80 * sx, 24 * sy, [{"align": "r", "runs": [{"text": f"{snum} / {total}", "size_pt": 9.5, "bold": True, "color": palette["primary"]}]}], anchor="ctr")
            applied_slides.append(meta)

        # 演讲备注（若模板 notesMaster 缺失 body 占位符则自动补建，并写入双字体）
        notes_txt = sl.get("speaker_notes", "")
        try:
            from pptx.oxml import parse_xml  # type: ignore

            ns = slide.notes_slide
            ntf = ns.notes_text_frame
            if ntf is None:
                # 第三方模板 notesMaster 无 body 占位符时补建标准 Notes Placeholder
                sp_tree = ns.shapes._spTree
                sp_xml = (
                    f'<p:sp xmlns:p="{P_NS}" xmlns:a="{A_NS}">'
                    '<p:nvSpPr><p:cNvPr id="99" name="Notes Placeholder 2"/>'
                    '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
                    '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
                    '<p:spPr><a:xfrm><a:off x="685800" y="4343400"/><a:ext cx="5486400" cy="4114800"/></a:xfrm>'
                    '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
                    '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody>'
                    '</p:sp>'
                )
                sp_tree.append(parse_xml(sp_xml))
                ntf = ns.notes_text_frame
            if ntf is not None:
                ntf.clear()
                for li, ln_s in enumerate((notes_txt or f"Slide {snum} notes.").splitlines()):
                    np = ntf.paragraphs[0] if li == 0 else ntf.add_paragraph()
                    np.space_after = Pt(6)
                    nr = np.add_run()
                    nr.text = ln_s
                    nr.font.size = Pt(12)
                    nr.font.color.rgb = rgb("1F2937")
                    _apply_run_rpr_fonts(nr, latin_font, ea_font, _pick_lang_attr(ln_s))
        except Exception:
            pass

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_pptx))
    return {
        "backend": "python-pptx",
        "template_inherited": has_tpl,
        "template_path": str(template_path) if has_tpl else "",
        "slide_size_emu": {"cx": int(prs.slide_width), "cy": int(prs.slide_height)},
        "fonts_used": [latin_font, ea_font],
        "font_substitution_note": font_sub_note,
        "embedded_images": img_count,
        "applied_slides": applied_slides,
    }


def export_evidence_maps(spec: dict[str, Any], out_dir: Path) -> dict[str, str]:
    """同步导出 evidence_map.{json,csv,md}。"""
    rows: list[dict[str, Any]] = []
    for sl in spec.get("slides", []):
        ov = sl.get("notes_overlap_check") or {}
        for ev in sl.get("evidence_refs", []):
            rows.append({
                "slide_number": sl["slide_number"],
                "role": sl.get("role", ""),
                "action_title": sl.get("title", ""),
                "source_file": ev.get("source_file", ""),
                "page": ev.get("page", ""),
                "section": ev.get("section", ""),
                "fig_or_table_id": ev.get("fig_or_table_id", ""),
                "fig_display": ev.get("fig_display", ""),
                "visual_type": ev.get("visual_type", ""),
                "quote_anchor": ev.get("quote_anchor", ""),
                "numbers": "; ".join(ev.get("numbers", [])),
                "notes_overlap_jaccard": ov.get("jaccard", ""),
                "notes_overlap_containment": ov.get("containment", ""),
            })

    json_p = out_dir / "evidence_map.json"
    csv_p = out_dir / "evidence_map.csv"
    md_p = out_dir / "evidence_map.md"
    write_json(json_p, {"case_id": spec.get("case_id", ""), "rows": rows})

    fieldnames = [
        "slide_number", "role", "action_title", "source_file", "page", "section",
        "fig_or_table_id", "fig_display", "visual_type", "quote_anchor", "numbers",
        "notes_overlap_jaccard", "notes_overlap_containment",
    ]
    with csv_p.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow(r)

    md_lines = [
        "# 页级证据映射表（Evidence Map）",
        "",
        "| 页码 | 角色 | 主张标题 | 源文件 | 页 | 章节 | 图表编号 | 类型 | 关键数字 | 备注 Jaccard |",
        "|---:|---|---|---|---:|---|---|---|---|---:|",
    ]
    for r in rows:
        md_lines.append(
            f"| {r['slide_number']} | {r['role']} | {str(r['action_title']).replace('|', '/')} "
            f"| {r['source_file']} | {r['page']} | {str(r['section']).replace('|', '/')} "
            f"| {r['fig_display'] or '-'} | {r['visual_type']} | {r['numbers'] or '-'} | {r['notes_overlap_jaccard']} |"
        )
    md_p.write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return {"json": str(json_p), "csv": str(csv_p), "md": str(md_p)}


def build_from_spec(
    spec: dict[str, Any],
    out_dir: Path,
    template_override: str = "",
    input_hashes: dict[str, str] | None = None,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    out_pptx = out_dir / "presentation.pptx"
    tools = detect_tools()
    tpl_str = template_override or spec.get("template_path", "")
    tpl_path = Path(tpl_str) if tpl_str and Path(tpl_str).exists() else None

    build_info: dict[str, Any]
    fallback_note = ""
    if tools["has_pptx_lib"]:
        try:
            build_info = _try_write_pptx_python_pptx(spec, out_pptx, template_path=tpl_path)
        except Exception as exc:
            fallback_note = f"python-pptx 后端异常已回退 stdlib_openxml: {exc}"
            if tpl_path is not None:
                build_info = _write_pptx_inherit_template_stdlib(tpl_path, spec, out_pptx)
            else:
                build_info = _write_pptx_from_scratch_stdlib(spec, out_pptx)
    else:
        if tpl_path is not None:
            build_info = _write_pptx_inherit_template_stdlib(tpl_path, spec, out_pptx)
        else:
            build_info = _write_pptx_from_scratch_stdlib(spec, out_pptx)

    ev_paths = export_evidence_maps(spec, out_dir)
    applied_spec = dict(spec)
    applied_spec["build_info"] = {k: v for k, v in build_info.items() if k != "applied_slides"}
    applied_spec["applied_slide_metrics"] = build_info.get("applied_slides", [])
    write_json(out_dir / "deck_spec_applied.json", applied_spec)

    manifest = {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "case_id": spec.get("case_id", "unknown_case"),
        "pptx_path": str(out_pptx),
        "slide_count": len(spec.get("slides", [])),
        "max_slides": spec.get("max_slides"),
        "backend": build_info["backend"],
        "template_inherited": build_info["template_inherited"],
        "template_path": build_info.get("template_path", ""),
        "fonts_used": build_info.get("fonts_used", []),
        "font_substitution_note": build_info.get("font_substitution_note", ""),
        "embedded_images": build_info.get("embedded_images", 0),
        "evidence_maps": ev_paths,
        "fallback_note": fallback_note,
        "input_hashes": input_hashes or {},
        "tools_snapshot": tools,
    }
    write_json(out_dir / "build_manifest.json", manifest)
    return manifest


def run_auto_pipeline(
    input_dir: Path,
    work_dir: Path,
    out_dir: Path,
    max_slides: int | None = None,
    audience: str = "",
    duration_min: int | None = None,
    lang: str = "",
    template_override: str = "",
) -> int:
    from extract_paper import extract_all
    from outline_planner import plan_deck
    from render_and_preview import render_deck
    from verify_deck import verify_all

    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    cj_path = input_dir / "case.json"
    case_json = read_json_safe(cj_path) if cj_path.exists() else {}
    res_path = out_dir / "result.json"

    # 1. 提取论文并立即落盘诚实 partial result.json
    digest = extract_all(input_dir=input_dir, init_result_path=res_path)
    digest_path = work_dir / "paper_digest.json"
    write_json(digest_path, digest)

    # 2. 规划叙事骨架与页级规格
    spec = plan_deck(
        digest=digest,
        max_slides_override=max_slides,
        audience_override=audience,
        duration_override=duration_min,
        lang_override=lang,
    )
    spec_path = work_dir / "deck_spec.json"
    write_json(spec_path, spec)

    # 3. 构建 .pptx 与 evidence_map
    manifest = build_from_spec(
        spec=spec,
        out_dir=out_dir,
        template_override=template_override,
        input_hashes=digest.get("input_hashes", {}),
    )

    # 4. 导出真实 PDF/PNG 或诚实降级 SVG 线框
    render_report = render_deck(
        pptx_path=out_dir / "presentation.pptx",
        preview_dir=out_dir / "preview",
        out_report=out_dir / "render_report.json",
    )

    # 5. 更新 result.json 后执行独立核验（再将核验结果回填）
    uncertainty = list(digest.get("warnings", []))
    if render_report["render_status"] != "rendered_pdf_and_png":
        uncertainty.append(
            f"渲染受限 ({render_report['render_status']}): {render_report.get('note', '缺少 libreoffice/pdftoppm，仅生成 SVG 线框预览')}。"
        )
    if render_report.get("missing_fonts"):
        uncertainty.append(f"字体缺失风险: {render_report['missing_fonts']}")
    if manifest.get("fallback_note"):
        uncertainty.append(manifest["fallback_note"])
    if manifest.get("font_substitution_note"):
        uncertainty.append(manifest["font_substitution_note"])
    if render_report.get("blank_or_solid_slides") or render_report.get("low_contrast_slides"):
        uncertainty.append(
            f"视觉审计告警: blank={render_report.get('blank_or_solid_slides')}, low_contrast={render_report.get('low_contrast_slides')}"
        )

    status = "complete" if (
        render_report["render_status"] == "rendered_pdf_and_png"
        and not any(w.startswith(("ENCRYPTED_PDF", "PDF_TOOL_MISSING", "OCR_REQUIRED")) for w in uncertainty)
    ) else "partial"

    init_result_json(
        out_path=res_path,
        case_json=case_json,
        status=status,
        sources=digest.get("source_files", []),
        uncertainty=uncertainty,
        change_log=[
            {"timestamp": utc_now_iso(), "stage": "extract_paper", "summary": f"提取 {len(digest['paper']['sections'])} 个章节、{len(digest['paper']['figures_tables'])} 个图表/公式"},
            {"timestamp": utc_now_iso(), "stage": "outline_planner", "summary": f"规划 {spec['planned_slide_count']}/{spec['max_slides']} 页叙事骨架"},
            {"timestamp": utc_now_iso(), "stage": "build_deck", "summary": f"使用 {manifest['backend']} 生成 presentation.pptx (template_inherited={manifest['template_inherited']})"},
            {"timestamp": utc_now_iso(), "stage": "render_and_preview", "summary": f"render_status={render_report['render_status']}"},
        ],
        extra={
            "presentation_pptx": str(out_dir / "presentation.pptx"),
            "evidence_map": manifest["evidence_maps"],
            "render_status": render_report["render_status"],
            "render_report": str(out_dir / "render_report.json"),
            "build_manifest": str(out_dir / "build_manifest.json"),
            "slide_count": manifest["slide_count"],
            "narrative_arc": spec["narrative_arc"],
            "backend": manifest["backend"],
            "template_inherited": manifest["template_inherited"],
            "verification_report": str(out_dir / "verification_report.json"),
        },
    )

    vreport = verify_all(
        out_dir=out_dir,
        digest_path=digest_path,
        case_json_path=cj_path if cj_path.exists() else None,
        input_dir=input_dir,
        out_report=out_dir / "verification_report.json",
    )
    print(
        f"[build_deck --auto] 完成: slides={manifest['slide_count']}, backend={manifest['backend']}, "
        f"render={render_report['render_status']}, verify_ok={vreport['overall_passed']}"
    )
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
        return run_auto_pipeline(
            input_dir=Path(args.input_dir),
            work_dir=Path(args.work_dir),
            out_dir=out_dir,
            max_slides=args.max_slides,
            audience=args.audience,
            duration_min=args.duration_min,
            lang=args.lang,
            template_override=args.template,
        )

    if not args.spec:
        parser.error("分步模式必须提供 --spec")
    spec = read_json_safe(Path(args.spec))
    input_hashes: dict[str, str] = {}
    if args.digest and Path(args.digest).exists():
        dg = read_json_safe(Path(args.digest))
        input_hashes = dg.get("input_hashes", {})
    manifest = build_from_spec(
        spec=spec,
        out_dir=out_dir,
        template_override=args.template,
        input_hashes=input_hashes,
    )
    print(f"[build_deck] 完成: {manifest['pptx_path']} ({manifest['backend']}, slides={manifest['slide_count']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
