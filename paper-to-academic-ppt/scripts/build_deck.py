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
    "border": "CBD5E1",       # 细边框
    "text": "1F2937",         # 正文深灰
    "muted": "4B5563",        # 次级/脚注灰
    "warn_bg": "FEF3C7",      # 局限/示意图提示底
    "warn_fg": "92400E",      # 局限/示意图提示字
    "cover_sub": "E2E8F0",    # 封面副标题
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
            runs_xml.append(
                f'<a:r><a:rPr lang="zh-CN" sz="{sz}" b="{bold}" i="{italic}" dirty="0">'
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
        badge_bg = palette["warn_fg"] if role == "limitation" else palette["accent"]
        shapes.append(_xml_textbox(
            next_id, "RoleBadge", 44 * sx, 20 * sy, 130 * sx, 22 * sy,
            [{"align": "ctr", "runs": [{"text": role_label, "size_pt": 9.5, "bold": True, "color": "FFFFFF"}]}],
            latin_font, ea_font, anchor="ctr", pad_lr_pt=2, pad_tb_pt=1, fill_hex=badge_bg,
        ))
        next_id += 1

        # Action Title 标题区
        tw, th = 872 * sx, 56 * sy
        tsz, t_shrunk = _fit_font_size(title, tw, th, max_pt=22, min_pt=14.5, line_spacing=1.18)
        applied_meta["title_font_pt"] = tsz
        applied_meta["font_shrunk"] = t_shrunk
        shapes.append(_xml_textbox(
            next_id, "ActionTitle", 44 * sx, 46 * sy, tw, th,
            [{"space_after_pt": 0, "line_spacing_pct": 116, "runs": [{"text": title, "size_pt": tsz, "bold": True, "color": palette["primary"]}]}],
            latin_font, ea_font, anchor="t",
        ))
        next_id += 1

        # 标题下分割线
        shapes.append(_xml_shape_rect(next_id, "TitleDivider", 44 * sx, 108 * sy, 872 * sx, 1.5 * sy, fill_hex=palette["border"]))
        next_id += 1

        # 判断单栏或双栏布局
        has_visual = bool(visual)
        body_y = 126 * sy
        body_h = 344 * sy
        if has_visual:
            left_x, left_w = 44 * sx, 452 * sx
            right_x, right_w = 516 * sx, 400 * sx
        else:
            left_x, left_w = 44 * sx, 872 * sx
            right_x, right_w = 0, 0

        # 要点卡片容器
        card_fill = palette["warn_bg"] if role == "limitation" else palette["card"]
        card_border = "F59E0B" if role == "limitation" else palette["border"]
        shapes.append(_xml_shape_rect(next_id, "BodyCard", left_x, body_y, left_w, body_h, fill_hex=card_fill, border_hex=card_border, border_pt=0.8, rounded=True))
        next_id += 1

        joined_bullets = "\n".join(bullets)
        bsz, b_shrunk = _fit_font_size(joined_bullets, left_w - 28 * sx, body_h - 32 * sy, max_pt=14.5, min_pt=10.0, line_spacing=1.34)
        applied_meta["body_font_pt"] = bsz
        applied_meta["font_shrunk"] = bool(applied_meta["font_shrunk"] or b_shrunk)
        b_paras = [
            {
                "bullet": True,
                "bullet_color": palette["warn_fg"] if role == "limitation" else palette["accent"],
                "space_after_pt": 11 if len(bullets) <= 4 else 7,
                "line_spacing_pct": 124,
                "runs": [{"text": b, "size_pt": bsz, "color": palette["text"]}],
            }
            for b in bullets
        ]
        shapes.append(_xml_textbox(
            next_id, "BodyBullets", left_x + 14 * sx, body_y + 16 * sy, left_w - 28 * sx, body_h - 28 * sy,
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

            # 顶部图表标签栏
            header_txt = f"{v_disp}" + (f" · {'示意图/非实验数据' if lang == 'zh' else 'SCHEMATIC'}" if is_schem else (f" · {'原论文证据图' if lang == 'zh' else 'SOURCE EVIDENCE'}"))
            shapes.append(_xml_textbox(
                next_id, "VisualHeader", right_x + 12 * sx, body_y + 10 * sy, right_w - 24 * sx, 24 * sy,
                [{"runs": [{"text": header_txt, "size_pt": 10.5, "bold": True, "color": "FFFFFF"}]}],
                latin_font, ea_font, anchor="ctr", pad_lr_pt=6, pad_tb_pt=1, fill_hex=panel_border,
            ))
            next_id += 1

            # 嵌入真实图片或说明占位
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
                        right_x + 14 * sx, body_y + 42 * sy, right_w - 28 * sx, 210 * sy,
                    )
                    shapes.append(_xml_picture(next_id, f"Pic_{v_disp}", rid, px, py, pw, ph, descr=v_cap))
                    next_id += 1
                    applied_meta["embedded_image"] = img_path.name
                    img_embedded = True

            if not img_embedded:
                # 诚实标示为论文图源锚点框（未提供独立位图时绝不伪造数据图）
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
                shapes.append(_xml_shape_rect(next_id, "VisualPlaceholder", right_x + 16 * sx, body_y + 48 * sy, right_w - 32 * sx, 165 * sy, fill_hex=palette["card"], border_hex=palette["border"], border_pt=0.8))
                next_id += 1
                shapes.append(_xml_textbox(
                    next_id, "VisualPlaceholderText", right_x + 26 * sx, body_y + 62 * sy, right_w - 52 * sx, 138 * sy,
                    [
                        {"align": "ctr", "space_after_pt": 10, "runs": [{"text": ph_title, "size_pt": 11.5, "bold": True, "color": palette["primary"]}]},
                        {"align": "ctr", "runs": [{"text": ph_note, "size_pt": 10, "color": palette["muted"]}]},
                    ],
                    latin_font, ea_font, anchor="ctr",
                ))
                next_id += 1

            # 题注与示意图警示
            cap_y = body_y + (258 * sy if img_embedded else 224 * sy)
            cap_h = body_y + body_h - cap_y - 10 * sy
            cap_paras = []
            if v_cap:
                csz, _ = _fit_font_size(v_cap, right_w - 28 * sx, max(cap_h - (22 * sy if v_warn else 0), 24), max_pt=10.5, min_pt=9.0, line_spacing=1.22)
                cap_paras.append({"space_after_pt": 4, "runs": [{"text": v_cap, "size_pt": csz, "italic": True, "color": palette["muted"]}]})
            if v_warn:
                cap_paras.append({"space_after_pt": 0, "runs": [{"text": v_warn, "size_pt": 9.5, "bold": True, "color": palette["warn_fg"]}]})
            if cap_paras:
                shapes.append(_xml_textbox(
                    next_id, "VisualCaption", right_x + 14 * sx, cap_y, right_w - 28 * sx, max(cap_h, 28 * sy),
                    cap_paras, latin_font, ea_font, anchor="t",
                ))
                next_id += 1

        # 底部证据溯源栏 + 页码
        shapes.append(_xml_shape_rect(next_id, "FooterLine", 44 * sx, H - 46 * sy, 872 * sx, 1.0 * sy, fill_hex=palette["border"]))
        next_id += 1
        src_parts = [f"{ev0.get('source_file', '')}"]
        if ev0.get("section"):
            src_parts.append(str(ev0["section"]))
        if ev0.get("page"):
            src_parts.append(f"p.{ev0['page']}")
        if ev0.get("fig_display"):
            src_parts.append(str(ev0["fig_display"]))
        ev_footer = ("来源: " if lang == "zh" else "Source: ") + " | ".join(p for p in src_parts if p)
        if len(ev_footer) > 105:
            ev_footer = ev_footer[:102] + "…"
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
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr></p:spTree></p:cSld>'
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
    latin_font: str = DEFAULT_LATIN_FONT,
    ea_font: str = DEFAULT_EA_FONT,
) -> dict[str, Any]:
    """使用纯 Python 3 标准库从零生成完整合法 16:9 宽屏可编辑 .pptx。"""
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

    palette, latin_font, ea_font, title_layout, body_layout = _extract_template_theme(files)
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
        "embedded_images": len(media_files),
        "applied_slides": applied_slides,
    }


def _try_write_pptx_python_pptx(
    spec: dict[str, Any],
    out_pptx: Path,
    template_path: Path | None = None,
) -> dict[str, Any]:
    """当环境安装 python-pptx 时使用的原生高保真后端（模板母版/占位符继承）。"""
    from pptx import Presentation  # type: ignore
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.util import Inches, Pt  # type: ignore

    prs = Presentation(str(template_path)) if template_path and template_path.exists() else Presentation()
    if not (template_path and template_path.exists()):
        prs.slide_width = Inches(13.333)
        prs.slide_height = Inches(7.5)

    # 若模板含旧示例页，安全移除 sldIdLst 与对应关系（保留母版与主题）
    if template_path and len(prs.slides) > 0:
        sld_lst = prs.slides._sldIdLst
        for sld_id in list(sld_lst):
            rid = sld_id.rId
            prs.part.drop_rel(rid)
            sld_lst.remove(sld_id)

    blank_layout = prs.slide_layouts[min(6, len(prs.slide_layouts) - 1)]
    title_layout = prs.slide_layouts[0]
    for lay in prs.slide_layouts:
        if "blank" in (lay.name or "").lower():
            blank_layout = lay
            break

    def rgb(hx: str) -> RGBColor:
        h = _hex(hx, "1F2937")
        return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))

    lang = spec.get("language", "zh")
    W_in = prs.slide_width / 914400.0
    H_in = prs.slide_height / 914400.0
    sx, sy = W_in / 13.333, H_in / 7.5
    applied_slides: list[dict[str, Any]] = []
    img_count = 0

    for sl in spec.get("slides", []):
        role = sl.get("role", "result")
        is_cover = role == "cover"
        layout = title_layout if is_cover else blank_layout
        slide = prs.slides.add_slide(layout)
        ev0 = (sl.get("evidence_refs") or [{}])[0]

        # 尽量使用模板自带占位符（封面标题/副标题）
        used_title_ph = False
        if is_cover and slide.shapes.title is not None:
            slide.shapes.title.text = sl.get("title", "")
            used_title_ph = True
            for ph in slide.placeholders:
                if ph.placeholder_format.idx == 1:
                    sub_txt = sl.get("subtitle", "")
                    if sl.get("meta_line"):
                        sub_txt = (sub_txt + "\n" + sl["meta_line"]).strip()
                    ph.text = sub_txt
                    break
            applied_slides.append({"slide_number": sl["slide_number"], "role": role, "title_font_pt": None, "body_font_pt": None, "font_shrunk": False, "embedded_image": "", "used_placeholder": True})
        else:
            # 清理空占位符以免与自定义版式重叠（保留母版/页脚元素）
            for sp in list(slide.shapes):
                if sp.is_placeholder and sp.placeholder_format.type not in (13, 14, 15):
                    el = sp._element
                    el.getparent().remove(el)
            # 标题
            tb = slide.shapes.add_textbox(Inches(0.6 * sx), Inches(0.45 * sy), Inches(12.1 * sx), Inches(0.85 * sy))
            tf = tb.text_frame
            tf.word_wrap = True
            tsz, shrunk = _fit_font_size(sl.get("title", ""), 12.1 * sx * 72, 0.85 * sy * 72, 22, 14.5)
            p = tf.paragraphs[0]
            r = p.add_run()
            r.text = sl.get("title", "")
            r.font.size = Pt(tsz)
            r.font.bold = True
            r.font.color.rgb = rgb(DEFAULT_PALETTE["primary"])

            visual = sl.get("visual")
            body_w_in = (6.3 if visual else 12.1) * sx
            bb = slide.shapes.add_textbox(Inches(0.6 * sx), Inches(1.6 * sy), Inches(body_w_in), Inches(4.8 * sy))
            btf = bb.text_frame
            btf.word_wrap = True
            bullets = sl.get("bullets", [])
            bsz, bshr = _fit_font_size("\n".join(bullets), body_w_in * 72 - 12, 4.7 * sy * 72, 14.5, 10.0)
            for idx_b, btxt in enumerate(bullets):
                bp = btf.paragraphs[0] if idx_b == 0 else btf.add_paragraph()
                bp.space_after = Pt(8)
                br = bp.add_run()
                br.text = f"▪ {btxt}"
                br.font.size = Pt(bsz)
                br.font.color.rgb = rgb(DEFAULT_PALETTE["text"])

            emb_name = ""
            if visual:
                img_p = Path(visual["image_path"]) if visual.get("image_path") else None
                if img_p and img_p.exists() and img_p.suffix.lower() in (".png", ".jpg", ".jpeg"):
                    isz = get_image_size(img_p)
                    if isz:
                        px, py, pw, ph = _fit_image_box(isz[0], isz[1], 7.2 * sx * 72, 1.7 * sy * 72, 5.5 * sx * 72, 3.6 * sy * 72)
                        slide.shapes.add_picture(str(img_p), Inches(px / 72), Inches(py / 72), Inches(pw / 72), Inches(ph / 72))
                        emb_name = img_p.name
                        img_count += 1
                cap_txt = f"{visual.get('display_label', '')}: {visual.get('caption', '')}"
                if visual.get("warning"):
                    cap_txt += f"\n[{visual['warning']}]"
                cb = slide.shapes.add_textbox(Inches(7.2 * sx), Inches(5.4 * sy), Inches(5.5 * sx), Inches(1.0 * sy))
                ctf = cb.text_frame
                ctf.word_wrap = True
                cp = ctf.paragraphs[0]
                cr = cp.add_run()
                cr.text = cap_txt
                cr.font.size = Pt(9.5)
                cr.font.italic = True
                cr.font.color.rgb = rgb(DEFAULT_PALETTE["warn_fg"] if visual.get("visual_type") == "schematic" else DEFAULT_PALETTE["muted"])

            # 证据脚注
            ev_footer = f"{'来源: ' if lang == 'zh' else 'Source: '}{ev0.get('source_file', '')} | {ev0.get('section', '')} | p.{ev0.get('page') or '?'}"
            if ev0.get("fig_display"):
                ev_footer += f" | {ev0['fig_display']}"
            fb = slide.shapes.add_textbox(Inches(0.6 * sx), Inches(6.85 * sy), Inches(11.0 * sx), Inches(0.35 * sy))
            fr = fb.text_frame.paragraphs[0].add_run()
            fr.text = ev_footer[:110]
            fr.font.size = Pt(9)
            fr.font.color.rgb = rgb(DEFAULT_PALETTE["muted"])
            applied_slides.append({
                "slide_number": sl["slide_number"],
                "role": role,
                "title_font_pt": tsz,
                "body_font_pt": bsz,
                "font_shrunk": bool(shrunk or bshr),
                "embedded_image": emb_name,
                "used_placeholder": used_title_ph,
            })

        # 演讲备注
        ns = slide.notes_slide
        ns.notes_text_frame.text = sl.get("speaker_notes", "")

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_pptx))
    return {
        "backend": "python-pptx",
        "template_inherited": bool(template_path and template_path.exists()),
        "template_path": str(template_path) if template_path else "",
        "slide_size_emu": {"cx": int(prs.slide_width), "cy": int(prs.slide_height)},
        "fonts_used": [DEFAULT_LATIN_FONT, DEFAULT_EA_FONT],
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
