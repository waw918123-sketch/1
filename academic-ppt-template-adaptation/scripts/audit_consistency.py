#!/usr/bin/env python3
"""全册逐页一致性与格式量化审计：输出 deviation_report.{json,md}。"""

from __future__ import annotations

import argparse
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from template_common import (  # noqa: E402
    EMU_PER_INCH,
    NS,
    REL_TYPE_IMAGE,
    REL_TYPE_LAYOUT,
    REL_TYPE_MASTER,
    REL_TYPE_THEME,
    _extract_color_node,
    apply_clr_map_override,
    check_font_availability,
    compute_distortion_pct,
    contains_cjk,
    discover_installed_fonts,
    estimate_text_box_height_pt,
    extract_bg_hex,
    extract_figure_ids,
    extract_placeholder_meta,
    extract_shape_text,
    get_image_size,
    get_xfrm_bbox,
    is_boilerplate_text,
    list_slides_in_order,
    parse_clr_map,
    parse_rels,
    parse_theme_info,
    read_json,
    read_xml_part,
    resolve_color_elem,
    sha256_bytes,
    template_parts_hashes,
    wcag_contrast,
    wcag_pass,
    write_json,
)

# 阈值定义
DISTORTION_WARN_PCT = 1.0
DISTORTION_ERROR_PCT = 2.0
TITLE_DRIFT_WARN_EMU = int(0.08 * EMU_PER_INCH)
TITLE_DRIFT_ERROR_EMU = int(0.15 * EMU_PER_INCH)
MIN_BODY_FONT_PT = 10.0
MIN_FOOTER_FONT_PT = 9.0
MIN_ICON_SIZE_IN = 0.55


def _resolve_run_font_pt(
    rpr: Optional[Any],
    para: Optional[Any] = None,
    tx_body: Optional[Any] = None,
    fallback_pt: float = 14.0,
) -> float:
    a_ns = NS["a"]
    candidates = [rpr]
    if para is not None:
        candidates.append(para.find(f"{{{a_ns}}}pPr/{{{a_ns}}}defRPr"))
    if tx_body is not None:
        candidates.append(tx_body.find(f"{{{a_ns}}}lstStyle/{{{a_ns}}}lvl1pPr/{{{a_ns}}}defRPr"))
    for node in candidates:
        if node is not None and "sz" in node.attrib:
            try:
                return float(node.attrib["sz"]) / 100.0
            except ValueError:
                pass
    return fallback_pt


def _is_theme_bound_font(fam: str, theme_font_set: set[str]) -> bool:
    if not fam:
        return True
    if fam in ("+mj-lt", "+mn-lt", "+mj-ea", "+mn-ea", "+mj-cs", "+mn-cs"):
        return True
    return fam.strip().lower() in theme_font_set


def _parse_src_rect(pic_elem: Any) -> Optional[Dict[str, int]]:
    a_ns = NS["a"]
    sr = pic_elem.find(f"./{{{NS['p']}}}blipFill/{{{a_ns}}}srcRect")
    if sr is None:
        return None
    out: Dict[str, int] = {}
    for k in ("l", "t", "r", "b"):
        if k in sr.attrib:
            try:
                out[k] = int(sr.attrib[k])
            except ValueError:
                pass
    return out or None


def audit_deck(
    pptx_path: Path,
    template_path: Optional[Path] = None,
    manifest: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """执行全册逐页一致性量化审计。"""
    p_ns, a_ns, r_ns = NS["p"], NS["a"], NS["r"]
    font_method, installed_tokens = discover_installed_fonts()

    # 基准模板哈希（来自 --template 或 manifest）
    baseline_hashes: Dict[str, str] = {}
    if template_path and template_path.is_file():
        baseline_hashes = template_parts_hashes(template_path)
    elif manifest and manifest.get("template_part_hashes"):
        baseline_hashes = dict(manifest["template_part_hashes"])

    actual_hashes = template_parts_hashes(pptx_path)
    hash_mismatches: List[Dict[str, str]] = []
    if baseline_hashes:
        for part, exp_h in sorted(baseline_hashes.items()):
            act_h = actual_hashes.get(part)
            if act_h is None:
                hash_mismatches.append({"part": part, "issue": "missing", "expected": exp_h[:12], "actual": "MISSING"})
            elif act_h != exp_h:
                hash_mismatches.append({"part": part, "issue": "modified", "expected": exp_h[:12], "actual": act_h[:12]})

    # 模板合法 layout 集合 & 授权替代字体（来自 manifest，用于消除缺字体误报）
    valid_layouts = {k for k in baseline_hashes if k.startswith("ppt/slideLayouts/")} if baseline_hashes else set()
    authorized_subs = {
        (sub.get("to") or "").strip().lower()
        for sub in (manifest.get("font_substitutions") or [] if manifest else [])
        if (sub.get("to") or "").strip()
    }

    findings: List[Dict[str, Any]] = []
    for hm in hash_mismatches:
        findings.append(
            {
                "slide": 0,
                "code": "TEMPLATE_PART_TAMPERED",
                "severity": "error",
                "message": f"模板核心部件 {hm['part']} 哈希不一致 ({hm['issue']}: 期望 {hm['expected']} vs 实际 {hm['actual']})",
            }
        )

    slide_reports: List[Dict[str, Any]] = []
    title_positions_by_layout: Dict[str, List[Tuple[int, Dict[str, int]]]] = defaultdict(list)
    declared_fig_ids: Dict[str, List[int]] = defaultdict(list)
    referenced_fig_ids: Dict[str, List[int]] = defaultdict(list)
    seen_fonts: set[str] = set()
    content_slide_count = 0
    footers_seen: List[Tuple[int, str]] = []
    page_nums_seen: List[Tuple[int, str]] = []

    with zipfile.ZipFile(pptx_path, "r") as zf:
        ordered = list_slides_in_order(zf)
        if not ordered:
            findings.append({"slide": 0, "code": "EMPTY_DECK", "severity": "error", "message": "输出 pptx 不包含任何幻灯片"})

        # 缓存 layout -> master -> theme 信息
        layout_cache: Dict[str, Dict[str, Any]] = {}

        def _get_layout_ctx(l_part: str) -> Dict[str, Any]:
            if l_part in layout_cache:
                return layout_cache[l_part]
            l_root = read_xml_part(zf, l_part)
            l_rels = parse_rels(zf, l_part)
            m_part = next((r["resolved"] for r in l_rels if r["type"] == REL_TYPE_MASTER and not r["external"]), None)
            m_root = read_xml_part(zf, m_part) if m_part else None
            m_rels = parse_rels(zf, m_part) if m_part else []
            t_part = next((r["resolved"] for r in m_rels if r["type"] == REL_TYPE_THEME and not r["external"]), None)
            theme_info = parse_theme_info(zf, t_part) if t_part else {"colors": {}, "fonts": {"major": {}, "minor": {}}}
            clr_map = apply_clr_map_override(l_root, parse_clr_map(m_root))
            t_colors = theme_info.get("colors", {})
            bg_hex = (
                extract_bg_hex(l_root, t_colors, clr_map)
                or extract_bg_hex(m_root, t_colors, clr_map)
                or t_colors.get(clr_map.get("bg1", "lt1"), "#FFFFFF")
            )
            tf_set = set(authorized_subs)
            for grp in ("major", "minor"):
                for sc in ("latin", "ea", "cs"):
                    val = (theme_info.get("fonts", {}).get(grp, {}).get(sc) or "").strip().lower()
                    if val:
                        tf_set.add(val)
            ctx = {
                "layout_part": l_part,
                "master_part": m_part,
                "theme_part": t_part,
                "theme_colors": t_colors,
                "theme_font_set": tf_set,
                "clr_map": clr_map,
                "bg_hex": bg_hex,
                "layout_phs": [],
            }
            if l_root is not None:
                st = l_root.find(f".//{{{p_ns}}}cSld/{{{p_ns}}}spTree")
                if st is not None:
                    ctx["layout_phs"] = [extract_placeholder_meta(sp) for sp in st.findall(f"{{{p_ns}}}sp")]
            layout_cache[l_part] = ctx
            return ctx

        for item in ordered:
            s_num = item["index"]
            s_part = item["part"]
            s_issues: List[Dict[str, Any]] = []
            s_root = read_xml_part(zf, s_part) if item["exists"] else None
            if s_root is None:
                msg = f"第 {s_num} 页 XML 缺失: {s_part}"
                s_issues.append({"slide": s_num, "code": "SLIDE_XML_MISSING", "severity": "error", "message": msg})
                findings.extend(s_issues)
                slide_reports.append({"slide": s_num, "layout_inherited": False, "issues": s_issues})
                continue

            s_rels = parse_rels(zf, s_part)
            layout_rel = next((r for r in s_rels if r["type"] == REL_TYPE_LAYOUT and not r["external"]), None)
            layout_part = layout_rel["resolved"] if layout_rel else ""
            layout_exists = bool(layout_part and layout_part in zf.namelist())
            layout_in_template = (not valid_layouts) or (layout_part in valid_layouts)
            layout_inherited = layout_exists and layout_in_template

            if not layout_inherited:
                s_issues.append(
                    {
                        "slide": s_num,
                        "code": "LAYOUT_NOT_INHERITED",
                        "severity": "error",
                        "message": f"第 {s_num} 页未真实继承模板 slideLayout（当前目标: {layout_part or 'NONE'}）",
                    }
                )

            ctx = _get_layout_ctx(layout_part) if layout_exists else {
                "theme_colors": {}, "theme_font_set": set(), "clr_map": {}, "bg_hex": "#FFFFFF", "layout_phs": []
            }
            slide_clr_map = apply_clr_map_override(s_root, ctx["clr_map"])
            slide_bg = extract_bg_hex(s_root, ctx["theme_colors"], slide_clr_map) or ctx["bg_hex"]
            rel_map = {r["id"]: r for r in s_rels}

            sp_tree = s_root.find(f".//{{{p_ns}}}cSld/{{{p_ns}}}spTree")
            title_bbox = None
            title_pt = None
            body_pts: List[float] = []
            caption_pts: List[float] = []
            has_footer = False
            footer_txt = ""
            has_sld_num = False
            sld_num_txt = ""
            is_cover = s_num == 1
            if manifest:
                ms = next((x for x in manifest.get("slides", []) if x["slide_num"] == s_num), None)
                if ms:
                    is_cover = ms.get("role") == "cover"
            if not is_cover:
                content_slide_count += 1

            pics_checked: List[Dict[str, Any]] = []
            boilerplate_hits: List[str] = []

            if sp_tree is not None:
                for sp in sp_tree.findall(f"{{{p_ns}}}sp"):
                    meta = extract_placeholder_meta(sp)
                    name_low = meta["name"].lower()
                    txt = meta["text"]
                    bbox = meta["bbox"]

                    # 残余占位符检查
                    bp = is_boilerplate_text(txt)
                    if bp:
                        boilerplate_hits.append(bp)
                        s_issues.append(
                            {
                                "slide": s_num,
                                "code": "BOILERPLATE_LEAK",
                                "severity": "error",
                                "message": f"第 {s_num} 页残留占位符提示词: \"{bp}\"",
                            }
                        )

                    # 区分形状角色
                    is_title = meta["ph_type"] in ("ctrTitle", "title") or name_low.startswith("title")
                    is_ftr = meta["ph_type"] == "ftr" or name_low == "footer"
                    is_num = meta["ph_type"] == "sldNum" or name_low == "slidenumber"
                    is_dt = meta["ph_type"] == "dt"
                    is_cap = "caption" in name_low
                    is_src = "sourceref" in name_low
                    is_aux = is_ftr or is_num or is_dt or is_cap or is_src
                    is_body = meta["ph_type"] in ("body", "obj") or name_low == "body" or (not is_title and not is_aux and bool(txt))

                    if is_title and bbox:
                        title_bbox = bbox
                        if not is_cover:
                            title_positions_by_layout[layout_part].append((s_num, bbox))
                    if is_ftr and txt:
                        has_footer = True
                        footer_txt = txt
                    if is_num and txt:
                        has_sld_num = True
                        sld_num_txt = txt

                    # 图号声明 vs 正文引用收集
                    if txt:
                        fids = extract_figure_ids(txt)
                        if is_cap:
                            for fid in fids:
                                declared_fig_ids[fid].append(s_num)
                        elif is_body or is_title:
                            for fid in fids:
                                referenced_fig_ids[fid].append(s_num)

                    # 检查 run 字号、字体一致性、WCAG 对比度
                    tx_body = sp.find(f"{{{p_ns}}}txBody")
                    para_texts: List[str] = []
                    shape_min_pt: Optional[float] = None
                    shape_max_pt: Optional[float] = None
                    if tx_body is not None:
                        for para in tx_body.findall(f"{{{a_ns}}}p"):
                            ptxt = "".join(t.text or "" for t in para.findall(f".//{{{a_ns}}}t"))
                            if ptxt.strip():
                                para_texts.append(ptxt)
                            for r_el in para.findall(f"{{{a_ns}}}r"):
                                t_el = r_el.find(f"{{{a_ns}}}t")
                                rtxt = (t_el.text or "").strip() if t_el is not None else ""
                                if not rtxt:
                                    continue
                                rpr = r_el.find(f"{{{a_ns}}}rPr")
                                fpt = _resolve_run_font_pt(rpr, para=para, tx_body=tx_body, fallback_pt=14.0)
                                bold = (rpr is not None and rpr.attrib.get("b") in ("1", "true"))
                                shape_min_pt = fpt if shape_min_pt is None else min(shape_min_pt, fpt)
                                shape_max_pt = fpt if shape_max_pt is None else max(shape_max_pt, fpt)

                                if is_title:
                                    title_pt = fpt if title_pt is None else min(title_pt, fpt)
                                elif is_body:
                                    body_pts.append(fpt)
                                elif is_cap:
                                    caption_pts.append(fpt)

                                # 字体下限红线
                                if (is_body or is_title) and fpt < MIN_BODY_FONT_PT:
                                    s_issues.append(
                                        {
                                            "slide": s_num,
                                            "code": "FONT_TOO_SMALL",
                                            "severity": "error",
                                            "message": f"第 {s_num} 页 {meta['name'] or meta['ph_type']} 字号过小 ({fpt:.1f}pt < {MIN_BODY_FONT_PT:.0f}pt)",
                                        }
                                    )
                                elif (is_ftr or is_num or is_cap or is_src) and fpt < MIN_FOOTER_FONT_PT:
                                    s_issues.append(
                                        {
                                            "slide": s_num,
                                            "code": "CAPTION_FONT_TOO_SMALL",
                                            "severity": "error",
                                            "message": f"第 {s_num} 页辅助文字过小 ({fpt:.1f}pt < {MIN_FOOTER_FONT_PT:.0f}pt)",
                                        }
                                    )

                                # 字体绑定主题检查
                                if rpr is not None:
                                    ln = rpr.find(f"{{{a_ns}}}latin")
                                    en = rpr.find(f"{{{a_ns}}}ea")
                                    l_fam = ln.attrib.get("typeface", "") if ln is not None else ""
                                    e_fam = en.attrib.get("typeface", "") if en is not None else ""
                                    if l_fam:
                                        seen_fonts.add(l_fam)
                                    if e_fam:
                                        seen_fonts.add(e_fam)
                                    has_cjk = contains_cjk(rtxt)
                                    if has_cjk and not e_fam:
                                        s_issues.append(
                                            {
                                                "slide": s_num,
                                                "code": "MISSING_EA_FONT",
                                                "severity": "warning",
                                                "message": f"第 {s_num} 页含中文文本但未显式绑定东亚字体 <a:ea>",
                                            }
                                        )
                                    if ctx["theme_font_set"]:
                                        if l_fam and not _is_theme_bound_font(l_fam, ctx["theme_font_set"]):
                                            s_issues.append(
                                                {
                                                    "slide": s_num,
                                                    "code": "OFF_THEME_FONT",
                                                    "severity": "warning",
                                                    "message": f"第 {s_num} 页拉丁字体 {l_fam} 与模板主题字体不一致",
                                                }
                                            )
                                        if e_fam and not _is_theme_bound_font(e_fam, ctx["theme_font_set"]):
                                            s_issues.append(
                                                {
                                                    "slide": s_num,
                                                    "code": "OFF_THEME_EA_FONT",
                                                    "severity": "warning",
                                                    "message": f"第 {s_num} 页东亚字体 {e_fam} 与模板主题字体不一致",
                                                }
                                            )

                                    # WCAG 对比度审计
                                    sf = rpr.find(f"{{{a_ns}}}solidFill")
                                    if sf is not None:
                                        fg_hex = resolve_color_elem(_extract_color_node(sf), ctx["theme_colors"], slide_clr_map)
                                        if fg_hex and slide_bg:
                                            ratio = wcag_contrast(fg_hex, slide_bg)
                                            passed, req, _ = wcag_pass(ratio, font_pt=fpt, bold=bold)
                                            if not passed:
                                                sev = "error" if ratio < (2.5 if req == 3.0 else 3.0) else "warning"
                                                s_issues.append(
                                                    {
                                                        "slide": s_num,
                                                        "code": "LOW_CONTRAST",
                                                        "severity": sev,
                                                        "message": f"第 {s_num} 页对比度不足 ({fg_hex} vs {slide_bg} = {ratio:.2f}:1 < {req:.1f}:1, {fpt:.1f}pt)",
                                                    }
                                                )

                    # 文本框溢出估算
                    if bbox and para_texts and shape_max_pt and (is_body or is_title):
                        w_pt = max(18.0, (bbox["cx"] - 182880) / 12700.0)
                        h_pt = max(10.0, (bbox["cy"] - 91440) / 12700.0)
                        req_h, _ = estimate_text_box_height_pt(
                            para_texts, w_pt, shape_max_pt, line_spacing=1.22 if is_body else 1.15,
                            space_after_pt=4.0 if is_body else 0.0, bold=is_title,
                        )
                        if req_h > h_pt * 1.18:
                            s_issues.append(
                                {
                                    "slide": s_num,
                                    "code": "TEXT_OVERFLOW_RISK",
                                    "severity": "warning",
                                    "message": f"第 {s_num} 页 {meta['name'] or meta['ph_type']} 估算高度超出框体 ({req_h:.1f}pt > {h_pt:.1f}pt)",
                                }
                            )

                # 图片畸变检查
                for pic in sp_tree.findall(f"{{{p_ns}}}pic"):
                    bb = get_xfrm_bbox(pic)
                    blip = pic.find(f".//{{{a_ns}}}blip")
                    if bb is None or blip is None:
                        continue
                    w_in = bb["cx"] / EMU_PER_INCH
                    h_in = bb["cy"] / EMU_PER_INCH
                    if w_in < MIN_ICON_SIZE_IN and h_in < MIN_ICON_SIZE_IN:
                        continue
                    rid = blip.attrib.get(f"{{{r_ns}}}embed", "")
                    rel = rel_map.get(rid)
                    if not rel or rel["external"] or rel["resolved"] not in zf.namelist():
                        s_issues.append(
                            {
                                "slide": s_num,
                                "code": "BROKEN_IMAGE_REL",
                                "severity": "error",
                                "message": f"第 {s_num} 页图片关系失效 ({rid})",
                            }
                        )
                        continue
                    img_bytes = zf.read(rel["resolved"])
                    dims = get_image_size(img_bytes, Path(rel["resolved"]).suffix)
                    if not dims:
                        continue
                    sr = _parse_src_rect(pic)
                    dist = compute_distortion_pct(dims[0], dims[1], bb["cx"], bb["cy"], src_rect=sr)
                    pics_checked.append({"part": rel["resolved"], "distortion_pct": dist})
                    if dist > DISTORTION_ERROR_PCT:
                        s_issues.append(
                            {
                                "slide": s_num,
                                "code": "IMAGE_STRETCHED",
                                "severity": "error",
                                "message": f"第 {s_num} 页图片 {Path(rel['resolved']).name} 拉伸畸变 {dist:.2f}% (> {DISTORTION_ERROR_PCT:.1f}%)",
                            }
                        )
                    elif dist > DISTORTION_WARN_PCT:
                        s_issues.append(
                            {
                                "slide": s_num,
                                "code": "IMAGE_ASPECT_DRIFT",
                                "severity": "warning",
                                "message": f"第 {s_num} 页图片 {Path(rel['resolved']).name} 比例偏差 {dist:.2f}%",
                            }
                        )

                # 原生表格单元格审计（残留提示词/字号下限/东亚字体/引用收集）
                for gf in sp_tree.findall(f"{{{p_ns}}}graphicFrame"):
                    tbl = gf.find(f".//{{{a_ns}}}tbl")
                    if tbl is None:
                        continue
                    for tc in tbl.findall(f".//{{{a_ns}}}tc"):
                        for para in tc.findall(f".//{{{a_ns}}}p"):
                            for r_el in para.findall(f"{{{a_ns}}}r"):
                                t_el = r_el.find(f"{{{a_ns}}}t")
                                rtxt = (t_el.text or "").strip() if t_el is not None else ""
                                if not rtxt:
                                    continue
                                bp = is_boilerplate_text(rtxt)
                                if bp:
                                    boilerplate_hits.append(bp)
                                    s_issues.append({"slide": s_num, "code": "BOILERPLATE_LEAK", "severity": "error", "message": f"第 {s_num} 页表格残留占位符提示词: \"{bp}\""})
                                for fid in extract_figure_ids(rtxt):
                                    referenced_fig_ids[fid].append(s_num)
                                rpr = r_el.find(f"{{{a_ns}}}rPr")
                                fpt = _resolve_run_font_pt(rpr, para=para, fallback_pt=11.0)
                                if fpt < MIN_FOOTER_FONT_PT:
                                    s_issues.append({"slide": s_num, "code": "TABLE_FONT_TOO_SMALL", "severity": "error", "message": f"第 {s_num} 页表格字号过小 ({fpt:.1f}pt < {MIN_FOOTER_FONT_PT:.0f}pt)"})
                                if rpr is not None and contains_cjk(rtxt) and rpr.find(f"{{{a_ns}}}ea") is None:
                                    s_issues.append({"slide": s_num, "code": "MISSING_EA_FONT", "severity": "warning", "message": f"第 {s_num} 页表格含中文但未显式绑定 <a:ea>"})

            # 阶梯单调性检查（title_pt > body_pt >= caption_pt）
            if title_pt is not None and body_pts and title_pt <= max(body_pts):
                s_issues.append(
                    {
                        "slide": s_num,
                        "code": "HIERARCHY_BROKEN",
                        "severity": "warning",
                        "message": f"第 {s_num} 页字号阶梯倒挂: 标题 {title_pt:.1f}pt <= 正文 {max(body_pts):.1f}pt",
                    }
                )

            # 页脚/页码全册检查（非封面）
            if not is_cover:
                if not has_footer:
                    s_issues.append(
                        {
                            "slide": s_num,
                            "code": "MISSING_FOOTER",
                            "severity": "error",
                            "message": f"第 {s_num} 页缺失统一页脚",
                        }
                    )
                else:
                    footers_seen.append((s_num, footer_txt))
                if not has_sld_num:
                    s_issues.append(
                        {
                            "slide": s_num,
                            "code": "MISSING_PAGE_NUMBER",
                            "severity": "error",
                            "message": f"第 {s_num} 页缺失页码",
                        }
                    )
                else:
                    page_nums_seen.append((s_num, sld_num_txt))

            findings.extend(s_issues)
            slide_reports.append(
                {
                    "slide": s_num,
                    "layout_part": layout_part,
                    "layout_inherited": layout_inherited,
                    "is_cover": is_cover,
                    "title_bbox": title_bbox,
                    "title_pt": title_pt,
                    "body_min_pt": min(body_pts) if body_pts else None,
                    "has_footer": has_footer,
                    "footer_text": footer_txt,
                    "has_page_number": has_sld_num,
                    "page_number_text": sld_num_txt,
                    "images": pics_checked,
                    "boilerplate_hits": boilerplate_hits,
                    "issue_count": len(s_issues),
                    "issues": s_issues,
                }
            )

    # 跨页标题位置漂移审计（同一 layout 的所有内容页）
    for l_part, entries in title_positions_by_layout.items():
        if len(entries) < 2:
            continue
        ref_s, ref_bb = entries[0]
        for s_num, bb in entries[1:]:
            drift = max(abs(bb["x"] - ref_bb["x"]), abs(bb["y"] - ref_bb["y"]))
            drift_in = drift / EMU_PER_INCH
            if drift > TITLE_DRIFT_ERROR_EMU:
                findings.append(
                    {
                        "slide": s_num,
                        "code": "TITLE_BBOX_DRIFT",
                        "severity": "error",
                        "message": f"第 {s_num} 页标题位置相对第 {ref_s} 页漂移 {drift_in:.2f} in (> 0.15 in)",
                    }
                )
            elif drift > TITLE_DRIFT_WARN_EMU:
                findings.append(
                    {
                        "slide": s_num,
                        "code": "TITLE_BBOX_DRIFT",
                        "severity": "warning",
                        "message": f"第 {s_num} 页标题位置相对第 {ref_s} 页轻微漂移 {drift_in:.2f} in",
                    }
                )

    # 跨页页脚一致性
    if footers_seen:
        cnt = Counter(txt for _, txt in footers_seen)
        canonical = cnt.most_common(1)[0][0]
        for s_num, txt in footers_seen:
            if txt != canonical:
                findings.append(
                    {
                        "slide": s_num,
                        "code": "FOOTER_INCONSISTENT",
                        "severity": "error",
                        "message": f"第 {s_num} 页页脚 \"{txt}\" 与全册基准 \"{canonical}\" 不一致",
                    }
                )

    # 页码错序/重复检查
    seen_pnum_vals: set[str] = set()
    for s_num, txt in page_nums_seen:
        head = txt.split("/")[0].strip()
        if head in seen_pnum_vals:
            findings.append(
                {
                    "slide": s_num,
                    "code": "PAGE_NUMBER_DUPLICATE",
                    "severity": "error",
                    "message": f"第 {s_num} 页页码重复: {txt}",
                }
            )
        seen_pnum_vals.add(head)
        if head.isdigit() and int(head) != s_num:
            findings.append(
                {
                    "slide": s_num,
                    "code": "PAGE_NUMBER_MISMATCH",
                    "severity": "warning",
                    "message": f"第 {s_num} 页页码文本 \"{txt}\" 与实际页序 {s_num} 不一致",
                }
            )

    # 图号与正文引用对账（悬空引用拦截！）
    for fid, ref_slides in sorted(referenced_fig_ids.items()):
        if fid not in declared_fig_ids:
            findings.append(
                {
                    "slide": ref_slides[0],
                    "code": "DANGLING_FIGURE_REF",
                    "severity": "error",
                    "message": f"正文引用了 {fid}（页 {ref_slides}），但全册图注中未声明对应图表",
                }
            )

    # 字体回退风险清单
    font_audit = [check_font_availability(f, font_method, installed_tokens) for f in sorted(seen_fonts)]
    missing_fonts = [fa["family"] for fa in font_audit if fa.get("fallback_risk") == "high"]

    # 去重计数汇总
    error_count = sum(1 for f in findings if f["severity"] == "error")
    warn_count = sum(1 for f in findings if f["severity"] == "warning")
    info_count = sum(1 for f in findings if f["severity"] == "info")

    return {
        "pptx_file": pptx_path.name,
        "slide_count": len(slide_reports),
        "content_slide_count": content_slide_count,
        "template_hash_check": {
            "checked": bool(baseline_hashes),
            "parts_checked": len(baseline_hashes),
            "mismatches": hash_mismatches,
            "intact": len(hash_mismatches) == 0,
        },
        "all_layouts_inherited": all(s.get("layout_inherited", False) for s in slide_reports) if slide_reports else False,
        "figure_cross_ref": {
            "declared": dict(sorted(declared_fig_ids.items())),
            "referenced": dict(sorted(referenced_fig_ids.items())),
            "dangling": sorted(fid for fid in referenced_fig_ids if fid not in declared_fig_ids),
        },
        "font_audit": font_audit,
        "missing_fonts": missing_fonts,
        "summary": {
            "errors": error_count,
            "warnings": warn_count,
            "info": info_count,
            "status": "pass" if error_count == 0 else "fail",
        },
        "findings": findings,
        "slides": slide_reports,
    }


def render_deviation_markdown(report: Dict[str, Any]) -> str:
    """生成可读的 deviation_report.md 逐页偏差报告。"""
    s = report["summary"]
    lines = [
        "# 全册一致性与逐页偏差报告",
        "",
        f"- **文件**：`{report['pptx_file']}`",
        f"- **总页数 / 内容页数**：{report['slide_count']} / {report['content_slide_count']}",
        f"- **状态**：`{s['status']}`（error={s['errors']}, warning={s['warnings']}, info={s['info']}）",
        f"- **母版/主题 SHA-256 完整保留**：`{report['template_hash_check']['intact']}`（核验 {report['template_hash_check']['parts_checked']} 个核心 XML）",
        f"- **全册 layout 真实继承**：`{report['all_layouts_inherited']}`",
        f"- **高风险缺失字体**：{', '.join(report['missing_fonts']) if report['missing_fonts'] else '无'}",
        f"- **悬空图表引用**：{', '.join(report['figure_cross_ref']['dangling']) if report['figure_cross_ref']['dangling'] else '无'}",
        "",
        "## 逐页审计摘要",
        "",
        "| 页码 | 继承版式 | 标题字号(pt) | 正文最小字号(pt) | 页脚 | 页码标记 | 图片最大畸变(%) | 问题数 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for sl in report["slides"]:
        max_dist = max((im["distortion_pct"] for im in sl.get("images", [])), default=0.0)
        lines.append(
            f"| {sl['slide']} | `{'YES' if sl.get('layout_inherited') else 'NO'}` | "
            f"{sl.get('title_pt') or '-'} | {sl.get('body_min_pt') or '-'} | "
            f"{'✓' if sl.get('has_footer') else ('(cover)' if sl.get('is_cover') else '✗')} | "
            f"{sl.get('page_number_text') or ('(cover)' if sl.get('is_cover') else '✗')} | "
            f"{max_dist:.2f} | {sl.get('issue_count', 0)} |"
        )
    lines.extend(["", "## 发现明细", ""])
    if not report["findings"]:
        lines.append("- 未检测到偏差或违规项。")
    else:
        for f in report["findings"]:
            tag = "全册" if f["slide"] == 0 else f"第 {f['slide']} 页"
            lines.append(f"- **[{f['severity'].upper()}] `{f['code']}`**（{tag}）：{f['message']}")
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="对输出 .pptx 执行全册一致性与格式量化审计")
    parser.add_argument("--pptx", required=True, help="待审计 .pptx 路径")
    parser.add_argument("--template", help="目标模板 .pptx 路径（用于母版/主题哈希比对）")
    parser.add_argument("--manifest", help="可选：adaptation_manifest.json 路径")
    parser.add_argument("--out-dir", required=True, help="输出 deviation_report.{json,md} 目录")
    args = parser.parse_args(argv)

    manifest = read_json(args.manifest) if args.manifest and Path(args.manifest).is_file() else None
    report = audit_deck(
        Path(args.pptx),
        template_path=Path(args.template) if args.template else None,
        manifest=manifest,
    )
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_json(out_dir / "deviation_report.json", report)
    (out_dir / "deviation_report.md").write_text(render_deviation_markdown(report), encoding="utf-8")
    print(
        f"[audit_consistency] {report['summary']['status']}: "
        f"slides={report['slide_count']}, errors={report['summary']['errors']}, warnings={report['summary']['warnings']}"
    )
    return 0 if report["summary"]["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
