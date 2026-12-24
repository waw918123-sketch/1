#!/usr/bin/env python3
"""从学术提纲/源数据生成可编辑 16:9 .pptx 演示稿。

特性：
- 双通道架构：优先使用 python-pptx；缺失时使用纯标准库 OpenXML 打包生成合法可打开的 16:9 .pptx
  （含主题、母版、版式、演讲者备注母版、每页页脚/页码、演讲备注与可选原生内联数据图表）。
- 显式执行 chart_policy：
  * redraw_from_data：必须绑定真实数据表（CSV/JSON 或 inline_data），绝不生成随机/占位曲线；
  * cite_original_only：位图/原图不可臆造重绘，只插入占位引用框或原图位图并标注来源编号与原因。
- 输出 chart_manifest.json 与 deck_manifest.json，供后续编辑、diff 与独立核验脚本消费。
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_io import (
    atomic_write_json,
    parse_pptx,
    probe_environment,
    read_image_dimensions,
    safe_read_json,
    sha256_file,
    utc_now_iso,
    validate_pptx_integrity,
)

SLIDE_W = 12192000  # 16:9 13.333 in
SLIDE_H = 6858000   # 7.5 in
EMU_PER_INCH = 914400


def _load_chart_data(spec: dict[str, Any], base_dir: Path | None) -> tuple[list[str], list[dict[str, Any]], str]:
    """加载真实图表数据：返回 (categories, series_list, source_label)。无真实数据直接报错。"""
    source_file = spec.get("source_data")
    if source_file:
        p = Path(source_file)
        if not p.is_absolute() and base_dir is not None:
            p = base_dir / p
        if not p.exists():
            raise FileNotFoundError(f"redraw_from_data 缺少真实数据文件: {p}")
        if p.suffix.lower() == ".csv":
            with p.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = list(csv.DictReader(fh))
            if not reader:
                raise ValueError(f"数据表为空: {p}")
            cat_col = spec.get("category_col") or list(reader[0].keys())[0]
            val_cols = spec.get("value_cols") or [k for k in reader[0].keys() if k != cat_col]
            categories = [str(row[cat_col]) for row in reader]
            series = []
            for col in val_cols:
                vals = [float(row[col]) for row in reader]
                series.append({"name": str(col), "values": vals})
            return categories, series, p.name
        if p.suffix.lower() == ".json":
            data = safe_read_json(p)
            cats = [str(x) for x in data["categories"]]
            series = [
                {"name": str(s["name"]), "values": [float(v) for v in s["values"]]}
                for s in data["series"]
            ]
            return cats, series, p.name
        raise ValueError(f"不支持的数据文件格式: {p.suffix}")

    inline = spec.get("data")
    if isinstance(inline, dict) and inline.get("categories") and inline.get("series"):
        cats = [str(x) for x in inline["categories"]]
        series = [
            {"name": str(s["name"]), "values": [float(v) for v in s["values"]]}
            for s in inline["series"]
        ]
        if not cats or not series or any(len(s["values"]) != len(cats) for s in series):
            raise ValueError("inline chart data 维度不一致或为空")
        return cats, series, str(spec.get("source_ref") or "inline_verified_data")

    raise ValueError("chart_policy=redraw_from_data 必须提供真实 source_data 或完整 data，严禁编造占位曲线")


def _build_theme_xml(theme_cfg: dict[str, Any]) -> str:
    title_font = xml_escape(str(theme_cfg.get("title_font", "Calibri")))
    body_font = xml_escape(str(theme_cfg.get("body_font", "Calibri")))
    primary = str(theme_cfg.get("primary_color", "1B365D")).lstrip("#").upper()
    accent = str(theme_cfg.get("accent_color", "0072B2")).lstrip("#").upper()
    accent2 = str(theme_cfg.get("accent2_color", "D55E00")).lstrip("#").upper()
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="AcademicTheme">
  <a:themeElements>
    <a:clrScheme name="AcademicPalette">
      <a:dk1><a:srgbClr val="1A1A1A"/></a:dk1>
      <a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>
      <a:dk2><a:srgbClr val="{primary}"/></a:dk2>
      <a:lt2><a:srgbClr val="F2F4F8"/></a:lt2>
      <a:accent1><a:srgbClr val="{accent}"/></a:accent1>
      <a:accent2><a:srgbClr val="{accent2}"/></a:accent2>
      <a:accent3><a:srgbClr val="009E73"/></a:accent3>
      <a:accent4><a:srgbClr val="E69F00"/></a:accent4>
      <a:accent5><a:srgbClr val="56B4E9"/></a:accent5>
      <a:accent6><a:srgbClr val="CC79A7"/></a:accent6>
      <a:hlink><a:srgbClr val="{accent}"/></a:hlink>
      <a:folHlink><a:srgbClr val="666699"/></a:folHlink>
    </a:clrScheme>
    <a:fontScheme name="AcademicFonts">
      <a:majorFont><a:latin typeface="{title_font}"/><a:ea typeface="Microsoft YaHei"/><a:cs typeface="{title_font}"/></a:majorFont>
      <a:minorFont><a:latin typeface="{body_font}"/><a:ea typeface="Microsoft YaHei"/><a:cs typeface="{body_font}"/></a:minorFont>
    </a:fontScheme>
    <a:fmtScheme name="AcademicFmt">
      <a:fillStyleLst>
        <a:solidFill><a:schemeClr val="phClr"/></a:solidFill>
        <a:solidFill><a:schemeClr val="phClr"/></a:solidFill>
        <a:solidFill><a:schemeClr val="phClr"/></a:solidFill>
      </a:fillStyleLst>
      <a:lnStyleLst>
        <a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>
        <a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>
        <a:ln w="25400"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>
      </a:lnStyleLst>
      <a:effectStyleLst>
        <a:effectStyle><a:effectLst/></a:effectStyle>
        <a:effectStyle><a:effectLst/></a:effectStyle>
        <a:effectStyle><a:effectLst/></a:effectStyle>
      </a:effectStyleLst>
      <a:bgFillStyleLst>
        <a:solidFill><a:schemeClr val="phClr"/></a:solidFill>
        <a:solidFill><a:schemeClr val="phClr"/></a:solidFill>
        <a:solidFill><a:schemeClr val="phClr"/></a:solidFill>
      </a:bgFillStyleLst>
    </a:fmtScheme>
  </a:themeElements>
</a:theme>'''


def _build_slide_master_xml(footer_text: str) -> str:
    ft = xml_escape(footer_text)
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
             xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
             xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld name="AcademicMaster">
    <p:bg><p:bgPr><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill><a:effectLst/></p:bgPr></p:bg>
    <p:spTree>
      <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
      <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="2" name="MasterTopBar"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
        <p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{SLIDE_W}" cy="114300"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:schemeClr val="dk2"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr>
      </p:sp>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="3" name="MasterFooter"/><p:cNvSpPr/><p:nvPr><p:ph type="ftr" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr>
        <p:spPr><a:xfrm><a:off x="548640" y="6400800"/><a:ext cx="9144000" cy="304800"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>
        <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="zh-CN" sz="1000"><a:solidFill><a:srgbClr val="6B7280"/></a:solidFill></a:rPr><a:t>{ft}</a:t></a:r></a:p></p:txBody>
      </p:sp>
    </p:spTree>
  </p:cSld>
  <p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>
  <p:sldLayoutIdLst>
    <p:sldLayoutId id="2147483649" r:id="rId1"/>
  </p:sldLayoutIdLst>
  <p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles>
</p:sldMaster>'''


def _build_slide_layout_xml() -> str:
    return '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
             xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
             xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
             type="obj" preserve="1">
  <p:cSld name="AcademicContent">
    <p:spTree>
      <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
      <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
    </p:spTree>
  </p:cSld>
  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>
</p:sldLayout>'''


def _build_notes_master_xml() -> str:
    return '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:notesMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
               xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
               xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld>
    <p:spTree>
      <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
      <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
    </p:spTree>
  </p:cSld>
  <p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>
</p:notesMaster>'''


def _sp_textbox(
    shape_id: int,
    name: str,
    x: int,
    y: int,
    cx: int,
    cy: int,
    paragraphs: list[str],
    font_size_pt: int = 18,
    bold: bool = False,
    color_hex: str = "1A1A1A",
    ph_type: str | None = None,
    fill_hex: str | None = None,
    border_hex: str | None = None,
    align: str = "l",
    font_name: str = "Calibri",
) -> str:
    nv_ph = f'<p:ph type="{ph_type}"/>' if ph_type else ""
    fill_xml = (
        f'<a:solidFill><a:srgbClr val="{fill_hex.lstrip("#")}"/></a:solidFill>'
        if fill_hex
        else "<a:noFill/>"
    )
    ln_xml = (
        f'<a:ln w="12700"><a:solidFill><a:srgbClr val="{border_hex.lstrip("#")}"/></a:solidFill></a:ln>'
        if border_hex
        else "<a:ln><a:noFill/></a:ln>"
    )
    sz = int(font_size_pt * 100)
    b_attr = ' b="1"' if bold else ""
    p_xml_list: list[str] = []
    for text in paragraphs:
        esc = xml_escape(str(text))
        p_xml_list.append(
            f'<a:p><a:pPr algn="{align}" spcAft="60000"/>'
            f'<a:r><a:rPr lang="zh-CN" sz="{sz}"{b_attr}>'
            f'<a:solidFill><a:srgbClr val="{color_hex.lstrip("#")}"/></a:solidFill>'
            f'<a:latin typeface="{xml_escape(font_name)}"/>'
            f'<a:ea typeface="Microsoft YaHei"/>'
            f'</a:rPr><a:t>{esc}</a:t></a:r></a:p>'
        )
    if not p_xml_list:
        p_xml_list.append('<a:p><a:endParaRPr lang="zh-CN"/></a:p>')
    return (
        f'<p:sp>'
        f'<p:nvSpPr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/><p:cNvSpPr txBox="1"/><p:nvPr>{nv_ph}</p:nvPr></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>{fill_xml}{ln_xml}</p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" lIns="91440" tIns="45720" rIns="91440" bIns="45720"/><a:lstStyle/>'
        f'{"".join(p_xml_list)}</p:txBody>'
        f'</p:sp>'
    )


def _build_chart_xml(
    title: str,
    chart_kind: str,
    categories: list[str],
    series_list: list[dict[str, Any]],
) -> str:
    """生成带真实数据点缓存（strLit/numLit）的 OOXML 原生 chartSpace XML。"""
    palette = ["0072B2", "D55E00", "009E73", "E69F00", "56B4E9", "CC79A7"]
    ser_xml: list[str] = []
    for idx, ser in enumerate(series_list):
        color = palette[idx % len(palette)]
        cat_pts = "".join(
            f'<c:pt idx="{i}"><c:v>{xml_escape(str(c))}</c:v></c:pt>'
            for i, c in enumerate(categories)
        )
        val_pts = "".join(
            f'<c:pt idx="{i}"><c:v>{v}</c:v></c:pt>'
            for i, v in enumerate(ser["values"])
        )
        ser_xml.append(
            f'<c:ser>'
            f'<c:idx val="{idx}"/><c:order val="{idx}"/>'
            f'<c:tx><c:v>{xml_escape(str(ser["name"]))}</c:v></c:tx>'
            f'<c:spPr><a:solidFill><a:srgbClr val="{color}"/></a:solidFill></c:spPr>'
            f'<c:cat><c:strLit><c:ptCount val="{len(categories)}"/>{cat_pts}</c:strLit></c:cat>'
            f'<c:val><c:numLit><c:formatCode>General</c:formatCode><c:ptCount val="{len(ser["values"])}"/>{val_pts}</c:numLit></c:val>'
            f'</c:ser>'
        )
    if chart_kind == "line":
        body = f'<c:lineChart><c:grouping val="standard"/>{"".join(ser_xml)}<c:axId val="111"/><c:axId val="222"/></c:lineChart>'
    else:
        body = (
            f'<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/>'
            f'{"".join(ser_xml)}<c:axId val="111"/><c:axId val="222"/></c:barChart>'
        )
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <c:chart>
    <c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="zh-CN" sz="1400" b="1"/><a:t>{xml_escape(title)}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>
    <c:plotArea>
      <c:layout/>
      {body}
      <c:catAx><c:axId val="111"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="b"/><c:crossAx val="222"/><c:crosses val="autoZero"/></c:catAx>
      <c:valAx><c:axId val="222"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="l"/><c:crossAx val="111"/><c:crosses val="autoZero"/></c:valAx>
    </c:plotArea>
    <c:legend><c:legendPos val="b"/><c:overlay val="0"/></c:legend>
  </c:chart>
</c:chartSpace>'''


def _chart_graphic_frame(shape_id: int, name: str, x: int, y: int, cx: int, cy: int, rid: str) -> str:
    return (
        f'<p:graphicFrame>'
        f'<p:nvGraphicFramePr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/>'
        f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/chart">'
        f'<c:chart xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" '
        f'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="{rid}"/>'
        f'</a:graphicData></a:graphic>'
        f'</p:graphicFrame>'
    )


def _pic_element(shape_id: int, name: str, x: int, y: int, cx: int, cy: int, rid: str) -> str:
    return (
        f'<p:pic>'
        f'<p:nvPicPr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/>'
        f'<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
        f'<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
        f'</p:pic>'
    )


def _build_notes_xml(notes_text: str) -> str:
    lines = [ln for ln in notes_text.splitlines()] or [""]
    paras = "".join(
        f'<a:p><a:r><a:rPr lang="zh-CN" sz="1200"/><a:t>{xml_escape(ln)}</a:t></a:r></a:p>'
        for ln in lines
    )
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
         xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
         xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld>
    <p:spTree>
      <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
      <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="2" name="NotesPlaceholder"/><p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>
        <p:spPr><a:xfrm><a:off x="457200" y="457200"/><a:ext cx="5943600" cy="8229600"/></a:xfrm></p:spPr>
        <p:txBody><a:bodyPr/><a:lstStyle/>{paras}</p:txBody>
      </p:sp>
    </p:spTree>
  </p:cSld>
</p:notes>'''


def _fit_box_keep_aspect(max_x: int, max_y: int, max_cx: int, max_cy: int, px_w: int, px_h: int) -> tuple[int, int, int, int]:
    if px_w <= 0 or px_h <= 0:
        return max_x, max_y, max_cx, max_cy
    scale = min(max_cx / px_w, max_cy / px_h)
    cx = int(round(px_w * scale))
    cy = int(round(px_h * scale))
    x = max_x + (max_cx - cx) // 2
    y = max_y + (max_cy - cy) // 2
    return x, y, cx, cy


def _generate_stdlib_pptx(
    outline: dict[str, Any],
    out_path: Path,
    base_dir: Path | None,
) -> tuple[list[dict[str, Any]], str]:
    """纯标准库生成合法 16:9 OpenXML .pptx，返回 (chart_manifest, backend_name)。"""
    theme_cfg = outline.get("theme", {})
    footer_text = str(outline.get("footer") or outline.get("deck_title") or "Academic Presentation")
    title_font = str(theme_cfg.get("title_font", "Calibri"))
    body_font = str(theme_cfg.get("body_font", "Calibri"))
    primary = str(theme_cfg.get("primary_color", "1B365D")).lstrip("#").upper()

    slides_spec = outline.get("slides", [])
    if not slides_spec:
        raise ValueError("提纲 slides 列表不能为空")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    chart_manifest: list[dict[str, Any]] = []
    chart_counter = 0
    media_counter = 0
    media_exts: set[str] = set()

    files_to_write: dict[str, bytes] = {}
    override_entries: list[tuple[str, str]] = [
        ("/ppt/presentation.xml", "application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"),
        ("/ppt/presProps.xml", "application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"),
        ("/ppt/viewProps.xml", "application/vnd.openxmlformats-officedocument.presentationml.viewProps+xml"),
        ("/ppt/tableStyles.xml", "application/vnd.openxmlformats-officedocument.presentationml.tableStyles+xml"),
        ("/ppt/theme/theme1.xml", "application/vnd.openxmlformats-officedocument.theme+xml"),
        ("/ppt/slideMasters/slideMaster1.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"),
        ("/ppt/slideLayouts/slideLayout1.xml", "application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"),
        ("/ppt/notesMasters/notesMaster1.xml", "application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml"),
        ("/docProps/core.xml", "application/vnd.openxmlformats-package.core-properties+xml"),
        ("/docProps/app.xml", "application/vnd.openxmlformats-officedocument.extended-properties+xml"),
    ]

    pres_rels_xml: list[str] = [
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>',
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="notesMasters/notesMaster1.xml"/>',
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>',
        '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps" Target="presProps.xml"/>',
        '<Relationship Id="rId5" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/viewProps" Target="viewProps.xml"/>',
        '<Relationship Id="rId6" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/tableStyles" Target="tableStyles.xml"/>',
    ]
    sld_id_xml: list[str] = []

    for idx, sl in enumerate(slides_spec, start=1):
        pres_rid = f"rId{6 + idx}"
        sld_id = 255 + idx
        sld_id_xml.append(f'<p:sldId id="{sld_id}" r:id="{pres_rid}"/>')
        pres_rels_xml.append(
            f'<Relationship Id="{pres_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{idx}.xml"/>'
        )
        override_entries.append((f"/ppt/slides/slide{idx}.xml", "application/vnd.openxmlformats-officedocument.presentationml.slide+xml"))
        override_entries.append((f"/ppt/notesSlides/notesSlide{idx}.xml", "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"))

        s_rels = [
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>',
            f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide{idx}.xml"/>',
        ]
        next_srid = 3
        shapes_xml: list[str] = []
        shape_id = 2

        title = str(sl.get("title", f"Slide {idx}"))
        role = str(sl.get("role", ""))
        bullets = [str(b) for b in sl.get("bullets", [])]
        source_ref = str(sl.get("source_ref", ""))
        chart_spec = sl.get("chart")
        is_cover = sl.get("layout") == "title" or role == "cover"

        # 顶条与页脚（与母版视觉保持一致，且各自独立）
        if is_cover:
            shapes_xml.append(
                _sp_textbox(shape_id, "Title", 914400, 1828800, 10363200, 1463040, [title], font_size_pt=36, bold=True, color_hex=primary, ph_type="ctrTitle", align="ctr", font_name=title_font)
            )
            shape_id += 1
            sub_lines = [str(sl.get("subtitle", ""))] if sl.get("subtitle") else bullets
            if sub_lines:
                shapes_xml.append(
                    _sp_textbox(shape_id, "Subtitle", 1371600, 3566160, 9448800, 1280160, sub_lines, font_size_pt=18, color_hex="374151", ph_type="subTitle", align="ctr", font_name=body_font)
                )
                shape_id += 1
        else:
            shapes_xml.append(
                _sp_textbox(shape_id, "Title", 548640, 320040, 11094720, 685800, [title], font_size_pt=26, bold=True, color_hex=primary, ph_type="title", font_name=title_font)
            )
            shape_id += 1
            body_cx = 6035040 if chart_spec else 11094720
            if bullets:
                formatted = [b if b.startswith("•") or b.startswith("-") else f"• {b}" for b in bullets]
                shapes_xml.append(
                    _sp_textbox(shape_id, "Body", 548640, 1219200, body_cx, 4480560, formatted, font_size_pt=17, color_hex="1F2937", ph_type="body", font_name=body_font)
                )
                shape_id += 1

            if isinstance(chart_spec, dict):
                policy = str(chart_spec.get("chart_policy", "")).strip()
                caption = str(chart_spec.get("caption", "")).strip()
                chart_id = str(chart_spec.get("chart_id") or f"chart_{idx}")
                ref_label = str(chart_spec.get("source_ref") or source_ref or "")
                cx_area = 4846320
                x_area = 6797040
                y_area = 1219200
                cy_area = 3840480

                if policy == "redraw_from_data":
                    cats, series, src_label = _load_chart_data(chart_spec, base_dir)
                    chart_counter += 1
                    c_path = f"ppt/charts/chart{chart_counter}.xml"
                    c_rid = f"rId{next_srid}"
                    next_srid += 1
                    c_kind = str(chart_spec.get("kind", "bar"))
                    files_to_write[c_path] = _build_chart_xml(str(chart_spec.get("title", caption or chart_id)), c_kind, cats, series).encode("utf-8")
                    s_rels.append(
                        f'<Relationship Id="{c_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart{chart_counter}.xml"/>'
                    )
                    override_entries.append((f"/{c_path}", "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"))
                    shapes_xml.append(_chart_graphic_frame(shape_id, f"Chart_{chart_id}", x_area, y_area, cx_area, cy_area, c_rid))
                    shape_id += 1
                    chart_manifest.append({
                        "chart_id": chart_id,
                        "slide_index": idx,
                        "slide_id": str(sld_id),
                        "chart_policy": "redraw_from_data",
                        "chart_part": c_path,
                        "source_data": src_label,
                        "source_ref": ref_label,
                        "series_count": len(series),
                        "point_count": sum(len(s["values"]) for s in series),
                        "caption": caption,
                        "backend": "stdlib_openxml_inline_cache",
                    })
                elif policy == "cite_original_only":
                    img_file = chart_spec.get("image_path")
                    inserted_img = False
                    if img_file:
                        ip = Path(img_file)
                        if not ip.is_absolute() and base_dir is not None:
                            ip = base_dir / ip
                        if ip.exists():
                            img_bytes = ip.read_bytes()
                            ext = ip.suffix.lower().lstrip(".") or "png"
                            media_counter += 1
                            media_exts.add(ext)
                            m_part = f"ppt/media/image{media_counter}.{ext}"
                            m_rid = f"rId{next_srid}"
                            next_srid += 1
                            files_to_write[m_part] = img_bytes
                            s_rels.append(
                                f'<Relationship Id="{m_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/image{media_counter}.{ext}"/>'
                            )
                            dims = read_image_dimensions(img_bytes)
                            if dims:
                                px, py, pcx, pcy = _fit_box_keep_aspect(x_area, y_area, cx_area, cy_area, dims[0], dims[1])
                            else:
                                px, py, pcx, pcy = x_area, y_area, cx_area, cy_area
                            shapes_xml.append(_pic_element(shape_id, f"OriginalImg_{chart_id}", px, py, pcx, pcy, m_rid))
                            shape_id += 1
                            inserted_img = True
                    if not inserted_img:
                        reason = str(chart_spec.get("reason") or "位图/原图无原始数据表，仅引用原图，严禁臆造重绘")
                        shapes_xml.append(
                            _sp_textbox(
                                shape_id,
                                f"ChartRefBox_{chart_id}",
                                x_area,
                                y_area,
                                cx_area,
                                cy_area,
                                [f"[仅引用原图] {ref_label or chart_id}", reason],
                                font_size_pt=13,
                                color_hex="374151",
                                fill_hex="F3F4F6",
                                border_hex="9CA3AF",
                                align="ctr",
                                font_name=body_font,
                            )
                        )
                        shape_id += 1
                    chart_manifest.append({
                        "chart_id": chart_id,
                        "slide_index": idx,
                        "slide_id": str(sld_id),
                        "chart_policy": "cite_original_only",
                        "chart_part": None,
                        "source_data": None,
                        "source_ref": ref_label,
                        "reason": str(chart_spec.get("reason") or "仅引用原图，不可从位图臆造曲线"),
                        "caption": caption,
                        "inserted_image": inserted_img,
                    })
                else:
                    raise ValueError(f"第 {idx} 页 chart_policy 非法: {policy!r}（仅允许 redraw_from_data 或 cite_original_only）")

                if caption:
                    shapes_xml.append(
                        _sp_textbox(shape_id, f"ChartCaption_{chart_id}", x_area, y_area + cy_area + 91440, cx_area, 594360, [caption], font_size_pt=11, color_hex="4B5563", font_name=body_font)
                    )
                    shape_id += 1

        if source_ref:
            shapes_xml.append(
                _sp_textbox(shape_id, "SourceRef", 548640, 5852160, 11094720, 365760, [f"证据定位: {source_ref}"], font_size_pt=10, color_hex="6B7280", font_name=body_font)
            )
            shape_id += 1

        # 页脚与页码
        shapes_xml.append(
            _sp_textbox(shape_id, "Footer", 548640, 6400800, 9144000, 304800, [footer_text], font_size_pt=10, color_hex="6B7280", ph_type="ftr", font_name=body_font)
        )
        shape_id += 1
        shapes_xml.append(
            _sp_textbox(shape_id, "SlideNumber", 10515600, 6400800, 1127760, 304800, [str(idx)], font_size_pt=10, color_hex="6B7280", ph_type="sldNum", align="r", font_name=body_font)
        )

        slide_xml = f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
       xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
       xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">
  <p:cSld>
    <p:spTree>
      <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
      <p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>
      {"".join(shapes_xml)}
    </p:spTree>
  </p:cSld>
  <p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>
</p:sld>'''
        files_to_write[f"ppt/slides/slide{idx}.xml"] = slide_xml.encode("utf-8")
        files_to_write[f"ppt/slides/_rels/slide{idx}.xml.rels"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + "".join(s_rels)
            + "</Relationships>"
        ).encode("utf-8")

        notes_text = str(sl.get("notes") or "")
        files_to_write[f"ppt/notesSlides/notesSlide{idx}.xml"] = _build_notes_xml(notes_text).encode("utf-8")
        files_to_write[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="../notesMasters/notesMaster1.xml"/>'
            f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../slides/slide{idx}.xml"/>'
            "</Relationships>"
        ).encode("utf-8")

    # 公共与母版部件
    files_to_write["ppt/theme/theme1.xml"] = _build_theme_xml(theme_cfg).encode("utf-8")
    files_to_write["ppt/slideMasters/slideMaster1.xml"] = _build_slide_master_xml(footer_text).encode("utf-8")
    files_to_write["ppt/slideMasters/_rels/slideMaster1.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
        "</Relationships>"
    ).encode("utf-8")
    files_to_write["ppt/slideLayouts/slideLayout1.xml"] = _build_slide_layout_xml().encode("utf-8")
    files_to_write["ppt/slideLayouts/_rels/slideLayout1.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        "</Relationships>"
    ).encode("utf-8")
    files_to_write["ppt/notesMasters/notesMaster1.xml"] = _build_notes_master_xml().encode("utf-8")
    files_to_write["ppt/notesMasters/_rels/notesMaster1.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
        "</Relationships>"
    ).encode("utf-8")

    files_to_write["ppt/presentation.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        '<p:notesMasterIdLst><p:notesMasterId r:id="rId2"/></p:notesMasterIdLst>'
        f'<p:sldIdLst>{"".join(sld_id_xml)}</p:sldIdLst>'
        f'<p:sldSz cx="{SLIDE_W}" cy="{SLIDE_H}" type="screen16x9"/>'
        '<p:notesSz cx="6858000" cy="9144000"/>'
        '<p:defaultTextStyle/></p:presentation>'
    ).encode("utf-8")
    files_to_write["ppt/_rels/presentation.xml.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        + "".join(pres_rels_xml)
        + "</Relationships>"
    ).encode("utf-8")
    files_to_write["ppt/presProps.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentationPr xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>'
    ).encode("utf-8")
    files_to_write["ppt/viewProps.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:viewPr xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>'
    ).encode("utf-8")
    files_to_write["ppt/tableStyles.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<a:tblStyleLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" def="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}"/>'
    ).encode("utf-8")
    files_to_write["_rels/.rels"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        "</Relationships>"
    ).encode("utf-8")

    deck_title = xml_escape(str(outline.get("deck_title", "Academic Presentation")))
    now_iso = utc_now_iso()
    files_to_write["docProps/core.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f"<dc:title>{deck_title}</dc:title>"
        "<dc:creator>academic-ppt-generation-editing</dc:creator>"
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{now_iso}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now_iso}</dcterms:modified>'
        "</cp:coreProperties>"
    ).encode("utf-8")
    files_to_write["docProps/app.xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties">'
        f"<Application>academic-ppt-generation-editing</Application><Slides>{len(slides_spec)}</Slides>"
        "</Properties>"
    ).encode("utf-8")

    defaults = [
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
        '<Default Extension="xml" ContentType="application/xml"/>',
    ]
    mime_map = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "gif": "image/gif", "bmp": "image/bmp"}
    for ext in sorted(media_exts):
        if ext in mime_map:
            defaults.append(f'<Default Extension="{ext}" ContentType="{mime_map[ext]}"/>')
    overrides = [f'<Override PartName="{p}" ContentType="{ct}"/>' for p, ct in override_entries]
    files_to_write["[Content_Types].xml"] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        + "".join(defaults)
        + "".join(overrides)
        + "</Types>"
    ).encode("utf-8")

    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for part_name in sorted(files_to_write):
            zf.writestr(part_name, files_to_write[part_name])

    return chart_manifest, "stdlib-openxml"


def _generate_python_pptx(
    outline: dict[str, Any],
    out_path: Path,
    base_dir: Path | None,
) -> tuple[list[dict[str, Any]], str]:
    """优先使用 python-pptx 生成可编辑 16:9 .pptx（原生图表可嵌入真实数据工作簿）。"""
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches, Pt

    prs = Presentation()
    prs.slide_width = SLIDE_W
    prs.slide_height = SLIDE_H
    theme_cfg = outline.get("theme", {})
    footer_text = str(outline.get("footer") or outline.get("deck_title") or "Academic Presentation")
    primary_hex = str(theme_cfg.get("primary_color", "1B365D")).lstrip("#")
    primary = RGBColor.from_string(primary_hex)
    blank = prs.slide_layouts[6]
    chart_manifest: list[dict[str, Any]] = []

    for idx, sl in enumerate(outline.get("slides", []), start=1):
        slide = prs.slides.add_slide(blank)
        title = str(sl.get("title", f"Slide {idx}"))
        bullets = [str(b) for b in sl.get("bullets", [])]
        source_ref = str(sl.get("source_ref", ""))
        chart_spec = sl.get("chart")

        # 标题框
        tb_t = slide.shapes.add_textbox(Inches(0.6), Inches(0.35), Inches(12.1), Inches(0.75))
        tb_t.name = "Title"
        p_t = tb_t.text_frame.paragraphs[0]
        r_t = p_t.add_run()
        r_t.text = title
        r_t.font.size = Pt(26)
        r_t.font.bold = True
        r_t.font.color.rgb = primary

        if bullets:
            bw = 6.6 if chart_spec else 12.1
            tb_b = slide.shapes.add_textbox(Inches(0.6), Inches(1.3), Inches(bw), Inches(4.8))
            tb_b.name = "Body"
            tf = tb_b.text_frame
            tf.word_wrap = True
            for bi, b in enumerate(bullets):
                p = tf.paragraphs[0] if bi == 0 else tf.add_paragraph()
                p.text = b if b.startswith("•") or b.startswith("-") else f"• {b}"
                p.font.size = Pt(17)

        if isinstance(chart_spec, dict):
            policy = str(chart_spec.get("chart_policy", "")).strip()
            caption = str(chart_spec.get("caption", "")).strip()
            chart_id = str(chart_spec.get("chart_id") or f"chart_{idx}")
            ref_label = str(chart_spec.get("source_ref") or source_ref or "")
            if policy == "redraw_from_data":
                cats, series, src_label = _load_chart_data(chart_spec, base_dir)
                cdata = CategoryChartData()
                cdata.categories = cats
                for s in series:
                    cdata.add_series(s["name"], s["values"])
                ctype = XL_CHART_TYPE.LINE if chart_spec.get("kind") == "line" else XL_CHART_TYPE.COLUMN_CLUSTERED
                gframe = slide.shapes.add_chart(ctype, Inches(7.4), Inches(1.3), Inches(5.3), Inches(4.2), cdata)
                gframe.name = f"Chart_{chart_id}"
                chart_manifest.append({
                    "chart_id": chart_id,
                    "slide_index": idx,
                    "slide_id": str(slide.slide_id),
                    "chart_policy": "redraw_from_data",
                    "source_data": src_label,
                    "source_ref": ref_label,
                    "series_count": len(series),
                    "point_count": sum(len(s["values"]) for s in series),
                    "caption": caption,
                    "backend": "python-pptx",
                })
            elif policy == "cite_original_only":
                tb_c = slide.shapes.add_textbox(Inches(7.4), Inches(1.3), Inches(5.3), Inches(4.2))
                tb_c.name = f"ChartRefBox_{chart_id}"
                p = tb_c.text_frame.paragraphs[0]
                p.text = f"[仅引用原图] {ref_label or chart_id}\n{chart_spec.get('reason', '无原始数据表，禁止臆造重绘')}"
                p.font.size = Pt(13)
                chart_manifest.append({
                    "chart_id": chart_id,
                    "slide_index": idx,
                    "slide_id": str(slide.slide_id),
                    "chart_policy": "cite_original_only",
                    "chart_part": None,
                    "source_data": None,
                    "source_ref": ref_label,
                    "reason": str(chart_spec.get("reason") or "仅引用原图"),
                    "caption": caption,
                    "inserted_image": False,
                })
            else:
                raise ValueError(f"第 {idx} 页 chart_policy 非法: {policy!r}")
            if caption:
                tb_cap = slide.shapes.add_textbox(Inches(7.4), Inches(5.6), Inches(5.3), Inches(0.65))
                tb_cap.name = f"ChartCaption_{chart_id}"
                tb_cap.text_frame.text = caption
                tb_cap.text_frame.paragraphs[0].font.size = Pt(11)

        if source_ref:
            tb_ref = slide.shapes.add_textbox(Inches(0.6), Inches(6.4), Inches(12.1), Inches(0.4))
            tb_ref.name = "SourceRef"
            tb_ref.text_frame.text = f"证据定位: {source_ref}"
            tb_ref.text_frame.paragraphs[0].font.size = Pt(10)

        tb_f = slide.shapes.add_textbox(Inches(0.6), Inches(6.95), Inches(10.0), Inches(0.35))
        tb_f.name = "Footer"
        tb_f.text_frame.text = footer_text
        tb_f.text_frame.paragraphs[0].font.size = Pt(10)

        tb_n = slide.shapes.add_textbox(Inches(11.5), Inches(6.95), Inches(1.2), Inches(0.35))
        tb_n.name = "SlideNumber"
        tb_n.text_frame.text = str(idx)
        tb_n.text_frame.paragraphs[0].font.size = Pt(10)

        notes = str(sl.get("notes") or "")
        if notes:
            slide.notes_slide.notes_text_frame.text = notes

    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    return chart_manifest, "python-pptx"


def generate_deck(outline_path: Path, out_pptx: Path, manifest_dir: Path | None = None, force_stdlib: bool = False) -> dict[str, Any]:
    """生成演示稿并同步写出 chart_manifest.json 与 deck_manifest.json。"""
    outline = safe_read_json(outline_path)
    env = probe_environment()
    base_dir = outline_path.parent
    if env["python_modules"].get("pptx") and not force_stdlib:
        chart_manifest, backend = _generate_python_pptx(outline, out_pptx, base_dir)
    else:
        chart_manifest, backend = _generate_stdlib_pptx(outline, out_pptx, base_dir)

    integrity_errors = validate_pptx_integrity(out_pptx)
    if integrity_errors:
        raise RuntimeError(f"生成的 .pptx 未通过完整性校验: {integrity_errors}")

    parsed = parse_pptx(out_pptx)
    out_dir = manifest_dir or out_pptx.parent
    atomic_write_json(out_dir / "chart_manifest.json", {"charts": chart_manifest, "updated_at": utc_now_iso()})
    summary = {
        "deck_file": out_pptx.name,
        "deck_sha256": sha256_file(out_pptx),
        "backend": backend,
        "slide_count": parsed["slide_count"],
        "chart_count": len(chart_manifest),
        "protected_parts_count": len(parsed["protected_hashes"]),
        "generated_at": utc_now_iso(),
    }
    atomic_write_json(out_dir / "deck_manifest.json", summary)
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="从提纲/数据生成可编辑学术 .pptx（python-pptx 优先 + 纯标准库 OpenXML 兜底）")
    ap.add_argument("--outline", required=True, help="提纲 JSON 路径")
    ap.add_argument("--out", required=True, help="输出 .pptx 路径")
    ap.add_argument("--manifest-dir", default=None, help="清单输出目录（默认与 --out 同目录）")
    ap.add_argument("--force-stdlib", action="store_true", help="强制使用纯标准库 OpenXML 后端")
    args = ap.parse_args()

    res = generate_deck(
        Path(args.outline),
        Path(args.out),
        Path(args.manifest_dir) if args.manifest_dir else None,
        force_stdlib=args.force_stdlib,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
