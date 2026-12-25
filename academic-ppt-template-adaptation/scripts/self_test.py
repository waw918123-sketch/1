#!/usr/bin/env python3
"""离线全链路回归自测（仅在系统 temp 目录运行，绝不污染 submission/）。"""

from __future__ import annotations

import importlib.util
import re
import struct
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path
from typing import Dict, List, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from adapt_deck import adapt_deck, extract_content_from_pptx, load_content_json, load_content_markdown  # noqa: E402
from audit_consistency import audit_deck, render_deviation_markdown  # noqa: E402
from inspect_template import inspect_template  # noqa: E402
from layout_solver import (  # noqa: E402
    MaxRectsSolver,
    delta_e_lab,
    match_roles_to_layouts,
    optimize_contrast_color,
    rects_overlap,
    solve_global_font_ladder,
    solve_optimal_image_grid,
    solve_safe_canvas,
)
from render_verify import build_slides_overview_png, inspect_rendered_pngs, render_and_verify  # noqa: E402
from run_adapt import main as run_adapt_main  # noqa: E402
from template_common import (  # noqa: E402
    EMU_PER_INCH,
    NS,
    _hex_to_rgb,
    _rgb_to_hsl,
    init_result_skeleton,
    read_json,
    sha256_file,
    template_parts_hashes,
    update_result_json,
    wcag_contrast,
    write_json,
)
from verify_adaptation import verify_adaptation  # noqa: E402


def _write_png(path: Path, width: int, height: int, rgb: Tuple[int, int, int]) -> None:
    """生成指定宽高比的真实 PNG 图表占位图（优先 PIL，回退纯标准库 zlib）。"""
    if importlib.util.find_spec("PIL") is not None:
        from PIL import Image, ImageDraw  # type: ignore

        im = Image.new("RGB", (width, height), (248, 250, 252))
        dr = ImageDraw.Draw(im)
        dr.rectangle([40, 40, width - 40, height - 40], outline=rgb, width=6)
        bars = 5
        bw = (width - 180) // (bars * 2)
        for i in range(bars):
            x0 = 110 + i * bw * 2
            bh = int((height - 180) * (0.35 + 0.14 * i))
            dr.rectangle([x0, height - 90 - bh, x0 + bw, height - 90], fill=rgb)
        im.save(path, format="PNG")
        return

    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(raw)) + _chunk(b"IEND", b"")
    path.write_bytes(png)


def _ph_sp(sp_id: int, name: str, ph_type: str, ph_idx: str | None, x: int, y: int, cx: int, cy: int, sz: int = 1600) -> str:
    idx_attr = f' idx="{ph_idx}"' if ph_idx is not None else ""
    t_attr = f' type="{ph_type}"' if ph_type else ""
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{sp_id}" name="{name}"/>'
        f'<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        f'<p:nvPr><p:ph{t_attr}{idx_attr}/></p:nvPr></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle><a:lvl1pPr><a:defRPr sz="{sz}"/></a:lvl1pPr></a:lstStyle>'
        f'<a:p><a:r><a:rPr lang="en-US" sz="{sz}"/><a:t>Placeholder</a:t></a:r></a:p></p:txBody></p:sp>'
    )


def _build_synthetic_template(tpl_path: Path) -> None:
    """合成真实 16:9 学术模板：1 母版 + 3 版式（Cover/Content/TwoContent）+ 深蓝主题。"""
    cx, cy = 12192000, 6858000  # 13.333 x 7.5 in
    mx = int(0.6 * EMU_PER_INCH)
    cw = cx - 2 * mx

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout2.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout3.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        '<Override PartName="/ppt/presProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
        '</Relationships>'
    )
    presentation = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:presentation xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        '<p:sldIdLst/>'
        f'<p:sldSz cx="{cx}" cy="{cy}" type="screen16x9"/>'
        '<p:notesSz cx="6858000" cy="9144000"/>'
        '</p:presentation>'
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps" Target="presProps.xml"/>'
        '</Relationships>'
    )
    pres_props = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:presentationPr xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}"/>'
    )
    theme1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<a:theme xmlns:a="{NS["a"]}" name="AcademicNavy">'
        '<a:themeElements>'
        '<a:clrScheme name="AcademicNavy">'
        '<a:dk1><a:srgbClr val="1E293B"/></a:dk1>'
        '<a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        '<a:dk2><a:srgbClr val="0B2545"/></a:dk2>'
        '<a:lt2><a:srgbClr val="F1F5F9"/></a:lt2>'
        '<a:accent1><a:srgbClr val="134074"/></a:accent1>'
        '<a:accent2><a:srgbClr val="1D4E89"/></a:accent2>'
        '<a:accent3><a:srgbClr val="C59B27"/></a:accent3>'
        '<a:accent4><a:srgbClr val="2A9D8F"/></a:accent4>'
        '<a:accent5><a:srgbClr val="475569"/></a:accent5>'
        '<a:accent6><a:srgbClr val="64748B"/></a:accent6>'
        '<a:hlink><a:srgbClr val="1D4ED8"/></a:hlink>'
        '<a:folHlink><a:srgbClr val="4338CA"/></a:folHlink>'
        '</a:clrScheme>'
        '<a:fontScheme name="AcademicFonts">'
        '<a:majorFont><a:latin typeface="Calibri"/><a:ea typeface="Microsoft YaHei"/><a:cs typeface=""/></a:majorFont>'
        '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface="Microsoft YaHei"/><a:cs typeface=""/></a:minorFont>'
        '</a:fontScheme>'
        '<a:fmtScheme name="Basic"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="lt1"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme>'
        '</a:themeElements></a:theme>'
    )
    master = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldMaster xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}">'
        '<p:cSld><p:bg><p:bgPr><a:solidFill><a:schemeClr val="bg1"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
        '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="TopBar"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="91440"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:schemeClr val="dk2"/></a:solidFill></p:spPr></p:sp>'
        f'{_ph_sp(3, "Footer Placeholder", "ftr", "10", mx, cy - 493776, int(cw * 0.78), 329184, 950)}'
        f'{_ph_sp(4, "Slide Number Placeholder", "sldNum", "11", cx - mx - 1097280, cy - 493776, 1097280, 329184, 950)}'
        '</p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
        'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst>'
        '<p:sldLayoutId id="2147483649" r:id="rId1"/>'
        '<p:sldLayoutId id="2147483650" r:id="rId2"/>'
        '<p:sldLayoutId id="2147483651" r:id="rId3"/>'
        '</p:sldLayoutIdLst>'
        '<p:txStyles>'
        '<p:titleStyle><a:lvl1pPr><a:defRPr sz="2400"><a:solidFill><a:schemeClr val="dk2"/></a:solidFill></a:defRPr></a:lvl1pPr></p:titleStyle>'
        '<p:bodyStyle><a:lvl1pPr><a:defRPr sz="1500"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill></a:defRPr></a:lvl1pPr></p:bodyStyle>'
        '<p:otherStyle><a:lvl1pPr><a:defRPr sz="1000"><a:solidFill><a:schemeClr val="tx2"/></a:solidFill></a:defRPr></a:lvl1pPr></p:otherStyle>'
        '</p:txStyles></p:sldMaster>'
    )
    master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout2.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout3.xml"/>'
        '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
        '</Relationships>'
    )

    def _layout_xml(name: str, ltype: str, phs_xml: str, bg_slot: str = "bg1") -> str:
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<p:sldLayout xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}" type="{ltype}">'
            f'<p:cSld name="{name}"><p:bg><p:bgPr><a:solidFill><a:schemeClr val="{bg_slot}"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
            '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
            f'{phs_xml}</p:spTree></p:cSld>'
            '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
        )

    l_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        '</Relationships>'
    )
    # Cover（深蓝背景，测试自动反色高对比文字！）
    l1 = _layout_xml(
        "Cover", "title",
        _ph_sp(2, "Cover Title", "ctrTitle", "0", mx, int(1.9 * EMU_PER_INCH), cw, int(1.8 * EMU_PER_INCH), 3600)
        + _ph_sp(3, "Cover Subtitle", "subTitle", "1", mx, int(4.0 * EMU_PER_INCH), cw, int(1.2 * EMU_PER_INCH), 1900),
        bg_slot="dk2",
    )
    # Content（白底 + 标题/正文/页脚/页码）
    l2 = _layout_xml(
        "Content", "obj",
        _ph_sp(2, "Title", "title", "0", mx, int(0.42 * EMU_PER_INCH), cw, int(0.85 * EMU_PER_INCH), 2400)
        + _ph_sp(3, "Body", "body", "1", mx, int(1.48 * EMU_PER_INCH), cw, int(4.80 * EMU_PER_INCH), 1500)
        + _ph_sp(4, "Footer", "ftr", "10", mx, cy - 493776, int(cw * 0.78), 329184, 950)
        + _ph_sp(5, "SlideNumber", "sldNum", "11", cx - mx - 1097280, cy - 493776, 1097280, 329184, 950),
    )
    # TwoContent（左文本 + 右图表容器 + 页脚/页码）
    gap = int(0.35 * EMU_PER_INCH)
    left_w = int(cw * 0.46)
    right_w = cw - left_w - gap
    l3 = _layout_xml(
        "TwoContent", "twoObj",
        _ph_sp(2, "Title", "title", "0", mx, int(0.42 * EMU_PER_INCH), cw, int(0.85 * EMU_PER_INCH), 2400)
        + _ph_sp(3, "Left Body", "body", "10", mx, int(1.48 * EMU_PER_INCH), left_w, int(4.80 * EMU_PER_INCH), 1400)
        + _ph_sp(4, "Right Visual", "pic", "11", mx + left_w + gap, int(1.48 * EMU_PER_INCH), right_w, int(4.80 * EMU_PER_INCH), 1200)
        + _ph_sp(5, "Footer", "ftr", "12", mx, cy - 493776, int(cw * 0.78), 329184, 950)
        + _ph_sp(6, "SlideNumber", "sldNum", "13", cx - mx - 1097280, cy - 493776, 1097280, 329184, 950),
    )

    with zipfile.ZipFile(tpl_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("ppt/presentation.xml", presentation.encode("utf-8"))
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels.encode("utf-8"))
        zf.writestr("ppt/presProps.xml", pres_props.encode("utf-8"))
        zf.writestr("ppt/theme/theme1.xml", theme1.encode("utf-8"))
        zf.writestr("ppt/slideMasters/slideMaster1.xml", master.encode("utf-8"))
        zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", master_rels.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/slideLayout1.xml", l1.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", l_rels.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/slideLayout2.xml", l2.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/_rels/slideLayout2.xml.rels", l_rels.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/slideLayout3.xml", l3.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/_rels/slideLayout3.xml.rels", l_rels.encode("utf-8"))


def _build_blank_logo_template(tpl_path: Path, empty_ea: bool = True) -> None:
    """合成仅含 Blank 版式且带大页眉横条与左上 Logo 的模板（测试降级避让与空 ea 自动探测）。"""
    cx, cy = 12192000, 6858000
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        '<Override PartName="/ppt/presProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"/>'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
        '</Relationships>'
    )
    presentation = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:presentation xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        '<p:sldIdLst/>'
        f'<p:sldSz cx="{cx}" cy="{cy}" type="screen16x9"/>'
        '<p:notesSz cx="6858000" cy="9144000"/>'
        '</p:presentation>'
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps" Target="presProps.xml"/>'
        '</Relationships>'
    )
    ea_val = "" if empty_ea else "Microsoft YaHei"
    theme1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<a:theme xmlns:a="{NS["a"]}" name="BlankBrand">'
        '<a:themeElements>'
        '<a:clrScheme name="BlankBrand">'
        '<a:dk1><a:srgbClr val="111827"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        '<a:dk2><a:srgbClr val="1E3A8A"/></a:dk2><a:lt2><a:srgbClr val="F8FAFC"/></a:lt2>'
        '<a:accent1><a:srgbClr val="2563EB"/></a:accent1><a:accent2><a:srgbClr val="0F766E"/></a:accent2>'
        '<a:accent3><a:srgbClr val="D97706"/></a:accent3><a:accent4><a:srgbClr val="475569"/></a:accent4>'
        '<a:accent5><a:srgbClr val="64748B"/></a:accent5><a:accent6><a:srgbClr val="94A3B8"/></a:accent6>'
        '<a:hlink><a:srgbClr val="1D4ED8"/></a:hlink><a:folHlink><a:srgbClr val="4338CA"/></a:folHlink>'
        '</a:clrScheme>'
        '<a:fontScheme name="Minimal">'
        f'<a:majorFont><a:latin typeface="Calibri"/><a:ea typeface="{ea_val}"/><a:cs typeface=""/></a:majorFont>'
        f'<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface="{ea_val}"/><a:cs typeface=""/></a:minorFont>'
        '</a:fontScheme>'
        '<a:fmtScheme name="Basic"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="lt1"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme>'
        '</a:themeElements></a:theme>'
    )
    # 顶部 0.9 in 深色横条（非占位符固定保留区！）+ 底部 0.5 in 装饰带
    header_h = int(0.9 * EMU_PER_INCH)
    bot_h = int(0.5 * EMU_PER_INCH)
    master = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldMaster xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}">'
        '<p:cSld><p:bg><p:bgPr><a:solidFill><a:schemeClr val="bg1"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>'
        '<p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="2" name="HeaderBanner"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{header_h}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:schemeClr val="dk2"/></a:solidFill></p:spPr></p:sp>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="3" name="BottomStrip"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="0" y="{cy - bot_h}"/><a:ext cx="{cx}" cy="{bot_h}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:schemeClr val="lt2"/></a:solidFill></p:spPr></p:sp>'
        '</p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
        'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
        '<p:txStyles/></p:sldMaster>'
    )
    master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
        '</Relationships>'
    )
    l1 = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sldLayout xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}" type="blank">'
        '<p:cSld name="Blank"><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
    )
    l_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        '</Relationships>'
    )
    pres_props = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><p:presentationPr xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}"/>'
    with zipfile.ZipFile(tpl_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types.encode("utf-8"))
        zf.writestr("_rels/.rels", root_rels.encode("utf-8"))
        zf.writestr("ppt/presentation.xml", presentation.encode("utf-8"))
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels.encode("utf-8"))
        zf.writestr("ppt/presProps.xml", pres_props.encode("utf-8"))
        zf.writestr("ppt/theme/theme1.xml", theme1.encode("utf-8"))
        zf.writestr("ppt/slideMasters/slideMaster1.xml", master.encode("utf-8"))
        zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", master_rels.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/slideLayout1.xml", l1.encode("utf-8"))
        zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", l_rels.encode("utf-8"))


def _assert_rpr_schema_order(pptx_path: Path) -> None:
    """校验全部 slide XML 中 <a:rPr> 内 a:solidFill 严格先于 a:latin 与 a:ea，且双字体均存在。"""
    import xml.etree.ElementTree as ET

    a_ns = NS["a"]
    checked_runs = 0
    with zipfile.ZipFile(pptx_path, "r") as zf:
        for name in sorted(zf.namelist()):
            if not (name.startswith("ppt/slides/slide") and name.endswith(".xml")):
                continue
            root = ET.fromstring(zf.read(name))
            for r_el in root.findall(f".//{{{a_ns}}}r"):
                t_el = r_el.find(f"{{{a_ns}}}t")
                if t_el is None or not (t_el.text or "").strip():
                    continue
                rpr = r_el.find(f"{{{a_ns}}}rPr")
                assert rpr is not None, f"{name} 存在缺失 rPr 的非空 run"
                tags = [ch.tag.split("}")[-1] for ch in list(rpr)]
                assert "latin" in tags and "ea" in tags, f"{name} run 缺少 latin/ea 双字体: {tags}"
                if "solidFill" in tags:
                    assert tags.count("solidFill") == 1, f"{name} 存在重复 solidFill: {tags}"
                    assert tags.index("solidFill") < tags.index("latin"), f"{name} solidFill 晚于 latin: {tags}"
                    assert tags.index("latin") < tags.index("ea"), f"{name} latin 晚于 ea: {tags}"
                checked_runs += 1
    assert checked_runs > 0, "未检出任何文本 run"


def _mutate_pptx(src: Path, dst: Path, fn) -> None:
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            data = fn(info.filename, data)
            if data is not None:
                zout.writestr(info, data)


def run_self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="ppt_tpl_selftest_") as tmp:
        root = Path(tmp)
        tpl = root / "academic_template.pptx"
        fig1 = root / "fig1_wide.png"
        fig2 = root / "fig2_tall.png"
        case_json = root / "case.json"
        content_json = root / "content_mapping.json"
        out_dir = root / "output"
        work_dir = root / "work"
        out_dir.mkdir()
        work_dir.mkdir()

        _build_synthetic_template(tpl)
        tpl_sha_orig = sha256_file(tpl)
        _write_png(fig1, 1600, 900, (19, 64, 116))
        _write_png(fig2, 900, 1200, (42, 157, 143))

        write_json(case_json, {
            "case_id": "SYNTH-TEST-001",
            "output_contract": {"deck_file": "str", "evidence_map": "list", "deviation_summary": "dict", "render_status": "str"},
        })
        write_json(content_json, {
            "metadata": {"title": "Synthetic Academic Adaptation Test", "footer_text": "Lab Seminar · 2026"},
            "slides": [
                {
                    "role": "cover",
                    "title": "基于模板继承与等比缩放的学术演示适配研究",
                    "subtitle": "Research Synthesis · Synthetic Self-Test Deck (Non-Formal Case)",
                    "notes": "封面页：介绍研究动机与结构。",
                    "evidence_ids": ["E1"],
                },
                {
                    "role": "content",
                    "title": "研究背景与核心痛点：为何简单换配色远远不够",
                    "bullets": [
                        "现有 AI 工具经常直接覆写母版或堆砌空白文本框，丢失真实占位符继承关系。",
                        "中英文混排长度估算不足时，常见策略是把字号硬压至 8pt 以下导致不可读。",
                        "如图1与图2所示，跨宽高比迁移极易造成坐标轴与图例拉伸失真。",
                    ],
                    "notes": "交代学术汇报场景中的排版与复核痛点。",
                    "source_ref": "Section 1, Introduction (synthetic)",
                    "evidence_ids": ["E1", "E2"],
                },
                {
                    "role": "content",
                    "title": "双通道适配方法：在 OpenXML 层锁死母版与字号阶梯并兼顾中文换行安全边界",
                    "bullets": [
                        "优先探测 python-pptx，无库时通过纯标准库 OpenXML 克隆 slideLayout 与关系文件。",
                        "原字节保留 slideMasters/slideLayouts/theme1.xml，通过 SHA-256 严格校验证明未覆写。",
                        "对标题、正文、图注与页脚建立严格单调阶梯，正文下限锁定在 11pt。",
                        "同时检验拉丁与东亚双字体及 WCAG 2.1 对比度（正文 >=4.5:1，大字 >=3:1）。",
                    ],
                    "notes": "重点说明双通道架构与不可变性保障。",
                    "source_ref": "Section 2, Methods (synthetic)",
                    "evidence_ids": ["E3"],
                },
                {
                    "role": "two_content",
                    "title": "实验结果一：宽幅柱状图等比适配（Fig. 1）",
                    "bullets": [
                        "原始图像尺寸 1600×900（16:9），按 contain 模式嵌入右侧容器。",
                        "实测畸变率 < 0.1%，显著优于无约束拉伸填充方案。",
                        "正文与图注统一引用 Fig. 1，杜绝错号与悬空引用。",
                    ],
                    "figures": [{"id": "Fig. 1", "path": str(fig1), "caption": "宽幅性能对比示意（合成数据）"}],
                    "notes": "讲解 Fig. 1 缩放前后畸变率对比。",
                    "source_ref": "Section 3.1 & Fig. 1 (synthetic)",
                    "evidence_ids": ["F1"],
                },
                {
                    "role": "two_content",
                    "title": "实验结果二：竖幅消融图与数据表协同（Fig. 2）",
                    "bullets": [
                        "原始图像尺寸 900×1200（3:4），自动居中保留留白并锁定纵横比。",
                        "图2展示了模板继承、字号下限与对比度检查对可读性的贡献。",
                        "所有页面均沿用 TwoContent 版式与统一页脚/页码基准。",
                    ],
                    "figures": [{"id": "Fig. 2", "path": str(fig2), "caption": "竖幅消融趋势示意（合成数据）"}],
                    "notes": "讲解竖幅图像在宽屏模板下的等比居中策略。",
                    "source_ref": "Section 3.2 & Fig. 2 (synthetic)",
                    "evidence_ids": ["F2"],
                },
                {
                    "role": "conclusion",
                    "title": "结论、复核记录与局限性说明",
                    "bullets": [
                        "全册 6 页全部真实继承模板版式，母版与主题哈希 100% 保持原样。",
                        "结合 Fig. 1 与 Fig. 2 可验证宽高比锁定有效防止畸变与图号错位。",
                        "当前环境若缺少 LibreOffice 或中文字体，须在报告中诚实标注渲染与字体回退风险。",
                    ],
                    "tables": [
                        {"id": "Table 1", "caption": "核心校验阈值总览", "headers": ["维度", "目标阈值", "状态"], "rows": [["母版哈希", "100% 一致", "PASS"], ["图片畸变", "< 1.0%", "PASS"], ["正文最小字号", ">= 11pt", "PASS"]]}
                    ],
                    "notes": "总结局限性并回应可能审稿问题。",
                    "source_ref": "Section 4, Limitations (synthetic)",
                    "evidence_ids": ["E4"],
                },
            ],
        })

        # --- Test A: 正向全链路 ---
        res_path = out_dir / "result.json"
        init_result_skeleton(case_json, res_path, status="partial")
        profile = inspect_template(tpl)
        write_json(work_dir / "template_profile.json", profile)
        assert profile["canvas"]["aspect_ratio"] == "16:9", "画布比例解析错误"
        assert len(profile["layouts"]) == 3, "模板版式数解析错误"

        out_pptx = out_dir / "adapted_deck.pptx"
        manifest = adapt_deck(tpl, load_content_json(content_json), out_pptx, profile=profile, engine="openxml", case_json_path=case_json, source_paths=[content_json])
        write_json(out_dir / "adaptation_manifest.json", manifest)
        assert manifest["slide_count"] == 6, f"预期 6 页，实际 {manifest['slide_count']}"
        assert sha256_file(tpl) == tpl_sha_orig, "模板源文件被意外修改！"

        dev_rep = audit_deck(out_pptx, template_path=tpl, manifest=manifest)
        write_json(out_dir / "deviation_report.json", dev_rep)
        (out_dir / "deviation_report.md").write_text(render_deviation_markdown(dev_rep), encoding="utf-8")
        assert dev_rep["summary"]["status"] == "pass", f"正向审计失败: {dev_rep['findings']}"
        assert dev_rep["template_hash_check"]["intact"] is True
        assert dev_rep["all_layouts_inherited"] is True
        assert not dev_rep["figure_cross_ref"]["dangling"]
        for sl in dev_rep["slides"]:
            for im in sl.get("images", []):
                assert im["distortion_pct"] < 1.0, f"图片畸变超过 1%: {im}"

        ren_rep = render_and_verify(out_pptx, out_dir)
        write_json(out_dir / "render_report.json", ren_rep)
        assert ren_rep["render_status"] in ("rendered_ok", "unavailable_fallback_svg")
        if ren_rep["render_status"] == "unavailable_fallback_svg":
            assert len(ren_rep["svg_fallback"]["svg_pages"]) == 6

        update_result_json(res_path, {
            "status": "completed",
            "deck_file": out_pptx.name,
            "evidence_map": [{"slide": s["slide_num"], "evidence_ids": s["evidence_ids"]} for s in manifest["slides"]],
            "deviation_summary": dev_rep["summary"],
            "render_status": ren_rep["render_status"],
        }, case_json_path=case_json)

        ver = verify_adaptation(
            pptx_path=out_pptx,
            template_path=tpl,
            manifest_path=out_dir / "adaptation_manifest.json",
            deviation_path=out_dir / "deviation_report.json",
            render_report_path=out_dir / "render_report.json",
            case_json_path=case_json,
            result_json_path=res_path,
        )
        assert ver["overall_status"] == "pass", f"正向终检失败: {ver['errors']}"
        print("[PASS] Test A: 正向 6 页全链路（inspect → adapt → audit → render → verify）通过")

        # --- Test B: 旧版 .pptx -> 新模板迁移 & Markdown 输入 ---
        legacy_extracted = extract_content_from_pptx(out_pptx, work_dir / "legacy_media")
        assert len(legacy_extracted["slides"]) == 6
        assert any(s.get("notes") for s in legacy_extracted["slides"])
        migrated_pptx = out_dir / "migrated.pptx"
        mig_man = adapt_deck(tpl, legacy_extracted, migrated_pptx, profile=profile, engine="openxml")
        mig_ver = verify_adaptation(migrated_pptx, template_path=tpl)
        assert mig_ver["checks"]["independent_audit"]["all_layouts_inherited"] is True
        assert mig_ver["checks"]["independent_audit"]["template_parts_intact"] is True
        # 检查 Markdown 加载
        md_file = work_dir / "draft.md"
        md_file.write_text(f"# MD 封面\n\n副标题\n\n---\n\n## 结果页\n\n- 指标提升，如图 1 所示\n![Fig. 1: 示例图]({fig1.name})\n> notes: 讲解备注\n[source: Table 1]\n", encoding="utf-8")
        # 拷贝图像同目录便于相对解析
        (work_dir / fig1.name).write_bytes(fig1.read_bytes())
        md_content = load_content_markdown(md_file)
        assert len(md_content["slides"]) == 2 and len(md_content["slides"][1]["figures"]) == 1
        print("[PASS] Test B: 旧版 .pptx 迁移与 Markdown 解析通过")

        # --- Test C: 溢出防硬压 + 自动续页 ---
        long_bullets = [
            f"第 {i} 条实验论证：这是一段用于测试中文与英文混排换行估算与版心溢出防硬压保护机制的超长学术正文描述，"
            f"包含额外的对比分析、置信区间说明与模板字号边界校验信息（Mixed CJK & English paragraph validation case {i} with extra details to exceed box height at 11pt）。"
            for i in range(1, 21)
        ]
        overflow_data = {"metadata": {"title": "Overflow Test", "footer_text": "Overflow Check"}, "slides": [
            {"role": "cover", "title": "Overflow Guard Cover", "subtitle": "Test"},
            {"role": "content", "title": "超长正文保护页", "bullets": long_bullets},
        ]}
        no_split_pptx = out_dir / "overflow_nosplit.pptx"
        ns_man = adapt_deck(tpl, overflow_data, no_split_pptx, profile=profile, allow_split=False)
        assert ns_man["slide_count"] == 2
        assert ns_man["slides"][1]["body_pt"] >= 11.0, "溢出时竟把正文压到 <11pt！"
        assert any(d["category"] == "text_overflow" for d in ns_man["adaptation_deviations"])

        split_pptx = out_dir / "overflow_split.pptx"
        sp_man = adapt_deck(tpl, overflow_data, split_pptx, profile=profile, allow_split=True)
        assert sp_man["slide_count"] >= 3, "自动续页未触发！"
        assert all((s["body_pt"] or 15) >= 11.0 for s in sp_man["slides"])
        assert verify_adaptation(split_pptx, template_path=tpl)["overall_status"] == "pass"
        print("[PASS] Test C: 溢出防硬压（>=11pt）与自动续页通过")

        # --- Test D: 8 项致命篡改拦截 + 3 项非致命 Warning 不阻断验证 ---
        def _assert_tamper_caught(name: str, mutator, expected_codes: List[str]) -> None:
            bad_pptx = work_dir / f"tamper_{name}.pptx"
            _mutate_pptx(out_pptx, bad_pptx, mutator)
            v = verify_adaptation(bad_pptx, template_path=tpl, manifest_path=out_dir / "adaptation_manifest.json")
            assert v["overall_status"] == "fail", f"篡改测试 [{name}] 未被拦截！"
            hit_codes = set(v["error_codes"])
            for ec in expected_codes:
                assert ec in hit_codes, f"篡改测试 [{name}] 未命中 {ec}，实际={hit_codes}"
            print(f"[PASS] Test D-{name}: 成功拦截 {expected_codes}")

        # 1. 篡改 theme1.xml 主色
        _assert_tamper_caught(
            "theme_color",
            lambda n, d: d.replace(b"0B2545", b"FF0000") if n == "ppt/theme/theme1.xml" else d,
            ["TEMPLATE_PART_TAMPERED"],
        )

        # 2. Slide 4 图片横向拉伸 +25%
        def _m_stretch(n: str, d: bytes) -> bytes:
            if n != "ppt/slides/slide4.xml":
                return d
            s = d.decode("utf-8")
            s = re.sub(
                r'(<p:pic>.*?<a:ext cx=")(\d+)(" cy="\d+"/>)',
                lambda m: f"{m.group(1)}{int(int(m.group(2)) * 1.25)}{m.group(3)}",
                s, count=1, flags=re.S,
            )
            return s.encode("utf-8")
        _assert_tamper_caught("image_stretch", _m_stretch, ["IMAGE_STRETCHED"])

        # 3. 残留占位符提示词
        _assert_tamper_caught(
            "boilerplate",
            lambda n, d: d.decode("utf-8").replace("实验结果一：宽幅柱状图等比适配（Fig. 1）", "Click to add title").encode("utf-8")
            if n == "ppt/slides/slide4.xml" else d,
            ["BOILERPLATE_LEAK"],
        )

        # 4. 正文字号压到 7pt
        def _m_tiny_font(n: str, d: bytes) -> bytes:
            if n != "ppt/slides/slide3.xml":
                return d
            s = d.decode("utf-8")
            s = re.sub(r'(name="Body".*?<a:rPr[^>]*sz=")(\d+)(")', r"\g<1>700\g<3>", s, count=1, flags=re.S)
            return s.encode("utf-8")
        _assert_tamper_caught("tiny_font_7pt", _m_tiny_font, ["FONT_TOO_SMALL"])

        # 5. 断开 Slide 4 slideLayout 继承关系
        _assert_tamper_caught(
            "broken_layout",
            lambda n, d: d.replace(b"slideLayout3.xml", b"nonexistent_layout.xml")
            if n == "ppt/slides/_rels/slide4.xml.rels" else d,
            ["LAYOUT_NOT_INHERITED"],
        )

        # 6. 正文悬空引用 Fig. 9
        _assert_tamper_caught(
            "dangling_fig9",
            lambda n, d: d.decode("utf-8").replace("结合 Fig. 1 与 Fig. 2", "结合 Fig. 1 与 Fig. 9").encode("utf-8")
            if n == "ppt/slides/slide6.xml" else d,
            ["DANGLING_FIGURE_REF"],
        )

        # 7. XML 损坏
        bad_xml = work_dir / "tamper_corrupt_xml.pptx"
        _mutate_pptx(out_pptx, bad_xml, lambda n, d: b"<p:sld><broken" if n == "ppt/slides/slide2.xml" else d)
        v_xml = verify_adaptation(bad_xml, template_path=tpl)
        assert v_xml["overall_status"] == "fail" and not v_xml["checks"]["zip_xml_rels"]["ok"], "XML 损坏未被拦截！"
        print("[PASS] Test D-corrupt_xml: 成功拦截损坏 XML")

        # 8. result.json 缺少 output_contract 键
        bad_res = work_dir / "bad_result.json"
        write_json(bad_res, {"case_id": "SYNTH-TEST-001", "status": "completed"})
        v_res = verify_adaptation(out_pptx, template_path=tpl, case_json_path=case_json, result_json_path=bad_res)
        assert v_res["overall_status"] == "fail" and not v_res["checks"]["result_contract"]["ok"], "契约缺键未被拦截！"
        print("[PASS] Test D-missing_contract_key: 成功拦截契约缺键")

        # 非致命预警验证：标题轻微漂移 + 删页码 + 低对比灰字 → 记入 WARNING，不阻断 verify_adaptation 返回 pass
        def _m_warn_only(n: str, d: bytes) -> bytes:
            if n == "ppt/slides/slide5.xml":
                s = d.decode("utf-8")
                s = re.sub(r'(<p:cNvPr id="2" name="Title".*?<a:off x="\d+" y=")(\d+)(")',
                           lambda m: f"{m.group(1)}{int(m.group(2)) + int(0.30 * EMU_PER_INCH)}{m.group(3)}", s, count=1, flags=re.S)
                s = re.sub(r'<p:sp><p:nvSpPr><p:cNvPr id="\d+" name="SlideNumber".*?</p:sp>', "", s, flags=re.S)
                return s.encode("utf-8")
            if n == "ppt/slides/slide3.xml":
                return re.sub(r'(name="Body".*?<a:solidFill>)<a:schemeClr val="[^"]+"/>(</a:solidFill>)',
                              r'\g<1><a:srgbClr val="D9D9D9"/>\g<2>', d.decode("utf-8"), count=1, flags=re.S).encode("utf-8")
            return d
        warn_pptx = work_dir / "warn_only.pptx"
        _mutate_pptx(out_pptx, warn_pptx, _m_warn_only)
        w_audit = audit_deck(warn_pptx, template_path=tpl, manifest=manifest)
        w_codes = {f["code"] for f in w_audit["findings"] if f["severity"] == "warning"}
        assert {"TITLE_BBOX_DRIFT", "MISSING_PAGE_NUMBER", "LOW_CONTRAST"} <= w_codes, f"预警未记录: {w_codes}"
        assert verify_adaptation(warn_pptx, template_path=tpl, manifest_path=out_dir / "adaptation_manifest.json")["overall_status"] == "pass"
        print("[PASS] Test D-warnings_nonblocking: 漂移/缺页码/低对比降级为 WARNING 且不阻断退出码 0")

        # --- Test E: run_adapt.py --auto 非固定嵌套文件名 + 锁页数自动识别 + Blank 避让 ---
        auto_in = root / "auto_input"
        (auto_in / "brand").mkdir(parents=True)
        (auto_in / "drafts").mkdir(parents=True)
        nested_tpl = auto_in / "brand" / "conference_style_kit.pptx"
        nested_draft = auto_in / "drafts" / "lab_paper_v3_slides.pptx"
        nested_case = auto_in / "case.json"
        nested_task = auto_in / "task.md"
        nested_tpl.write_bytes(tpl.read_bytes())
        nested_draft.write_bytes(out_pptx.read_bytes())
        write_json(nested_case, {
            "case_id": "AUTO-NONFIXED-002",
            "constraints": {"fixed_slide_count": True, "slide_count": 6},
            "output_contract": {"deck_file": "str", "evidence_map": "list", "deviation_summary": "dict", "render_status": "str"},
        })
        nested_task.write_text("# Task\n请保持严格 6 页并套入会议品牌样式。\n", encoding="utf-8")
        auto_work = root / "auto_work"
        auto_out = root / "auto_out"
        rc_auto = run_adapt_main([
            "--auto",
            "--input-dir", str(auto_in),
            "--work-dir", str(auto_work),
            "--out-dir", str(auto_out),
        ])
        assert rc_auto == 0, f"run_adapt.py --auto 失败: rc={rc_auto}"
        im = read_json(auto_work / "input_manifest.json")
        assert im["detected_template_pptx"].endswith("conference_style_kit.pptx"), f"模板误识别: {im}"
        assert im["detected_source_pptx"].endswith("lab_paper_v3_slides.pptx"), f"草稿误识别: {im}"
        assert im["auto_no_split"] is True, "未能自动识别锁页数约束"
        auto_res = read_json(auto_out / "result.json")
        assert auto_res["case_id"] == "AUTO-NONFIXED-002"
        assert all(k in auto_res for k in ("deck_file", "evidence_map", "deviation_summary", "render_status"))
        auto_ver = read_json(auto_out / "verification_report.json")
        assert auto_ver["overall_status"] == "pass" and auto_ver["checks"]["all_inputs_immutable"]["ok"] is True
        print("[PASS] Test E: run_adapt.py --auto（非固定嵌套文件名自动区分模板/草稿 + 锁页数 + 全输入哈希不变）通过")

        # --- Test F: PIL 空白/裁剪检测与 slides_overview.png 合成 ---
        if importlib.util.find_spec("PIL") is not None:
            qa_dir = root / "pil_qa"
            qa_dir.mkdir()
            p1, p2, p3 = qa_dir / "slide-1.png", qa_dir / "slide-2.png", qa_dir / "slide-3.png"
            _write_png(p1, 480, 270, (19, 64, 116))
            _write_png(p2, 480, 270, (42, 157, 143))
            from PIL import Image  # type: ignore

            Image.new("RGB", (480, 270), (255, 255, 255)).save(p3, format="PNG")
            qa = inspect_rendered_pngs([p1, p2, p3], expected_aspect=16 / 9)
            assert qa["checked"] is True and 3 in qa["blank_pages"], f"未检出空白页: {qa}"
            ov = build_slides_overview_png([p1, p2, p3], qa_dir / "slides_overview.png", cols=2, flagged_slides={3})
            assert ov is not None and ov.is_file() and ov.stat().st_size > 1000
            print("[PASS] Test F: PIL 空白检测与 slides_overview.png 网格总览合成通过")
        else:
            print("[SKIP] Test F: 当前解释器未安装 PIL，跳过 PNG 质检测试")

        # --- Test G: 真 python-pptx 套模写入通道（若环境已装 python-pptx） ---
        if importlib.util.find_spec("pptx") is not None:
            pptx_eng_out = out_dir / "adapted_python_pptx.pptx"
            pptx_eng_man = adapt_deck(
                tpl, load_content_json(content_json), pptx_eng_out,
                profile=profile, engine="python-pptx", case_json_path=case_json, source_paths=[content_json],
            )
            assert pptx_eng_man["engine_used"] == "python-pptx"
            _assert_rpr_schema_order(pptx_eng_out)
            pptx_eng_ver = verify_adaptation(pptx_eng_out, template_path=tpl)
            assert pptx_eng_ver["overall_status"] == "pass", f"python-pptx 通道终检失败: {pptx_eng_ver['errors']}"
            assert pptx_eng_ver["checks"]["independent_audit"]["template_parts_intact"] is True
            assert pptx_eng_ver["checks"]["independent_audit"]["all_layouts_inherited"] is True
            # 验证原生表格与备注留存、图片畸变 <1%
            with zipfile.ZipFile(pptx_eng_out, "r") as zf:
                s6_xml = zf.read("ppt/slides/slide6.xml").decode("utf-8")
                assert "<a:tbl>" in s6_xml, "python-pptx 通道丢失了原生表格！"
                assert any("notesSlide" in n for n in zf.namelist()), "python-pptx 通道丢失了备注页！"
            eng_audit = audit_deck(pptx_eng_out, template_path=tpl, manifest=pptx_eng_man)
            for sl in eng_audit["slides"]:
                for im_info in sl.get("images", []):
                    assert im_info["distortion_pct"] < 1.0, f"python-pptx 图片畸变 >= 1%: {im_info}"
            assert eng_audit["summary"]["errors"] == 0, f"python-pptx 审计错误: {eng_audit['findings']}"
            print("[PASS] Test G: 真 python-pptx 写入通道（layout 继承 + theme 零变 + XML 顺序 + 双字体 + 原生表格 + 畸变 <1%）通过")
        else:
            print("[SKIP] Test G: 当前解释器未安装 python-pptx，跳过真 python-pptx 通道测试")

        # --- Test H: 递归多页溢出拆分 + Blank 模板 Logo 避让 + 空 a:ea 自动探测 ---
        blank_tpl = root / "blank_brand_template.pptx"
        _build_blank_logo_template(blank_tpl, empty_ea=True)
        blank_prof = inspect_template(blank_tpl)
        assert blank_prof["recommended_fonts"]["fonts"]["minor_ea"].lower() != "calibri", "空 ea 不得回退成纯拉丁字体 Calibri！"
        super_long = [
            f"条目 {i}: 用于验证多页递归拆分（>2 页）与 Blank 版式顶部 0.9 in 页眉横条避让的长文本段落。"
            f" Extended English validation sentence {i} ensuring >=11pt readability across split slides."
            for i in range(1, 33)
        ]
        blank_data = {
            "metadata": {"title": "Blank Fallback Test", "footer_text": "Brand Blank Deck"},
            "slides": [
                {"role": "cover", "title": "Blank 模板自适应封面", "subtitle": "无占位符 + 固定页眉横条"},
                {"role": "content", "title": "超长 32 条递归续页页", "bullets": super_long},
            ],
        }
        blank_out = out_dir / "blank_adapted.pptx"
        blank_man = adapt_deck(blank_tpl, blank_data, blank_out, profile=blank_prof, allow_split=True)
        assert blank_man["slide_count"] >= 3, f"32 条超长要点应拆为 >=3 页，实际 {blank_man['slide_count']}"
        assert blank_man["fonts_used"]["minor_ea"].lower() != "calibri", "写入东亚字体不得为 Calibri"
        assert all((s["body_pt"] or 15) >= 11.0 for s in blank_man["slides"])
        with zipfile.ZipFile(blank_out, "r") as zf:
            s2 = zf.read("ppt/slides/slide2.xml").decode("utf-8")
            m_y = re.search(r'name="Title".*?<a:off x="\d+" y="(\d+)"', s2, flags=re.S)
            assert m_y and int(m_y.group(1)) >= int(0.95 * EMU_PER_INCH), f"Blank 标题未避让 0.9 in 页眉横条: {m_y}"
        assert verify_adaptation(blank_out, template_path=blank_tpl, manifest_path=None)["overall_status"] == "pass"
        print("[PASS] Test H: 递归多页溢出拆分 + Blank 模板横条避让 + 空 a:ea 自动探测通过")

        # --- Test I: v3 四大算法定量消融基准 ---
        # I1. MaxRects-BSSF 复杂障碍（顶栏 + 左竖条 + 右上 Logo + 底栏）零重叠与高利用率
        cx_i, cy_i = 12192000, 6858000
        complex_obs = [
            {"name": "TopBar", "bbox": {"x": 0, "y": 0, "cx": cx_i, "cy": int(0.65 * EMU_PER_INCH)}},
            {"name": "LeftBar", "bbox": {"x": 0, "y": 0, "cx": int(1.05 * EMU_PER_INCH), "cy": cy_i}},
            {"name": "TopRightLogo", "bbox": {"x": int(11.15 * EMU_PER_INCH), "y": int(0.75 * EMU_PER_INCH), "cx": int(1.85 * EMU_PER_INCH), "cy": int(0.95 * EMU_PER_INCH)}},
            {"name": "BottomBar", "bbox": {"x": 0, "y": int(7.05 * EMU_PER_INCH), "cx": cx_i, "cy": int(0.45 * EMU_PER_INCH)}},
        ]
        sc = solve_safe_canvas(cx_i, cy_i, reserved_regions=complex_obs, is_cover=False)
        for ob in complex_obs:
            for slot_name in ("title_box", "body_box", "footer_box", "num_box"):
                assert not rects_overlap(sc[slot_name], ob["bbox"]), f"MaxRects {slot_name} 与 {ob['name']} 重叠！"
        assert not rects_overlap(sc["title_box"], sc["body_box"]), "标题与正文重叠！"
        assert sc["free_area_ratio"] >= 0.65, f"MaxRects 利用率偏低: {sc['free_area_ratio']}"
        print(f"[PASS] Test I1 (MaxRects-BSSF): 0 重叠，版心有效利用率={sc['free_area_ratio']*100:.1f}%")

        # I2. 多图最优网格枚举 vs 简单单行等分（3 张混比图: 3:1 + 1:1 + 1:2）
        mixed_figs = [
            {"id": "W", "src_w": 1800, "src_h": 600, "caption": "Wide 3:1"},
            {"id": "S", "src_w": 900, "src_h": 900, "caption": "Square 1:1"},
            {"id": "T", "src_w": 600, "src_h": 1200, "caption": "Tall 1:2"},
        ]
        fig_box = {"x": 0, "y": 0, "cx": int(12.0 * EMU_PER_INCH), "cy": int(4.8 * EMU_PER_INCH)}
        gap_f = int(0.16 * EMU_PER_INCH)
        cap_f = int(0.42 * EMU_PER_INCH)
        opt_grid = solve_optimal_image_grid(mixed_figs, fig_box, gap_emu=gap_f, caption_h_emu=cap_f)
        # 计算简单 1 行 3 等分面积作为基线
        eq_slot_w = (fig_box["cx"] - 2 * gap_f) // 3
        eq_area = 0
        from template_common import compute_contain_fit as _ccf
        for mf in mixed_figs:
            ef = _ccf(mf["src_w"], mf["src_h"], 0, 0, eq_slot_w, fig_box["cy"] - cap_f)
            eq_area += ef["cx"] * ef["cy"]
        gain_pct = (opt_grid["total_area_emu"] / max(1, eq_area) - 1.0) * 100.0
        assert opt_grid["max_distortion_pct"] < 0.05, f"多图畸变超标: {opt_grid['max_distortion_pct']}"
        assert gain_pct >= 30.0, f"最优网格相对等分提升不足: +{gain_pct:.1f}%"
        print(f"[PASS] Test I2 (Optimal Grid): {opt_grid['strategy']} 面积增益=+{gain_pct:.1f}%, fill={opt_grid['fill_ratio']*100:.1f}%, dist={opt_grid['max_distortion_pct']:.4f}%")

        # I3. WCAG 二分亮度优化（精确达标 + 低 ΔE76 + 保持原色相）
        wcag_cases = [("#93C5FD", "#FFFFFF", 4.5), ("#2D4F7C", "#0B2545", 4.5), ("#F59E0B", "#FFFFFF", 4.5)]
        for fg, bg, req in wcag_cases:
            res_c = optimize_contrast_color(fg, bg, req)
            assert res_c["contrast"] >= req, f"WCAG 优化未达标: {res_c}"
            naive_hex = "#000000" if wcag_contrast("#000000", bg) >= wcag_contrast("#FFFFFF", bg) else "#FFFFFF"
            assert res_c["delta_e"] < delta_e_lab(fg, naive_hex), f"ΔE 未优于黑白暴替: {res_c}"
            h0 = _rgb_to_hsl(*_hex_to_rgb(fg))[0]
            h1 = _rgb_to_hsl(*_hex_to_rgb(res_c["hex"]))[0]
            dh = min(abs(h0 - h1), 1.0 - abs(h0 - h1)) * 360.0
            assert dh <= 5.0, f"色相偏移过大 ({dh:.1f}°): {fg} -> {res_c['hex']}"
        print("[PASS] Test I3 (WCAG Binary Search): 3/3 精确 >=4.5:1，ΔE76 严格优于黑白替换且 |ΔH| <= 5°")

        # I4. 全册全局字号阶梯一致性（标准差降至 0，全部 >= 11pt）
        var_plans = [
            {"role": "cover", "title": {"font_pt": 36.0}},
            {"role": "content", "title": {"font_pt": 24.0}, "body": {"bullets": ["a"], "font_pt": 15.0}, "caption_pt": 10.5, "footer": {"font_pt": 9.5}, "slide_num_box": {"font_pt": 9.5}},
            {"role": "content", "title": {"font_pt": 20.0}, "body": {"bullets": ["b"], "font_pt": 12.0}, "caption_pt": 10.5, "footer": {"font_pt": 9.5}, "slide_num_box": {"font_pt": 9.5}},
            {"role": "content", "title": {"font_pt": 22.0}, "body": {"bullets": ["c"], "font_pt": 14.0}, "caption_pt": 10.5, "footer": {"font_pt": 9.5}, "slide_num_box": {"font_pt": 9.5}},
        ]
        lad = solve_global_font_ladder(var_plans, min_body_pt=11.0, max_body_pt=15.0)
        assert lad["body_std_before"] > 1.0 and lad["body_std_after"] == 0.0, f"字号未统一: {lad}"
        assert lad["unified_body_pt"] >= 11.0 and lad["title_std_after"] == 0.0
        print(f"[PASS] Test I4 (Global Font Ladder): 正文标准差 {lad['body_std_before']:.3f} -> {lad['body_std_after']:.3f} (统一 {lad['unified_body_pt']}pt)")

        # --- Test J: 真实 11 版式 Office 模板（python-pptx 默认母版）全 8 角色压测 ---
        if importlib.util.find_spec("pptx") is not None:
            from pptx import Presentation  # type: ignore

            office_tpl = root / "office_11_layouts.pptx"
            Presentation().save(str(office_tpl))
            off_prof = inspect_template(office_tpl)
            assert len(off_prof["layouts"]) == 11, f"预期 11 版式，实际 {len(off_prof['layouts'])}"
            fig3 = root / "fig3_wide31.png"
            fig4 = root / "fig4_sq.png"
            fig5 = root / "fig5_tall12.png"
            _write_png(fig3, 1800, 600, (37, 99, 235))
            _write_png(fig4, 900, 900, (15, 118, 110))
            _write_png(fig5, 600, 1200, (217, 119, 6))
            off_data = {
                "metadata": {"title": "Office 11-Layout Stress Test", "footer_text": "11-Layout Office QA"},
                "slides": [
                    {"role": "cover", "title": "11 版式真实 Office 模板全链路压测", "subtitle": "8 类角色匈牙利最优匹配"},
                    {"role": "section", "title": "第一部分：方法与几何算法"},
                    {"role": "content", "title": "纯文本要点页", "bullets": ["MaxRects 障碍规避", "全局统一字号阶梯", "见 Fig. 1 至 Fig. 5"]},
                    {"role": "content", "title": "单图全幅页", "figures": [{"id": "Fig. 1", "path": str(fig1), "caption": "单图宽幅"}]},
                    {"role": "two_content", "title": "双栏图文页", "bullets": ["左文右图继承 Two Content", "参考 Fig. 2"], "figures": [{"id": "Fig. 2", "path": str(fig2), "caption": "双栏竖图"}]},
                    {"role": "content", "title": "多图混比最优网格页", "figures": [
                        {"id": "Fig. 3", "path": str(fig3), "caption": "3:1 宽图"},
                        {"id": "Fig. 4", "path": str(fig4), "caption": "1:1 方图"},
                        {"id": "Fig. 5", "path": str(fig5), "caption": "1:2 竖图"},
                    ]},
                    {"role": "content", "title": "数据表页", "tables": [{"id": "Table 1", "caption": "消融对比", "headers": ["方法", "畸变", "重叠"], "rows": [["v3", "0.0%", "0"]]}]},
                    {"role": "conclusion", "title": "结论页", "bullets": ["全部 8 角色均零竖排误配", "见 Table 1"]},
                ],
            }
            off_out = out_dir / "office_11_adapted.pptx"
            off_man = adapt_deck(office_tpl, off_data, off_out, profile=off_prof, engine="python-pptx")
            write_json(out_dir / "office_11_manifest.json", off_man)
            _assert_rpr_schema_order(off_out)
            off_ver = verify_adaptation(off_out, template_path=office_tpl, manifest_path=out_dir / "office_11_manifest.json")
            assert off_ver["overall_status"] == "pass", f"11 版式压测失败: {off_ver['errors']}"
            assigns = off_man["solver_metrics"]["role_layout_assignments"]
            assert not any("vertical" in v.lower() for v in assigns.values()), f"误选竖排版式: {assigns}"
            assert off_man["solver_metrics"]["font_ladder"]["body_std_after"] == 0.0
            print(f"[PASS] Test J (11-Layout Office): assignments={assigns}, multi_fig={off_man['solver_metrics']['multi_fig_grids']}")
        else:
            print("[SKIP] Test J: 当前解释器未安装 python-pptx，跳过 11 版式真实模板压测")

        print("[ALL PASS] 全部可执行回归测试（含 4 大算法基准、自动入口、8 项致命篡改拦截）均通过！")
    return 0


if __name__ == "__main__":
    raise SystemExit(run_self_test())
