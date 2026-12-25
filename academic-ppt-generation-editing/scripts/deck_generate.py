#!/usr/bin/env python3
"""从学术提纲/源数据生成可编辑 16:9 .pptx 演示稿（v2 双字体 + 学术排版增强版）。

特性：
- 双通道架构：优先使用 python-pptx（支持模板母版继承、内嵌真实工作簿图表、表格、原图等比插入）；
  缺失时使用纯标准库 OpenXML 打包生成合法可打开的 16:9 .pptx。
- 中英双字体自动探测绑定：调用 deck_io.detect_cjk_and_latin_fonts() 为主题、正文、标题、
  KPI 卡片、表格、图注、图表标题、页脚与备注同步写入 a:latin + a:ea（严格保证 a:solidFill 先于 a:latin/a:ea）。
- 学术排版与 >=11pt 防溢出：顶部强调条、章节标签、可选 KPI 卡片行、左文右图双栏、统一页脚页码与自适应字号。
- 显式执行 chart_policy：
  * redraw_from_data：必须绑定真实数据表（CSV/JSON 或 inline_data），绝不生成随机/占位曲线；
  * cite_original_only：位图/原图严禁臆造重绘，有原图则等比居中嵌入，无原图则诚实标注引用说明。
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_io import (
    NS,
    _RPR_ORDER,
    atomic_write_json,
    detect_cjk_and_latin_fonts,
    ensure_run_fonts,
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
MIN_BODY_FONT_PT = 11

ROLE_LABELS = {
    "cover": "COVER",
    "background": "背景 / 问题",
    "intro": "背景 / 问题",
    "problem": "研究问题",
    "method": "方法与设计",
    "methods": "方法与设计",
    "results": "核心结果",
    "result": "核心结果",
    "ablation": "消融实验",
    "evidence_bitmap": "原图证据",
    "discussion": "讨论分析",
    "limitations": "限制与边界",
    "conclusion": "结论与计划",
    "appendix": "附录",
}

PALETTE = ["0072B2", "D55E00", "009E73", "E69F00", "56B4E9", "CC79A7"]


def _resolve_fonts(theme_cfg: dict[str, Any]) -> tuple[str, str, str]:
    """返回 (title_latin_font, body_latin_font, cjk_font)。"""
    detected = detect_cjk_and_latin_fonts()
    latin_def = detected["latin_font"]
    cjk_def = detected["cjk_font"]
    title_font = str(theme_cfg.get("title_font") or latin_def)
    body_font = str(theme_cfg.get("body_font") or latin_def)
    cjk_font = str(theme_cfg.get("cjk_font") or cjk_def)
    return title_font, body_font, cjk_font


def _estimate_visual_width(text: str) -> float:
    """按 CJK≈1.0em、ASCII≈0.56em 估算行宽（单位 em）。"""
    total = 0.0
    for ch in text:
        total += 1.0 if ord(ch) > 127 else 0.56
    return total


def _adaptive_font_pt(
    lines: list[str],
    box_cx_emu: int,
    box_cy_emu: int,
    base_pt: int = 16,
    min_pt: int = MIN_BODY_FONT_PT,
) -> int:
    """根据文本总量与框尺寸自适应缩字，下限严格 >=11pt 防溢出。"""
    if not lines or box_cx_emu <= 0 or box_cy_emu <= 0:
        return max(min_pt, base_pt)
    w_pt = max(box_cx_emu / 12700.0 - 18.0, 40.0)
    h_pt = max(box_cy_emu / 12700.0 - 12.0, 24.0)
    for pt in range(base_pt, min_pt - 1, -1):
        est_lines = 0.0
        for ln in lines:
            for sub in (ln.splitlines() or [""]):
                vis_w = max(_estimate_visual_width(sub) * pt, 1.0)
                est_lines += max(1, int((vis_w + w_pt - 0.1) // w_pt))
        needed_h = est_lines * pt * 1.38 + len(lines) * 4.5
        if needed_h <= h_pt * 1.02:
            return pt
    return min_pt


_ORDERED_COL_RE = re.compile(
    r"(?:time|date|year|month|day|week|quarter|epoch|step|iter|round|hour|min|sec|ms|temp|conc|dose|gradient|lr|时间|年份|日期|月份|轮次|迭代|温度|浓度|剂量|梯度|步数)",
    re.IGNORECASE,
)
_ORDERED_VAL_RE = re.compile(r"^(?:(?:19|20)\d{2}(?:[-/]\d{1,2}(?:[-/]\d{1,2})?)?|Q[1-4]|(?:19|20)\d{2}Q[1-4]|(?:epoch|step|round|iter|t)\s*\d+|第\s*\d+\s*[轮步天月周期])$", re.IGNORECASE)
_NUM_WITH_UNIT_VAL_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)\s*(?:%|ms|μs|s|min|h|°C|℃|K|nm|μm|mm|cm|m|mg|g|kg|nM|μM|mM|M|Hz|kHz|MHz|V|mV|W|GB|MB)?$")
_SCATTER_HINT_RE = re.compile(r"(?:scatter|corr|relation|vs\b|散点|相关|回归)", re.IGNORECASE)


def _try_parse_numeric_axis(categories: list[str]) -> list[float] | None:
    vals: list[float] = []
    for c in categories:
        m = _NUM_WITH_UNIT_VAL_RE.match(str(c).strip())
        if not m:
            return None
        vals.append(float(m.group(1)))
    return vals if vals else None


def select_chart_type(
    categories: list[str],
    series_list: list[dict[str, Any]],
    cat_col_name: str = "",
    requested_kind: str = "auto",
    title_hint: str = "",
) -> dict[str, Any]:
    """基于真实变量类型、维度与取值约束自动选型图表，严禁在时间序列/负值/多组占比上滥用饼图。"""
    req = (requested_kind or "auto").strip().lower()
    n_cats = len(categories)
    n_ser = len(series_list)
    has_negative = any(v < 0 for s in series_list for v in s["values"])
    num_axis = _try_parse_numeric_axis(categories)
    is_monotonic_num = bool(
        num_axis and len(num_axis) >= 3 and (
            all(num_axis[i] < num_axis[i + 1] for i in range(len(num_axis) - 1))
            or all(num_axis[i] > num_axis[i + 1] for i in range(len(num_axis) - 1))
        )
    )
    is_ordered_label = n_cats >= 3 and (
        bool(_ORDERED_COL_RE.search(cat_col_name))
        or sum(1 for c in categories if _ORDERED_VAL_RE.match(str(c).strip())) >= max(2, int(n_cats * 0.7))
        or is_monotonic_num
    )
    col_sums = [sum(s["values"][i] for s in series_list) for i in range(n_cats)] if (n_cats and n_ser) else []
    sum_is_100 = (not has_negative) and bool(col_sums) and (
        all(98.5 <= sm <= 101.5 for sm in col_sums) or all(0.985 <= sm <= 1.015 for sm in col_sums)
    )
    avg_label_w = sum(_estimate_visual_width(str(c)) for c in categories) / max(n_cats, 1)
    prefer_horiz = n_cats > 6 or avg_label_w > 11.0
    is_dual_continuous = bool(
        num_axis and n_cats >= 3 and (
            (not is_monotonic_num and not _ORDERED_COL_RE.search(cat_col_name))
            or bool(_SCATTER_HINT_RE.search(title_hint))
        )
    )

    rejected: list[str] = []
    if is_ordered_label or has_negative or n_ser >= 2 or n_cats > 4 or not sum_is_100:
        rejected.append("pie")

    # 判断显式请求是否安全（若是饼图但违反约束则硬性改选！）
    overridden_from = None
    if req in ("bar", "bar_h", "line", "scatter", "stacked_bar", "stacked_bar_h"):
        selected = req
        reason = f"沿用显式指定的安全图表类型 {req}"
    elif req == "pie" and "pie" not in rejected:
        selected = "pie"
        reason = "单组非负且和≈100%、类别<=4，允许使用饼图"
    else:
        if req == "pie":
            overridden_from = "pie"
        if is_dual_continuous:
            selected = "scatter"
            reason = "双连续数值变量（非单调序列或显式相关分布），自动选用散点图 scatter"
        elif is_ordered_label:
            selected = "line"
            reason = "有序时间/梯度维度，自动选用折线图 line 并拒绝饼图"
        elif sum_is_100 and n_ser >= 2:
            selected = "stacked_bar_h" if prefer_horiz else "stacked_bar"
            reason = f"多组非负占比且列和≈100%，选用 {selected} 替代饼图便于跨组对比"
        else:
            selected = "bar_h" if prefer_horiz else "bar"
            reason = (
                f"类别与数值对比（{'多类别/长标签' if prefer_horiz else '少量类别'}），自动选用 {selected}"
            )
        if overridden_from == "pie":
            reason = "已拒绝不合规饼图请求（时间序列/负值/多组/非占比和≈100%）：" + reason

    return {
        "kind": selected,
        "reason": reason,
        "rejected_types": rejected,
        "auto_overridden_from": overridden_from,
        "has_negative": has_negative,
        "is_ordered": is_ordered_label,
        "sum_is_100": sum_is_100,
    }


def _load_chart_data(spec: dict[str, Any], base_dir: Path | None) -> tuple[list[str], list[dict[str, Any]], str]:
    """加载真实图表数据：返回 (categories, series_list, source_label)。无真实数据直接报错。"""
    source_file = spec.get("source_data")
    if source_file:
        p = Path(source_file)
        if not p.is_absolute() and base_dir is not None:
            p = base_dir / p
        if not p.exists():
            raise FileNotFoundError(f"redraw_from_data 缺少真实数据文件: {p}")
        if p.suffix.lower() in (".csv", ".tsv"):
            delim = "\t" if p.suffix.lower() == ".tsv" else ","
            with p.open("r", encoding="utf-8-sig", newline="") as fh:
                reader = list(csv.DictReader(fh, delimiter=delim))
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


def _load_table_spec(spec: dict[str, Any], base_dir: Path | None) -> tuple[list[str], list[list[str]]]:
    """加载表格数据（支持内联 headers/rows 或 source_data CSV/TSV）。"""
    if spec.get("source_data"):
        p = Path(str(spec["source_data"]))
        if not p.is_absolute() and base_dir is not None:
            p = base_dir / p
        if not p.exists():
            raise FileNotFoundError(f"表格数据文件不存在: {p}")
        delim = "\t" if p.suffix.lower() == ".tsv" else ","
        with p.open("r", encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.reader(fh, delimiter=delim))
        if not rows:
            raise ValueError(f"表格数据为空: {p}")
        max_rows = int(spec.get("max_rows", 8))
        return [str(x) for x in rows[0]], [[str(c) for c in r] for r in rows[1 : 1 + max_rows]]
    headers = [str(h) for h in spec.get("headers", [])]
    rows = [[str(c) for c in r] for r in spec.get("rows", [])]
    if not headers and not rows:
        raise ValueError("table 配置缺少 headers/rows 或 source_data")
    return headers, rows


def _resolve_existing_path(raw_path: str | None, base_dir: Path | None) -> Path | None:
    if not raw_path:
        return None
    p = Path(str(raw_path))
    if not p.is_absolute() and base_dir is not None:
        p = base_dir / p
    return p if p.exists() else None


def _fit_box_keep_aspect(max_x: int, max_y: int, max_cx: int, max_cy: int, px_w: int, px_h: int) -> tuple[int, int, int, int]:
    if px_w <= 0 or px_h <= 0:
        return max_x, max_y, max_cx, max_cy
    scale = min(max_cx / px_w, max_cy / px_h)
    cx = int(round(px_w * scale))
    cy = int(round(px_h * scale))
    x = max_x + (max_cx - cx) // 2
    y = max_y + (max_cy - cy) // 2
    return x, y, cx, cy


def _section_label_for(sl: dict[str, Any]) -> str:
    if sl.get("section_label"):
        return str(sl["section_label"]).strip()
    role = str(sl.get("role", "")).strip().lower()
    return ROLE_LABELS.get(role, "")


def _rpr_xml(size_pt: float, color_hex: str, latin_font: str, cjk_font: str, bold: bool = False) -> str:
    """严格按 ECMA-376 顺序输出 a:rPr：a:solidFill 严格先于 a:latin 与 a:ea。"""
    sz = int(round(size_pt * 100))
    b_attr = ' b="1"' if bold else ""
    clr = color_hex.lstrip("#").upper()
    return (
        f'<a:rPr lang="zh-CN" sz="{sz}"{b_attr}>'
        f'<a:solidFill><a:srgbClr val="{clr}"/></a:solidFill>'
        f'<a:latin typeface="{xml_escape(latin_font)}"/>'
        f'<a:ea typeface="{xml_escape(cjk_font)}"/>'
        f"</a:rPr>"
    )


def _build_theme_xml(theme_cfg: dict[str, Any]) -> str:
    title_font, body_font, cjk_font = _resolve_fonts(theme_cfg)
    primary = str(theme_cfg.get("primary_color", "1B365D")).lstrip("#").upper()
    accent = str(theme_cfg.get("accent_color", "0072B2")).lstrip("#").upper()
    accent2 = str(theme_cfg.get("accent2_color", "D55E00")).lstrip("#").upper()
    tf_esc = xml_escape(title_font)
    bf_esc = xml_escape(body_font)
    cjk_esc = xml_escape(cjk_font)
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
      <a:majorFont><a:latin typeface="{tf_esc}"/><a:ea typeface="{cjk_esc}"/><a:cs typeface="{tf_esc}"/></a:majorFont>
      <a:minorFont><a:latin typeface="{bf_esc}"/><a:ea typeface="{cjk_esc}"/><a:cs typeface="{bf_esc}"/></a:minorFont>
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


def _build_slide_master_xml(footer_text: str, body_font: str, cjk_font: str) -> str:
    ft = xml_escape(footer_text)
    rpr = _rpr_xml(10, "6B7280", body_font, cjk_font)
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
        <p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{SLIDE_W}" cy="106680"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:schemeClr val="dk2"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr>
      </p:sp>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="3" name="MasterAccentBar"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
        <p:spPr><a:xfrm><a:off x="0" y="106680"/><a:ext cx="3657600" cy="38100"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:schemeClr val="accent1"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr>
      </p:sp>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="4" name="MasterFooterLine"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
        <p:spPr><a:xfrm><a:off x="548640" y="6355080"/><a:ext cx="11094720" cy="12700"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:solidFill><a:srgbClr val="E2E8F0"/></a:solidFill><a:ln><a:noFill/></a:ln></p:spPr>
      </p:sp>
      <p:sp>
        <p:nvSpPr><p:cNvPr id="5" name="MasterFooter"/><p:cNvSpPr/><p:nvPr><p:ph type="ftr" sz="quarter" idx="10"/></p:nvPr></p:nvSpPr>
        <p:spPr><a:xfrm><a:off x="548640" y="6400800"/><a:ext cx="9144000" cy="304800"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>
        <p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r>{rpr}<a:t>{ft}</a:t></a:r></a:p></p:txBody>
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


def _sp_rect(shape_id: int, name: str, x: int, y: int, cx: int, cy: int, fill_hex: str, border_hex: str | None = None) -> str:
    ln_xml = (
        f'<a:ln w="9525"><a:solidFill><a:srgbClr val="{border_hex.lstrip("#").upper()}"/></a:solidFill></a:ln>'
        if border_hex
        else "<a:ln><a:noFill/></a:ln>"
    )
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'<a:solidFill><a:srgbClr val="{fill_hex.lstrip("#").upper()}"/></a:solidFill>{ln_xml}</p:spPr></p:sp>'
    )


def _sp_textbox(
    shape_id: int,
    name: str,
    x: int,
    y: int,
    cx: int,
    cy: int,
    paragraphs: list[str],
    font_size_pt: float = 17,
    bold: bool = False,
    color_hex: str = "1A1A1A",
    ph_type: str | None = None,
    fill_hex: str | None = None,
    border_hex: str | None = None,
    align: str = "l",
    font_name: str = "Calibri",
    cjk_font: str = "Microsoft YaHei",
    space_after_pt: float = 5.0,
    anchor: str = "t",
    rounded: bool = False,
) -> str:
    nv_ph = f'<p:ph type="{ph_type}"/>' if ph_type else ""
    fill_xml = (
        f'<a:solidFill><a:srgbClr val="{fill_hex.lstrip("#").upper()}"/></a:solidFill>'
        if fill_hex
        else "<a:noFill/>"
    )
    ln_xml = (
        f'<a:ln w="12700"><a:solidFill><a:srgbClr val="{border_hex.lstrip("#").upper()}"/></a:solidFill></a:ln>'
        if border_hex
        else "<a:ln><a:noFill/></a:ln>"
    )
    prst = "roundRect" if rounded else "rect"
    rpr = _rpr_xml(font_size_pt, color_hex, font_name, cjk_font, bold=bold)
    spc_val = int(round(max(0.0, space_after_pt) * 100))
    spc_xml = f'<a:spcAft><a:spcPts val="{spc_val}"/></a:spcAft>' if spc_val > 0 else ""

    expanded: list[str] = []
    for item in paragraphs:
        sub_lines = str(item).splitlines()
        expanded.extend(sub_lines if sub_lines else [""])

    p_xml_list: list[str] = []
    for text in expanded:
        esc = xml_escape(text)
        # 修复 v1 Schema Bug：spcAft 必须为子元素 <a:spcAft><a:spcPts .../></a:spcAft>，绝非 a:pPr 属性
        p_xml_list.append(
            f'<a:p><a:pPr algn="{align}">{spc_xml}</a:pPr>'
            f'<a:r>{rpr}<a:t>{esc}</a:t></a:r></a:p>'
        )
    if not p_xml_list:
        p_xml_list.append('<a:p><a:endParaRPr lang="zh-CN"/></a:p>')
    return (
        f'<p:sp>'
        f'<p:nvSpPr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/><p:cNvSpPr txBox="1"/><p:nvPr>{nv_ph}</p:nvPr></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>'
        f'<a:prstGeom prst="{prst}"><a:avLst/></a:prstGeom>{fill_xml}{ln_xml}</p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" anchor="{anchor}" lIns="91440" tIns="45720" rIns="91440" bIns="45720"/><a:lstStyle/>'
        f'{"".join(p_xml_list)}</p:txBody>'
        f'</p:sp>'
    )


def _table_graphic_frame(
    shape_id: int,
    name: str,
    x: int,
    y: int,
    cx: int,
    cy: int,
    headers: list[str],
    rows: list[list[str]],
    primary_hex: str,
    body_font: str,
    cjk_font: str,
) -> str:
    all_rows = ([headers] if headers else []) + rows
    if not all_rows:
        return ""
    ncols = max(len(r) for r in all_rows)
    nrows = len(all_rows)
    col_w = cx // max(ncols, 1)
    row_h = min(cy // max(nrows, 1), 548640)
    flat_cells = [c for r in all_rows for c in r]
    font_pt = max(MIN_BODY_FONT_PT, min(13, int(round(13 if len(flat_cells) <= 20 else 11))))

    grid_cols = "".join(f'<a:gridCol w="{col_w}"/>' for _ in range(ncols))
    tr_xml: list[str] = []
    for ri, row in enumerate(all_rows):
        is_hdr = bool(headers) and ri == 0
        bg = primary_hex.lstrip("#").upper() if is_hdr else ("F8FAFC" if ri % 2 == 0 else "FFFFFF")
        fg = "FFFFFF" if is_hdr else "1F2937"
        rpr = _rpr_xml(font_pt, fg, body_font, cjk_font, bold=is_hdr)
        tcs: list[str] = []
        for ci in range(ncols):
            val = row[ci] if ci < len(row) else ""
            tcs.append(
                f'<a:tc><a:txBody><a:bodyPr anchor="ctr" lIns="54000" rIns="54000" tIns="27000" bIns="27000"/>'
                f'<a:lstStyle/><a:p><a:pPr algn="{"ctr" if is_hdr else "l"}"/>'
                f'<a:r>{rpr}<a:t>{xml_escape(val)}</a:t></a:r></a:p></a:txBody>'
                f'<a:tcPr><a:lnL w="6350"><a:solidFill><a:srgbClr val="CBD5E1"/></a:solidFill></a:lnL>'
                f'<a:lnR w="6350"><a:solidFill><a:srgbClr val="CBD5E1"/></a:solidFill></a:lnR>'
                f'<a:lnT w="6350"><a:solidFill><a:srgbClr val="CBD5E1"/></a:solidFill></a:lnT>'
                f'<a:lnB w="6350"><a:solidFill><a:srgbClr val="CBD5E1"/></a:solidFill></a:lnB>'
                f'<a:solidFill><a:srgbClr val="{bg}"/></a:solidFill></a:tcPr></a:tc>'
            )
        tr_xml.append(f'<a:tr h="{row_h}">{"".join(tcs)}</a:tr>')
    return (
        f'<p:graphicFrame>'
        f'<p:nvGraphicFramePr><p:cNvPr id="{shape_id}" name="{xml_escape(name)}"/>'
        f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{row_h * nrows}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid_cols}</a:tblGrid>{"".join(tr_xml)}</a:tbl>'
        f'</a:graphicData></a:graphic></p:graphicFrame>'
    )


def _build_chart_xml(
    title: str,
    chart_kind: str,
    categories: list[str],
    series_list: list[dict[str, Any]],
    body_font: str = "Calibri",
    cjk_font: str = "Microsoft YaHei",
) -> str:
    """生成带真实数据点缓存（strLit/numLit）及中英双字体标题的 OOXML 原生 chartSpace XML。"""
    ser_xml: list[str] = []
    for idx, ser in enumerate(series_list):
        color = PALETTE[idx % len(PALETTE)]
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
        axes = (
            '<c:catAx><c:axId val="111"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="b"/><c:crossAx val="222"/><c:crosses val="autoZero"/></c:catAx>'
            '<c:valAx><c:axId val="222"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="l"/><c:crossAx val="111"/><c:crosses val="autoZero"/></c:valAx>'
        )
    elif chart_kind == "scatter":
        xy_xml: list[str] = []
        x_vals = _try_parse_numeric_axis(categories) or [float(i + 1) for i in range(len(categories))]
        for idx, ser in enumerate(series_list):
            color = PALETTE[idx % len(PALETTE)]
            x_pts = "".join(f'<c:pt idx="{i}"><c:v>{xv}</c:v></c:pt>' for i, xv in enumerate(x_vals))
            y_pts = "".join(f'<c:pt idx="{i}"><c:v>{yv}</c:v></c:pt>' for i, yv in enumerate(ser["values"]))
            xy_xml.append(
                f'<c:ser><c:idx val="{idx}"/><c:order val="{idx}"/>'
                f'<c:tx><c:v>{xml_escape(str(ser["name"]))}</c:v></c:tx>'
                f'<c:spPr><a:ln w="0"><a:noFill/></a:ln></c:spPr>'
                f'<c:marker><c:symbol val="circle"/><c:size val="6"/><c:spPr><a:solidFill><a:srgbClr val="{color}"/></a:solidFill></c:spPr></c:marker>'
                f'<c:xVal><c:numLit><c:formatCode>General</c:formatCode><c:ptCount val="{len(x_vals)}"/>{x_pts}</c:numLit></c:xVal>'
                f'<c:yVal><c:numLit><c:formatCode>General</c:formatCode><c:ptCount val="{len(ser["values"])}"/>{y_pts}</c:numLit></c:yVal>'
                f'</c:ser>'
            )
        body = f'<c:scatterChart><c:scatterStyle val="marker"/>{"".join(xy_xml)}<c:axId val="111"/><c:axId val="222"/></c:scatterChart>'
        axes = (
            '<c:valAx><c:axId val="111"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="b"/><c:crossAx val="222"/><c:crosses val="autoZero"/></c:valAx>'
            '<c:valAx><c:axId val="222"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="l"/><c:crossAx val="111"/><c:crosses val="autoZero"/></c:valAx>'
        )
    elif chart_kind == "pie":
        body = f'<c:pieChart>{"".join(ser_xml[:1])}</c:pieChart>'
        axes = ""
    else:
        bar_dir = "bar" if chart_kind in ("bar_h", "stacked_bar_h") else "col"
        grouping = "stacked" if chart_kind in ("stacked_bar", "stacked_bar_h") else "clustered"
        body = (
            f'<c:barChart><c:barDir val="{bar_dir}"/><c:grouping val="{grouping}"/>'
            f'{"".join(ser_xml)}<c:axId val="111"/><c:axId val="222"/></c:barChart>'
        )
        axes = (
            f'<c:catAx><c:axId val="111"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="{"l" if bar_dir == "bar" else "b"}"/><c:crossAx val="222"/><c:crosses val="autoZero"/></c:catAx>'
            f'<c:valAx><c:axId val="222"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="{"b" if bar_dir == "bar" else "l"}"/><c:crossAx val="111"/><c:crosses val="autoZero"/></c:valAx>'
        )
    title_rpr = _rpr_xml(13, "1E293B", body_font, cjk_font, bold=True)
    return f'''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<c:chartSpace xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart"
              xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
              xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <c:chart>
    <c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:r>{title_rpr}<a:t>{xml_escape(title)}</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>
    <c:plotArea>
      <c:layout/>
      {body}
      {axes}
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


def _build_notes_xml(notes_text: str, body_font: str = "Calibri", cjk_font: str = "Microsoft YaHei") -> str:
    lines = [ln for ln in notes_text.splitlines()] or [""]
    rpr = _rpr_xml(12, "1A1A1A", body_font, cjk_font)
    paras = "".join(f"<a:p><a:r>{rpr}<a:t>{xml_escape(ln)}</a:t></a:r></a:p>" for ln in lines)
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


def _generate_stdlib_pptx(
    outline: dict[str, Any],
    out_path: Path,
    base_dir: Path | None,
) -> tuple[list[dict[str, Any]], str]:
    """纯标准库生成合法学术风 16:9 OpenXML .pptx，返回 (chart_manifest, backend_name)。"""
    theme_cfg = outline.get("theme", {})
    footer_text = str(outline.get("footer") or outline.get("deck_title") or "Academic Presentation")
    title_font, body_font, cjk_font = _resolve_fonts(theme_cfg)
    primary = str(theme_cfg.get("primary_color", "1B365D")).lstrip("#").upper()
    accent = str(theme_cfg.get("accent_color", "0072B2")).lstrip("#").upper()

    slides_spec = outline.get("slides", [])
    if not slides_spec:
        raise ValueError("提纲 slides 列表不能为空")
    total_slides = len(slides_spec)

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
        sec_label = _section_label_for(sl)
        bullets = [str(b) for b in sl.get("bullets", [])]
        source_ref = str(sl.get("source_ref", ""))
        chart_spec = sl.get("chart")
        table_spec = sl.get("table")
        kpi_cards = sl.get("kpi_cards") or []
        is_cover = sl.get("layout") == "title" or role == "cover"

        if is_cover:
            # 封面左侧深色视觉条与居中卡片式学术版式
            shapes_xml.append(_sp_rect(shape_id, "CoverBand", 0, 0, 320040, SLIDE_H, primary))
            shape_id += 1
            shapes_xml.append(_sp_rect(shape_id, "CoverAccentStrip", 914400, 1783080, 1463040, 64008, accent))
            shape_id += 1
            t_pt = _adaptive_font_pt([title], 10363200, 1463040, base_pt=36, min_pt=24)
            shapes_xml.append(
                _sp_textbox(shape_id, "Title", 914400, 1965960, 10363200, 1554480, [title], font_size_pt=t_pt, bold=True, color_hex=primary, ph_type="ctrTitle", align="l", font_name=title_font, cjk_font=cjk_font, anchor="ctr")
            )
            shape_id += 1
            sub_lines = [str(sl.get("subtitle", ""))] if sl.get("subtitle") else bullets
            if sub_lines:
                shapes_xml.append(
                    _sp_textbox(shape_id, "Subtitle", 914400, 3703320, 10058400, 1280160, sub_lines, font_size_pt=_adaptive_font_pt(sub_lines, 10058400, 1280160, base_pt=18, min_pt=12), color_hex="374151", ph_type="subTitle", align="l", font_name=body_font, cjk_font=cjk_font, fill_hex="F8FAFC", border_hex="E2E8F0", rounded=True)
                )
                shape_id += 1
        else:
            # 顶部章节标签 + 标题
            title_y = 320040
            if sec_label:
                pill_w = int(max(1280160, min(3200400, (_estimate_visual_width(sec_label) + 2.2) * 11 * 12700)))
                shapes_xml.append(
                    _sp_textbox(shape_id, "SectionTag", 548640, 228600, pill_w, 292608, [sec_label], font_size_pt=11, bold=True, color_hex="FFFFFF", fill_hex=accent, align="ctr", font_name=body_font, cjk_font=cjk_font, space_after_pt=0, anchor="ctr", rounded=True)
                )
                shape_id += 1
                title_y = 548640
            t_pt = _adaptive_font_pt([title], 11094720, 594360, base_pt=24, min_pt=17)
            shapes_xml.append(
                _sp_textbox(shape_id, "Title", 548640, title_y, 11094720, 621792, [title], font_size_pt=t_pt, bold=True, color_hex=primary, ph_type="title", font_name=title_font, cjk_font=cjk_font, space_after_pt=0, anchor="ctr")
            )
            shape_id += 1
            body_top = title_y + 685800

            # 可选 KPI 卡片行（最多 4 张）
            if isinstance(kpi_cards, list) and kpi_cards:
                cards = kpi_cards[:4]
                gap = 182880
                cw = (11094720 - gap * (len(cards) - 1)) // len(cards)
                ch = 868680
                for ci, card in enumerate(cards):
                    cx_card = 548640 + ci * (cw + gap)
                    c_accent = PALETTE[ci % len(PALETTE)]
                    shapes_xml.append(_sp_rect(shape_id, f"KPIBar_{ci + 1}", cx_card, body_top, cw, 54864, c_accent))
                    shape_id += 1
                    c_lines = [str(card.get("value", "-")), str(card.get("label", ""))]
                    if card.get("note"):
                        c_lines.append(str(card["note"]))
                    shapes_xml.append(
                        _sp_textbox(shape_id, f"KPICard_{ci + 1}", cx_card, body_top + 54864, cw, ch - 54864, [str(card.get("value", "-"))], font_size_pt=22, bold=True, color_hex=primary, fill_hex="F8FAFC", border_hex="E2E8F0", align="ctr", font_name=title_font, cjk_font=cjk_font, space_after_pt=0)
                    )
                    shape_id += 1
                    sub_kpi = str(card.get("label", "")) + (f" · {card['note']}" if card.get("note") else "")
                    if sub_kpi.strip():
                        shapes_xml.append(
                            _sp_textbox(shape_id, f"KPILabel_{ci + 1}", cx_card, body_top + 475488, cw, 347472, [sub_kpi], font_size_pt=11, color_hex="475569", align="ctr", font_name=body_font, cjk_font=cjk_font, space_after_pt=0)
                        )
                        shape_id += 1
                body_top += ch + 182880

            content_h = max(1828800, 5715000 - body_top)
            has_right = isinstance(chart_spec, dict) or isinstance(table_spec, dict)
            body_cx = 5943600 if has_right else 11094720
            if bullets:
                formatted = [b if b.startswith("•") or b.startswith("-") else f"• {b}" for b in bullets]
                b_pt = _adaptive_font_pt(formatted, body_cx, content_h, base_pt=16, min_pt=MIN_BODY_FONT_PT)
                shapes_xml.append(
                    _sp_textbox(shape_id, "Body", 548640, body_top, body_cx, content_h, formatted, font_size_pt=b_pt, color_hex="1F2937", ph_type="body", font_name=body_font, cjk_font=cjk_font, space_after_pt=6.0)
                )
                shape_id += 1

            # 右栏（优先图表，或原生表格）
            x_area = 6720840 if bullets else 548640
            cx_area = 4922520 if bullets else 11094720
            y_area = body_top
            cy_area = max(1554480, content_h - 685800) if isinstance(chart_spec, dict) and chart_spec.get("caption") else content_h

            if isinstance(chart_spec, dict):
                policy = str(chart_spec.get("chart_policy", "")).strip()
                caption = str(chart_spec.get("caption", "")).strip()
                chart_id = str(chart_spec.get("chart_id") or f"chart_{idx}")
                ref_label = str(chart_spec.get("source_ref") or source_ref or "")

                if policy == "redraw_from_data":
                    cats, series, src_label = _load_chart_data(chart_spec, base_dir)
                    sel = select_chart_type(
                        cats, series, cat_col_name=str(chart_spec.get("category_col") or ""),
                        requested_kind=str(chart_spec.get("kind", "auto")),
                        title_hint=str(chart_spec.get("title", "")),
                    )
                    c_kind = sel["kind"]
                    chart_counter += 1
                    c_path = f"ppt/charts/chart{chart_counter}.xml"
                    c_rid = f"rId{next_srid}"
                    next_srid += 1
                    files_to_write[c_path] = _build_chart_xml(
                        str(chart_spec.get("title", caption or chart_id)), c_kind, cats, series, body_font=body_font, cjk_font=cjk_font
                    ).encode("utf-8")
                    s_rels.append(
                        f'<Relationship Id="{c_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart" Target="../charts/chart{chart_counter}.xml"/>'
                    )
                    override_entries.append((f"/{c_path}", "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"))
                    shapes_xml.append(_sp_rect(shape_id, f"ChartFrame_{chart_id}", x_area - 45720, y_area - 45720, cx_area + 91440, cy_area + 91440, "F8FAFC", "E2E8F0"))
                    shape_id += 1
                    shapes_xml.append(_chart_graphic_frame(shape_id, f"Chart_{chart_id}", x_area, y_area, cx_area, cy_area, c_rid))
                    shape_id += 1
                    chart_manifest.append({
                        "chart_id": chart_id,
                        "slide_index": idx,
                        "slide_id": str(sld_id),
                        "chart_policy": "redraw_from_data",
                        "chart_part": c_path,
                        "chart_kind_selected": c_kind,
                        "chart_selection_reason": sel["reason"],
                        "rejected_chart_types": sel["rejected_types"],
                        "auto_overridden_from": sel["auto_overridden_from"],
                        "source_data": src_label,
                        "source_ref": ref_label,
                        "series_count": len(series),
                        "point_count": sum(len(s["values"]) for s in series),
                        "caption": caption,
                        "backend": "stdlib_openxml_inline_cache",
                    })
                elif policy == "cite_original_only":
                    ip = _resolve_existing_path(chart_spec.get("image_path"), base_dir)
                    inserted_img = False
                    if ip is not None:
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
                                shape_id, f"ChartRefBox_{chart_id}", x_area, y_area, cx_area, cy_area,
                                [f"[仅引用原图] {ref_label or chart_id}", reason],
                                font_size_pt=13, color_hex="374151", fill_hex="F3F4F6", border_hex="9CA3AF",
                                align="ctr", font_name=body_font, cjk_font=cjk_font, anchor="ctr", rounded=True,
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
                        _sp_textbox(shape_id, f"ChartCaption_{chart_id}", x_area, y_area + cy_area + 91440, cx_area, 548640, [caption], font_size_pt=MIN_BODY_FONT_PT, color_hex="475569", font_name=body_font, cjk_font=cjk_font, space_after_pt=0)
                    )
                    shape_id += 1
            elif isinstance(table_spec, dict):
                headers, rows = _load_table_spec(table_spec, base_dir)
                shapes_xml.append(_table_graphic_frame(shape_id, f"Table_{idx}", x_area, y_area, cx_area, cy_area, headers, rows, primary, body_font, cjk_font))
                shape_id += 1

        if source_ref:
            shapes_xml.append(
                _sp_textbox(shape_id, "SourceRef", 548640, 5852160, 11094720, 365760, [f"证据定位: {source_ref}"], font_size_pt=MIN_BODY_FONT_PT, color_hex="64748B", font_name=body_font, cjk_font=cjk_font, space_after_pt=0)
            )
            shape_id += 1

        # 统一页脚与页码
        shapes_xml.append(
            _sp_textbox(shape_id, "Footer", 548640, 6400800, 9144000, 304800, [footer_text], font_size_pt=10, color_hex="6B7280", ph_type="ftr", font_name=body_font, cjk_font=cjk_font, space_after_pt=0)
        )
        shape_id += 1
        shapes_xml.append(
            _sp_textbox(shape_id, "SlideNumber", 10149840, 6400800, 1493520, 304800, [f"{idx} / {total_slides}"], font_size_pt=10, color_hex="6B7280", ph_type="sldNum", align="r", font_name=body_font, cjk_font=cjk_font, space_after_pt=0)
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
        files_to_write[f"ppt/notesSlides/notesSlide{idx}.xml"] = _build_notes_xml(notes_text, body_font=body_font, cjk_font=cjk_font).encode("utf-8")
        files_to_write[f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="../notesMasters/notesMaster1.xml"/>'
            f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../slides/slide{idx}.xml"/>'
            "</Relationships>"
        ).encode("utf-8")

    # 公共与母版部件
    files_to_write["ppt/theme/theme1.xml"] = _build_theme_xml(theme_cfg).encode("utf-8")
    files_to_write["ppt/slideMasters/slideMaster1.xml"] = _build_slide_master_xml(footer_text, body_font, cjk_font).encode("utf-8")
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
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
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
        f"<Application>academic-ppt-generation-editing</Application><Slides>{total_slides}</Slides>"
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


def _set_pptx_run_fonts(run: Any, latin_font: str, cjk_font: str) -> None:
    """为 python-pptx Run 同步写入 a:latin 与 a:ea，严格保证 a:solidFill 先于 a:latin/a:ea。"""
    r_pr = run._r.get_or_add_rPr()
    r_pr.set("lang", "zh-CN")
    a_ns = NS["a"]
    # 使用 lxml 原生操作保持 python-pptx 元素类型兼容
    from lxml import etree as LET

    for tag, fam in (("latin", latin_font), ("ea", cjk_font)):
        el = r_pr.find(f"{{{a_ns}}}{tag}")
        if el is None:
            el = LET.SubElement(r_pr, f"{{{a_ns}}}{tag}")
        el.set("typeface", fam)

    # 复用 deck_io._RPR_ORDER 保持单一真源
    children = list(r_pr)
    if len(children) > 1:
        ordered = sorted(
            enumerate(children),
            key=lambda item: (_RPR_ORDER.get(item[1].tag.split("}")[-1], 99), item[0]),
        )
        for c in children:
            r_pr.remove(c)
        for _, c in ordered:
            r_pr.append(c)


def _patch_theme_cjk_fonts(pptx_path: Path, latin_font: str, cjk_font: str) -> None:
    """在 python-pptx 保存后用 lxml 补齐 theme XML 的 major/minorFont a:ea 与 a:latin（不破坏原命名空间前缀）。"""
    import os
    from lxml import etree as LET

    a_ns = NS["a"]
    tmp_path = pptx_path.with_suffix(".pptx.tmp")
    with zipfile.ZipFile(pptx_path, "r") as zin, zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename.startswith("ppt/theme/") and info.filename.endswith(".xml"):
                try:
                    t_root = LET.fromstring(data)
                    fs = t_root.find(f".//{{{a_ns}}}fontScheme")
                    if fs is not None:
                        for grp in ("majorFont", "minorFont"):
                            ge = fs.find(f"{{{a_ns}}}{grp}")
                            if ge is not None:
                                lat = ge.find(f"{{{a_ns}}}latin")
                                if lat is not None:
                                    lat.set("typeface", latin_font)
                                ea = ge.find(f"{{{a_ns}}}ea")
                                if ea is None:
                                    ea = LET.Element(f"{{{a_ns}}}ea")
                                    if lat is not None:
                                        ge.insert(list(ge).index(lat) + 1, ea)
                                    else:
                                        ge.insert(0, ea)
                                ea.set("typeface", cjk_font)
                        data = LET.tostring(t_root, encoding="utf-8", xml_declaration=True, standalone=True)
                except Exception:
                    pass
            zout.writestr(info, data)
    os.replace(tmp_path, pptx_path)


def _pick_blank_layout(prs: Any) -> Any:
    """从新演示稿或模板 .pptx 中优先挑空白/标题仅含少量占位的版式，避免重叠。"""
    if len(prs.slide_layouts) > 6:
        for lay in prs.slide_layouts:
            if "blank" in lay.name.lower() or "空白" in lay.name:
                return lay
        return prs.slide_layouts[6]
    # 按占位符最少挑选
    return min(prs.slide_layouts, key=lambda l: len(l.placeholders))


def _generate_python_pptx(
    outline: dict[str, Any],
    out_path: Path,
    base_dir: Path | None,
    template_pptx: Path | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """使用 python-pptx 生成可编辑学术风 16:9 .pptx（原生工作簿图表 + 表格 + 原图等比嵌入 + 模板继承 + 双字体）。"""
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData, XyChartData
    from pptx.dml.color import RGBColor
    from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.util import Emu, Pt

    tpl_path = template_pptx or _resolve_existing_path(outline.get("template_pptx"), base_dir)
    if tpl_path is not None and tpl_path.exists():
        prs = Presentation(str(tpl_path))
        used_template = True
    else:
        prs = Presentation()
        prs.slide_width = Emu(SLIDE_W)
        prs.slide_height = Emu(SLIDE_H)
        used_template = False

    sw = int(prs.slide_width)
    sh = int(prs.slide_height)
    sx = sw / SLIDE_W
    sy = sh / SLIDE_H

    theme_cfg = outline.get("theme", {})
    title_font, body_font, cjk_font = _resolve_fonts(theme_cfg)
    footer_text = str(outline.get("footer") or outline.get("deck_title") or "Academic Presentation")
    primary_hex = str(theme_cfg.get("primary_color", "1B365D")).lstrip("#").upper()
    accent_hex = str(theme_cfg.get("accent_color", "0072B2")).lstrip("#").upper()
    primary = RGBColor.from_string(primary_hex)
    accent = RGBColor.from_string(accent_hex)
    text_dark = RGBColor.from_string("1F2937")
    text_muted = RGBColor.from_string("475569")
    text_foot = RGBColor.from_string("6B7280")
    card_bg = RGBColor.from_string("F8FAFC")
    card_border = RGBColor.from_string("E2E8F0")

    blank = _pick_blank_layout(prs)
    slides_spec = outline.get("slides", [])
    if not slides_spec:
        raise ValueError("提纲 slides 列表不能为空")
    total_slides = len(slides_spec)
    chart_manifest: list[dict[str, Any]] = []

    def add_rect(slide: Any, name: str, x: int, y: int, cx: int, cy: int, fill_rgb: Any, border_rgb: Any = None, rounded: bool = False) -> Any:
        shp_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
        shp = slide.shapes.add_shape(shp_type, Emu(int(x * sx)), Emu(int(y * sy)), Emu(int(cx * sx)), Emu(int(cy * sy)))
        shp.name = name
        shp.fill.solid()
        shp.fill.fore_color.rgb = fill_rgb
        if border_rgb is not None:
            shp.line.color.rgb = border_rgb
            shp.line.width = Pt(0.75)
        else:
            shp.line.fill.background()
        return shp

    def add_text_box(
        slide: Any, name: str, x: int, y: int, cx: int, cy: int, lines: list[str],
        font_pt: float, color_rgb: Any, font_latin: str, bold: bool = False,
        align: Any = PP_ALIGN.LEFT, fill_rgb: Any = None, border_rgb: Any = None,
        anchor: Any = MSO_ANCHOR.TOP, space_after_pt: float = 5.0,
    ) -> Any:
        tb = slide.shapes.add_textbox(Emu(int(x * sx)), Emu(int(y * sy)), Emu(int(cx * sx)), Emu(int(cy * sy)))
        tb.name = name
        if fill_rgb is not None:
            tb.fill.solid()
            tb.fill.fore_color.rgb = fill_rgb
        if border_rgb is not None:
            tb.line.color.rgb = border_rgb
            tb.line.width = Pt(0.75)
        tf = tb.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = anchor
        tf.margin_left = Emu(91440)
        tf.margin_right = Emu(91440)
        tf.margin_top = Emu(45720)
        tf.margin_bottom = Emu(45720)

        expanded: list[str] = []
        for item in lines:
            sub = str(item).splitlines()
            expanded.extend(sub if sub else [""])
        for li, text in enumerate(expanded):
            p = tf.paragraphs[0] if li == 0 else tf.add_paragraph()
            p.alignment = align
            p.space_after = Pt(space_after_pt)
            r = p.add_run()
            r.text = text
            r.font.size = Pt(font_pt)
            r.font.bold = bold
            r.font.color.rgb = color_rgb
            _set_pptx_run_fonts(r, font_latin, cjk_font)
        return tb

    for idx, sl in enumerate(slides_spec, start=1):
        slide = prs.slides.add_slide(blank)
        title = str(sl.get("title", f"Slide {idx}"))
        role = str(sl.get("role", ""))
        sec_label = _section_label_for(sl)
        bullets = [str(b) for b in sl.get("bullets", [])]
        source_ref = str(sl.get("source_ref", ""))
        chart_spec = sl.get("chart")
        table_spec = sl.get("table")
        kpi_cards = sl.get("kpi_cards") or []
        is_cover = sl.get("layout") == "title" or role == "cover"

        # 顶强调条（无模板时绘制，继承模板时保留原母版风格避免遮挡）
        if not used_template:
            if is_cover:
                add_rect(slide, "CoverBand", 0, 0, 320040, SLIDE_H, primary)
                add_rect(slide, "CoverAccentStrip", 914400, 1783080, 1463040, 64008, accent)
            else:
                add_rect(slide, "TopBar", 0, 0, SLIDE_W, 106680, primary)
                add_rect(slide, "TopAccentBar", 0, 106680, 3657600, 38100, accent)
                add_rect(slide, "FooterLine", 548640, 6355080, 11094720, 12700, card_border)

        if is_cover:
            t_pt = _adaptive_font_pt([title], int(10363200 * sx), int(1554480 * sy), base_pt=36, min_pt=24)
            add_text_box(slide, "Title", 914400, 1965960, 10363200, 1554480, [title], t_pt, primary, title_font, bold=True, anchor=MSO_ANCHOR.MIDDLE, space_after_pt=0)
            sub_lines = [str(sl.get("subtitle", ""))] if sl.get("subtitle") else bullets
            if sub_lines:
                s_pt = _adaptive_font_pt(sub_lines, int(10058400 * sx), int(1280160 * sy), base_pt=18, min_pt=12)
                add_text_box(slide, "Subtitle", 914400, 3703320, 10058400, 1280160, sub_lines, s_pt, RGBColor.from_string("374151"), body_font, fill_rgb=card_bg, border_rgb=card_border)
        else:
            title_y = 320040
            if sec_label:
                pill_w = int(max(1280160, min(3200400, (_estimate_visual_width(sec_label) + 2.2) * 11 * 12700)))
                add_text_box(slide, "SectionTag", 548640, 228600, pill_w, 292608, [sec_label], 11, RGBColor.from_string("FFFFFF"), body_font, bold=True, align=PP_ALIGN.CENTER, fill_rgb=accent, anchor=MSO_ANCHOR.MIDDLE, space_after_pt=0)
                title_y = 548640
            t_pt = _adaptive_font_pt([title], int(11094720 * sx), int(621792 * sy), base_pt=24, min_pt=17)
            add_text_box(slide, "Title", 548640, title_y, 11094720, 621792, [title], t_pt, primary, title_font, bold=True, anchor=MSO_ANCHOR.MIDDLE, space_after_pt=0)
            body_top = title_y + 685800

            if isinstance(kpi_cards, list) and kpi_cards:
                cards = kpi_cards[:4]
                gap = 182880
                cw = (11094720 - gap * (len(cards) - 1)) // len(cards)
                ch = 868680
                for ci, card in enumerate(cards):
                    cx_card = 548640 + ci * (cw + gap)
                    c_accent = RGBColor.from_string(PALETTE[ci % len(PALETTE)])
                    add_rect(slide, f"KPIBar_{ci + 1}", cx_card, body_top, cw, 54864, c_accent)
                    add_text_box(slide, f"KPICard_{ci + 1}", cx_card, body_top + 54864, cw, ch - 54864, [str(card.get("value", "-"))], 22, primary, title_font, bold=True, align=PP_ALIGN.CENTER, fill_rgb=card_bg, border_rgb=card_border, space_after_pt=0)
                    sub_kpi = str(card.get("label", "")) + (f" · {card['note']}" if card.get("note") else "")
                    if sub_kpi.strip():
                        add_text_box(slide, f"KPILabel_{ci + 1}", cx_card, body_top + 475488, cw, 347472, [sub_kpi], 11, text_muted, body_font, align=PP_ALIGN.CENTER, space_after_pt=0)
                body_top += ch + 182880

            content_h = max(1828800, 5715000 - body_top)
            has_right = isinstance(chart_spec, dict) or isinstance(table_spec, dict)
            body_cx = 5943600 if has_right else 11094720
            if bullets:
                formatted = [b if b.startswith("•") or b.startswith("-") else f"• {b}" for b in bullets]
                b_pt = _adaptive_font_pt(formatted, int(body_cx * sx), int(content_h * sy), base_pt=16, min_pt=MIN_BODY_FONT_PT)
                add_text_box(slide, "Body", 548640, body_top, body_cx, content_h, formatted, b_pt, text_dark, body_font, space_after_pt=6.0)

            x_area = 6720840 if bullets else 548640
            cx_area = 4922520 if bullets else 11094720
            y_area = body_top
            cy_area = max(1554480, content_h - 685800) if isinstance(chart_spec, dict) and chart_spec.get("caption") else content_h

            if isinstance(chart_spec, dict):
                policy = str(chart_spec.get("chart_policy", "")).strip()
                caption = str(chart_spec.get("caption", "")).strip()
                chart_id = str(chart_spec.get("chart_id") or f"chart_{idx}")
                ref_label = str(chart_spec.get("source_ref") or source_ref or "")

                if policy == "redraw_from_data":
                    cats, series, src_label = _load_chart_data(chart_spec, base_dir)
                    sel = select_chart_type(
                        cats, series, cat_col_name=str(chart_spec.get("category_col") or ""),
                        requested_kind=str(chart_spec.get("kind", "auto")),
                        title_hint=str(chart_spec.get("title", "")),
                    )
                    c_kind = sel["kind"]
                    if c_kind == "scatter":
                        cdata: Any = XyChartData()
                        x_vals = _try_parse_numeric_axis(cats) or [float(i + 1) for i in range(len(cats))]
                        for s in series:
                            xy_s = cdata.add_series(s["name"])
                            for xv, yv in zip(x_vals, s["values"]):
                                xy_s.add_data_point(xv, yv)
                        ctype = XL_CHART_TYPE.XY_SCATTER
                    elif c_kind == "pie":
                        cdata = CategoryChartData()
                        cdata.categories = cats
                        cdata.add_series(series[0]["name"], series[0]["values"])
                        ctype = XL_CHART_TYPE.PIE
                    else:
                        cdata = CategoryChartData()
                        cdata.categories = cats
                        for s in series:
                            cdata.add_series(s["name"], s["values"])
                        ctype = {
                            "line": XL_CHART_TYPE.LINE_MARKERS,
                            "stacked_bar": XL_CHART_TYPE.COLUMN_STACKED,
                            "stacked_bar_h": XL_CHART_TYPE.BAR_STACKED,
                            "bar_h": XL_CHART_TYPE.BAR_CLUSTERED,
                        }.get(c_kind, XL_CHART_TYPE.COLUMN_CLUSTERED)

                    add_rect(slide, f"ChartFrame_{chart_id}", x_area - 45720, y_area - 45720, cx_area + 91440, cy_area + 91440, card_bg, card_border)
                    gframe = slide.shapes.add_chart(
                        ctype, Emu(int(x_area * sx)), Emu(int(y_area * sy)), Emu(int(cx_area * sx)), Emu(int(cy_area * sy)), cdata
                    )
                    gframe.name = f"Chart_{chart_id}"
                    chart = gframe.chart
                    chart.has_title = True
                    chart.chart_title.has_text_frame = True
                    ctf = chart.chart_title.text_frame
                    cp = ctf.paragraphs[0]
                    cr = cp.add_run()
                    cr.text = str(chart_spec.get("title", caption or chart_id))
                    cr.font.size = Pt(13)
                    cr.font.bold = True
                    cr.font.color.rgb = primary
                    _set_pptx_run_fonts(cr, body_font, cjk_font)
                    chart.has_legend = True
                    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
                    chart.legend.include_in_layout = False
                    # 配色同步学术色盲友好色板
                    for si, ser_obj in enumerate(chart.series):
                        if c_kind not in ("pie", "scatter"):
                            clr = RGBColor.from_string(PALETTE[si % len(PALETTE)])
                            ser_obj.format.fill.solid()
                            ser_obj.format.fill.fore_color.rgb = clr
                            ser_obj.format.line.color.rgb = clr
                    c_part_name = None
                    try:
                        c_part_name = str(chart.part.partname).lstrip("/")
                    except Exception:
                        c_part_name = None
                    chart_manifest.append({
                        "chart_id": chart_id,
                        "slide_index": idx,
                        "slide_id": str(slide.slide_id),
                        "chart_policy": "redraw_from_data",
                        "chart_part": c_part_name,
                        "chart_kind_selected": c_kind,
                        "chart_selection_reason": sel["reason"],
                        "rejected_chart_types": sel["rejected_types"],
                        "auto_overridden_from": sel["auto_overridden_from"],
                        "source_data": src_label,
                        "source_ref": ref_label,
                        "series_count": len(series),
                        "point_count": sum(len(s["values"]) for s in series),
                        "caption": caption,
                        "backend": "python-pptx",
                    })
                elif policy == "cite_original_only":
                    ip = _resolve_existing_path(chart_spec.get("image_path"), base_dir)
                    inserted_img = False
                    if ip is not None:
                        img_bytes = ip.read_bytes()
                        dims = read_image_dimensions(img_bytes)
                        if dims:
                            px, py, pcx, pcy = _fit_box_keep_aspect(
                                int(x_area * sx), int(y_area * sy), int(cx_area * sx), int(cy_area * sy), dims[0], dims[1]
                            )
                        else:
                            px, py, pcx, pcy = int(x_area * sx), int(y_area * sy), int(cx_area * sx), int(cy_area * sy)
                        pic = slide.shapes.add_picture(str(ip), Emu(px), Emu(py), Emu(pcx), Emu(pcy))
                        pic.name = f"OriginalImg_{chart_id}"
                        inserted_img = True
                    if not inserted_img:
                        reason = str(chart_spec.get("reason") or "无原始数据表，禁止臆造重绘")
                        add_text_box(
                            slide, f"ChartRefBox_{chart_id}", x_area, y_area, cx_area, cy_area,
                            [f"[仅引用原图] {ref_label or chart_id}", reason],
                            13, RGBColor.from_string("374151"), body_font, align=PP_ALIGN.CENTER,
                            fill_rgb=RGBColor.from_string("F3F4F6"), border_rgb=RGBColor.from_string("9CA3AF"), anchor=MSO_ANCHOR.MIDDLE,
                        )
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
                        "inserted_image": inserted_img,
                    })
                else:
                    raise ValueError(f"第 {idx} 页 chart_policy 非法: {policy!r}")

                if caption:
                    add_text_box(slide, f"ChartCaption_{chart_id}", x_area, y_area + cy_area + 91440, cx_area, 548640, [caption], MIN_BODY_FONT_PT, text_muted, body_font, space_after_pt=0)

            elif isinstance(table_spec, dict):
                headers, rows = _load_table_spec(table_spec, base_dir)
                all_rows = ([headers] if headers else []) + rows
                ncols = max(len(r) for r in all_rows)
                nrows = len(all_rows)
                row_h = min(int(cy_area * sy) // max(nrows, 1), int(548640 * sy))
                gf = slide.shapes.add_table(
                    nrows, ncols, Emu(int(x_area * sx)), Emu(int(y_area * sy)), Emu(int(cx_area * sx)), Emu(row_h * nrows)
                )
                gf.name = f"Table_{idx}"
                tbl = gf.table
                f_pt = MIN_BODY_FONT_PT if nrows * ncols > 20 else 12
                for ri, row in enumerate(all_rows):
                    is_hdr = bool(headers) and ri == 0
                    for ci in range(ncols):
                        cell = tbl.cell(ri, ci)
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = primary if is_hdr else (card_bg if ri % 2 == 0 else RGBColor.from_string("FFFFFF"))
                        cell.text_frame.word_wrap = True
                        p = cell.text_frame.paragraphs[0]
                        p.alignment = PP_ALIGN.CENTER if is_hdr else PP_ALIGN.LEFT
                        r = p.add_run()
                        r.text = row[ci] if ci < len(row) else ""
                        r.font.size = Pt(f_pt)
                        r.font.bold = is_hdr
                        r.font.color.rgb = RGBColor.from_string("FFFFFF") if is_hdr else text_dark
                        _set_pptx_run_fonts(r, body_font, cjk_font)

        if source_ref:
            add_text_box(slide, "SourceRef", 548640, 5852160, 11094720, 365760, [f"证据定位: {source_ref}"], MIN_BODY_FONT_PT, RGBColor.from_string("64748B"), body_font, space_after_pt=0)

        add_text_box(slide, "Footer", 548640, 6400800, 9144000, 304800, [footer_text], 10, text_foot, body_font, space_after_pt=0)
        add_text_box(slide, "SlideNumber", 10149840, 6400800, 1493520, 304800, [f"{idx} / {total_slides}"], 10, text_foot, body_font, align=PP_ALIGN.RIGHT, space_after_pt=0)

        notes = str(sl.get("notes") or "")
        if notes:
            ntf = slide.notes_slide.notes_text_frame
            ntf.clear()
            for ni, nline in enumerate(notes.splitlines()):
                np = ntf.paragraphs[0] if ni == 0 else ntf.add_paragraph()
                nr = np.add_run()
                nr.text = nline
                nr.font.size = Pt(12)
                _set_pptx_run_fonts(nr, body_font, cjk_font)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    if not used_template:
        _patch_theme_cjk_fonts(out_path, body_font, cjk_font)
    return chart_manifest, ("python-pptx+template" if used_template else "python-pptx")


def generate_deck(
    outline_path: Path,
    out_pptx: Path,
    manifest_dir: Path | None = None,
    force_stdlib: bool = False,
    template_pptx: Path | None = None,
) -> dict[str, Any]:
    """生成演示稿并同步写出 chart_manifest.json 与 deck_manifest.json。"""
    outline = safe_read_json(outline_path)
    env = probe_environment()
    base_dir = outline_path.parent
    if env["python_modules"].get("pptx") and not force_stdlib:
        chart_manifest, backend = _generate_python_pptx(outline, out_pptx, base_dir, template_pptx=template_pptx)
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
        "cjk_font": env["cjk_font"],
        "latin_font": env["latin_font"],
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
    ap.add_argument("--template", default=None, help="可选：模板 .pptx 路径（python-pptx 通道下继承母版/主题）")
    ap.add_argument("--force-stdlib", action="store_true", help="强制使用纯标准库 OpenXML 后端")
    args = ap.parse_args()

    res = generate_deck(
        Path(args.outline),
        Path(args.out),
        Path(args.manifest_dir) if args.manifest_dir else None,
        force_stdlib=args.force_stdlib,
        template_pptx=Path(args.template) if args.template else None,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
