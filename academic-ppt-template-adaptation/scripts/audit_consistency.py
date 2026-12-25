#!/usr/bin/env python3
"""全册逐页一致性量化审计（v4：仅留 6 类致命硬伤为 ERROR，其余降级为 WARNING/INFO）。"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from template_common import (  # noqa: E402
    EMU_PER_INCH, NS, REL_TYPE_LAYOUT, REL_TYPE_MASTER, REL_TYPE_THEME,
    _extract_color_node, apply_clr_map_override, check_font_availability,
    compute_distortion_pct, contains_cjk, discover_installed_fonts,
    estimate_text_box_height_pt, extract_bg_hex, extract_figure_ids,
    extract_placeholder_meta, get_image_size, get_xfrm_bbox, is_boilerplate_text,
    list_slides_in_order, parse_clr_map, parse_rels, parse_theme_info,
    read_json, read_xml_part, resolve_color_elem, template_parts_hashes,
    wcag_contrast, wcag_pass, write_json,
)

DISTORTION_WARN_PCT = 1.0
DISTORTION_ERROR_PCT = 2.0
TITLE_DRIFT_WARN_EMU = int(0.08 * EMU_PER_INCH)
MIN_BODY_FONT_PT = 10.0
MIN_FOOTER_FONT_PT = 9.0
MIN_ICON_SIZE_IN = 0.55
FIG_CAPTION_PREFIX_RE = re.compile(r"^\s*(?:Figs?\.?|Figures?|Tables?|图|表)\s*\d+\s*[:：.—\-]", re.I)
AUX_NAME_RE = re.compile(r"(footer|slidenumber|sourceref|caption|footnote|copyright|watermark|badge|label|date|图注|表注|版权|水印|页眉|页脚|页码)", re.I)
AUX_TEXT_RE = re.compile(r"^\s*(?:\([a-z0-9]\)|\[\d+\]|注[:：]|note[:：]|source[:：]|©|\*|\d+\s*/\s*\d+|\d{4}[-/.]\d{1,2})", re.I)
BG_PIC_NAME_RE = re.compile(r"(background|wallpaper|watermark|\bbg\b|背景|水印)", re.I)


def _has_grad_or_img_bg(root: Any, p_ns: str, a_ns: str) -> bool:
    if root is None:
        return False
    bp = root.find(f"./{{{p_ns}}}cSld/{{{p_ns}}}bg/{{{p_ns}}}bgPr")
    return bp is not None and (bp.find(f"{{{a_ns}}}gradFill") is not None or bp.find(f"{{{a_ns}}}blipFill") is not None)


def _issue(lst: List[Dict[str, Any]], slide: int, code: str, sev: str, msg: str) -> None:
    lst.append({"slide": slide, "code": code, "severity": sev, "message": msg})


def _resolve_run_font_pt(rpr: Any, para: Any = None, tx_body: Any = None, fallback: float = 14.0) -> float:
    a = NS["a"]
    for node in (rpr, para.find(f"{{{a}}}pPr/{{{a}}}defRPr") if para is not None else None,
                 tx_body.find(f"{{{a}}}lstStyle/{{{a}}}lvl1pPr/{{{a}}}defRPr") if tx_body is not None else None):
        if node is not None and "sz" in node.attrib:
            try:
                return float(node.attrib["sz"]) / 100.0
            except ValueError:
                pass
    return fallback


def _is_theme_font(fam: str, tf_set: set[str]) -> bool:
    return (not fam) or fam in ("+mj-lt", "+mn-lt", "+mj-ea", "+mn-ea", "+mj-cs", "+mn-cs") or fam.strip().lower() in tf_set


def _parse_src_rect(pic: Any) -> Optional[Dict[str, int]]:
    sr = pic.find(f"./{{{NS['p']}}}blipFill/{{{NS['a']}}}srcRect")
    if sr is None:
        return None
    out = {}
    for k in ("l", "t", "r", "b"):
        if k in sr.attrib:
            try:
                out[k] = int(sr.attrib[k])
            except ValueError:
                pass
    return out or None


def audit_deck(pptx_path: Path, template_path: Optional[Path] = None, manifest: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """执行全册逐页审计；ERROR 仅留致命硬伤（母版篡改/断继承/拉伸>2%/正文<10pt/损坏/悬空图号），其余降为 WARNING/INFO。"""
    p_ns, a_ns, r_ns = NS["p"], NS["a"], NS["r"]
    font_method, installed_tokens = discover_installed_fonts()
    baseline = template_parts_hashes(template_path) if (template_path and template_path.is_file()) else dict((manifest or {}).get("template_part_hashes") or {})
    actual = template_parts_hashes(pptx_path)
    hash_mismatches = [
        {"part": part, "issue": "missing" if part not in actual else "modified", "expected": exp[:12], "actual": actual[part][:12] if part in actual else "MISSING"}
        for part, exp in sorted(baseline.items()) if actual.get(part) != exp
    ]
    valid_layouts = {k for k in baseline if k.startswith("ppt/slideLayouts/")}
    auth_subs = {(s.get("to") or "").strip().lower() for s in ((manifest or {}).get("font_substitutions") or []) if (s.get("to") or "").strip()}

    findings: List[Dict[str, Any]] = []
    for hm in hash_mismatches:
        _issue(findings, 0, "TEMPLATE_PART_TAMPERED", "error", f"模板核心部件 {hm['part']} 哈希不一致 ({hm['issue']}: {hm['expected']} vs {hm['actual']})")

    slide_reports, footers_seen, pnums_seen = [], [], []
    title_pos: Dict[str, List[Tuple[int, Dict[str, int]]]] = defaultdict(list)
    decl_figs, ref_figs = defaultdict(list), defaultdict(list)
    seen_fonts: set[str] = set()
    content_n = 0

    with zipfile.ZipFile(pptx_path, "r") as zf:
        pres_root = read_xml_part(zf, "ppt/presentation.xml")
        sld_sz = pres_root.find(f"{{{p_ns}}}sldSz") if pres_root is not None else None
        canvas_area = (int(sld_sz.attrib.get("cx", 12192000)) * int(sld_sz.attrib.get("cy", 6858000))) if sld_sz is not None else (12192000 * 6858000)
        ordered = list_slides_in_order(zf)
        if not ordered:
            _issue(findings, 0, "EMPTY_DECK", "error", "输出 pptx 不包含任何幻灯片")
        l_cache: Dict[str, Dict[str, Any]] = {}

        def _ctx(lp: str) -> Dict[str, Any]:
            if lp in l_cache:
                return l_cache[lp]
            lr = read_xml_part(zf, lp)
            mp = next((r["resolved"] for r in parse_rels(zf, lp) if r["type"] == REL_TYPE_MASTER and not r["external"]), None)
            mr = read_xml_part(zf, mp) if mp else None
            tp = next((r["resolved"] for r in (parse_rels(zf, mp) if mp else []) if r["type"] == REL_TYPE_THEME and not r["external"]), None)
            ti = parse_theme_info(zf, tp) if tp else {"colors": {}, "fonts": {"major": {}, "minor": {}}}
            cm = apply_clr_map_override(lr, parse_clr_map(mr))
            tc = ti.get("colors", {})
            bg = extract_bg_hex(lr, tc, cm) or extract_bg_hex(mr, tc, cm) or tc.get(cm.get("bg1", "lt1"), "#FFFFFF")
            tf = set(auth_subs) | {
                (ti.get("fonts", {}).get(g, {}).get(sc) or "").strip().lower()
                for g in ("major", "minor") for sc in ("latin", "ea", "cs")
            }
            tf.discard("")
            l_cache[lp] = {"theme_colors": tc, "theme_font_set": tf, "clr_map": cm, "bg_hex": bg, "complex_bg": _has_grad_or_img_bg(lr, p_ns, a_ns) or _has_grad_or_img_bg(mr, p_ns, a_ns)}
            return l_cache[lp]

        z_names = set(zf.namelist())
        for item in ordered:
            sn, sp_part = item["index"], item["part"]
            si: List[Dict[str, Any]] = []
            s_root = read_xml_part(zf, sp_part) if item["exists"] else None
            if s_root is None:
                _issue(si, sn, "SLIDE_XML_MISSING", "error", f"第 {sn} 页 XML 缺失: {sp_part}")
                findings.extend(si)
                slide_reports.append({"slide": sn, "layout_inherited": False, "issues": si})
                continue

            s_rels = parse_rels(zf, sp_part)
            l_rel = next((r for r in s_rels if r["type"] == REL_TYPE_LAYOUT and not r["external"]), None)
            lp = l_rel["resolved"] if l_rel else ""
            l_exists = bool(lp and lp in z_names)
            inherited = l_exists and ((not valid_layouts) or (lp in valid_layouts))
            if not inherited:
                _issue(si, sn, "LAYOUT_NOT_INHERITED", "error", f"第 {sn} 页未真实继承模板 slideLayout（当前: {lp or 'NONE'}）")

            ctx = _ctx(lp) if l_exists else {"theme_colors": {}, "theme_font_set": set(), "clr_map": {}, "bg_hex": "#FFFFFF", "complex_bg": False}
            scm = apply_clr_map_override(s_root, ctx["clr_map"])
            s_bg = extract_bg_hex(s_root, ctx["theme_colors"], scm) or ctx["bg_hex"]
            complex_bg = ctx.get("complex_bg", False) or _has_grad_or_img_bg(s_root, p_ns, a_ns)
            rel_map = {r["id"]: r for r in s_rels}
            sp_tree = s_root.find(f".//{{{p_ns}}}cSld/{{{p_ns}}}spTree")

            title_bb = title_pt = None
            body_pts: List[float] = []
            has_ftr = has_num = has_body_txt = has_tbl = False
            ftr_txt = num_txt = ""
            pics, bp_hits = [], []
            ms_role = ""
            is_cover = (sn == 1)
            if manifest and (ms := next((x for x in manifest.get("slides", []) if x["slide_num"] == sn), None)):
                ms_role = str(ms.get("role") or "").lower()
                is_cover = ms_role == "cover"
            if not is_cover:
                content_n += 1

            if sp_tree is not None:
                for sp in sp_tree.findall(f"{{{p_ns}}}sp"):
                    m = extract_placeholder_meta(sp)
                    nl, txt, bb, pt = m["name"].lower(), m["text"], m["bbox"], m["ph_type"]
                    if (bp := is_boilerplate_text(txt)):
                        bp_hits.append(bp)
                        _issue(si, sn, "BOILERPLATE_LEAK", "warning", f"第 {sn} 页疑似残留模板提示词: \"{bp}\"")
                    is_t = pt in ("ctrTitle", "title") or nl.startswith("title")
                    is_f = pt == "ftr" or nl == "footer"
                    is_n = pt == "sldNum" or nl == "slidenumber"
                    is_c = "caption" in nl or "图注" in nl or "表注" in nl or (pt not in ("ctrTitle", "title", "body", "obj") and nl != "body" and bool(FIG_CAPTION_PREFIX_RE.match(txt or "")))
                    is_aux = is_f or is_n or pt == "dt" or is_c or bool(AUX_NAME_RE.search(nl)) or (pt not in ("ctrTitle", "title", "body", "obj") and nl != "body" and len(txt) < 12 and bool(AUX_TEXT_RE.match(txt or "")))
                    is_b = pt in ("body", "obj") or nl == "body" or (not is_t and not is_aux and bool(txt))
                    if is_b and txt:
                        has_body_txt = True
                    if is_t and bb:
                        title_bb = bb
                        if not is_cover:
                            title_pos[lp].append((sn, bb))
                    if is_f and txt:
                        has_ftr, ftr_txt = True, txt
                    if is_n and txt:
                        has_num, num_txt = True, txt
                    if txt:
                        for fid in extract_figure_ids(txt):
                            if is_c:
                                decl_figs[fid].append(sn)
                            elif is_b or is_t:
                                ref_figs[fid].append(sn)

                    tx = sp.find(f"{{{p_ns}}}txBody")
                    p_txts, max_pt = [], None
                    if tx is not None:
                        for para in tx.findall(f"{{{a_ns}}}p"):
                            ptxt = "".join(t.text or "" for t in para.findall(f".//{{{a_ns}}}t"))
                            if ptxt.strip():
                                p_txts.append(ptxt)
                            for r_el in para.findall(f"{{{a_ns}}}r"):
                                t_el = r_el.find(f"{{{a_ns}}}t")
                                rtxt = (t_el.text or "").strip() if t_el is not None else ""
                                if not rtxt:
                                    continue
                                rpr = r_el.find(f"{{{a_ns}}}rPr")
                                fpt = _resolve_run_font_pt(rpr, para, tx, 14.0)
                                bold = rpr is not None and rpr.attrib.get("b") in ("1", "true")
                                max_pt = fpt if max_pt is None else max(max_pt, fpt)
                                if is_t:
                                    title_pt = fpt if title_pt is None else min(title_pt, fpt)
                                elif is_b:
                                    body_pts.append(fpt)
                                if (is_b or is_t) and fpt < MIN_BODY_FONT_PT:
                                    _issue(si, sn, "FONT_TOO_SMALL", "error", f"第 {sn} 页 {m['name'] or pt} 字号过小 ({fpt:.1f}pt < 10pt)")
                                elif is_aux and fpt < MIN_FOOTER_FONT_PT:
                                    _issue(si, sn, "CAPTION_FONT_TOO_SMALL", "warning", f"第 {sn} 页辅助文字偏小 ({fpt:.1f}pt < 9pt)")
                                if rpr is not None:
                                    ln, en = rpr.find(f"{{{a_ns}}}latin"), rpr.find(f"{{{a_ns}}}ea")
                                    lf, ef = (ln.attrib.get("typeface", "") if ln is not None else ""), (en.attrib.get("typeface", "") if en is not None else "")
                                    if lf:
                                        seen_fonts.add(lf)
                                    if ef:
                                        seen_fonts.add(ef)
                                    if contains_cjk(rtxt) and not ef:
                                        _issue(si, sn, "MISSING_EA_FONT", "warning", f"第 {sn} 页含中文但未显式绑定 <a:ea>")
                                    if ctx["theme_font_set"]:
                                        if lf and not _is_theme_font(lf, ctx["theme_font_set"]):
                                            _issue(si, sn, "OFF_THEME_FONT", "warning", f"第 {sn} 页拉丁字体 {lf} 与主题不一致")
                                        if ef and not _is_theme_font(ef, ctx["theme_font_set"]):
                                            _issue(si, sn, "OFF_THEME_EA_FONT", "warning", f"第 {sn} 页东亚字体 {ef} 与主题不一致")
                                    if (sf := rpr.find(f"{{{a_ns}}}solidFill")) is not None:
                                        cnode = _extract_color_node(sf)
                                        has_alpha = cnode is not None and cnode.find(f"{{{a_ns}}}alpha") is not None
                                        fg = resolve_color_elem(cnode, ctx["theme_colors"], scm)
                                        if fg and s_bg:
                                            ratio = wcag_contrast(fg, s_bg)
                                            ok, req, _ = wcag_pass(ratio, fpt, bold)
                                            if not ok:
                                                hint = "（含渐变/底图/透明，建议目视复核）" if (complex_bg or has_alpha) else ""
                                                _issue(si, sn, "LOW_CONTRAST", "warning", f"第 {sn} 页对比度不足 ({fg} vs {s_bg} = {ratio:.2f}:1 < {req:.1f}:1){hint}")
                    if bb and p_txts and max_pt and (is_b or is_t):
                        req_h, _ = estimate_text_box_height_pt(p_txts, max(18.0, (bb["cx"] - 182880) / 12700.0), max_pt, 1.22 if is_b else 1.15, 4.0 if is_b else 0.0, bold=is_t)
                        h_pt = max(10.0, (bb["cy"] - 91440) / 12700.0)
                        if req_h > h_pt * 1.18:
                            _issue(si, sn, "TEXT_OVERFLOW_RISK", "warning", f"第 {sn} 页 {m['name'] or m['ph_type']} 估算高度超框 ({req_h:.1f}pt > {h_pt:.1f}pt)")

                for pic in sp_tree.findall(f"{{{p_ns}}}pic"):
                    bb, blip = get_xfrm_bbox(pic), pic.find(f".//{{{a_ns}}}blip")
                    if bb is None or blip is None or (bb["cx"] / EMU_PER_INCH < MIN_ICON_SIZE_IN and bb["cy"] / EMU_PER_INCH < MIN_ICON_SIZE_IN):
                        continue
                    rid = blip.attrib.get(f"{{{r_ns}}}embed", "")
                    rel = rel_map.get(rid)
                    if not rel or rel["external"] or rel["resolved"] not in z_names:
                        _issue(si, sn, "BROKEN_IMAGE_REL", "error", f"第 {sn} 页图片关系失效 ({rid})")
                        continue
                    dims = get_image_size(zf.read(rel["resolved"]), Path(rel["resolved"]).suffix)
                    if not dims:
                        continue
                    dist = compute_distortion_pct(dims[0], dims[1], bb["cx"], bb["cy"], _parse_src_rect(pic))
                    c_nv = pic.find(f"./{{{p_ns}}}nvPicPr/{{{p_ns}}}cNvPr")
                    pname = (c_nv.attrib.get("name", "") if c_nv is not None else "")
                    is_bg_pic = (bb["cx"] * bb["cy"] >= 0.70 * canvas_area) and bool(BG_PIC_NAME_RE.search(pname))
                    pics.append({"part": rel["resolved"], "distortion_pct": dist})
                    if dist > DISTORTION_ERROR_PCT and not is_bg_pic:
                        _issue(si, sn, "IMAGE_STRETCHED", "error", f"第 {sn} 页图片 {Path(rel['resolved']).name} 拉伸畸变 {dist:.2f}% (> 2.0%)")
                    elif dist > DISTORTION_WARN_PCT:
                        _issue(si, sn, "IMAGE_ASPECT_DRIFT", "warning", f"第 {sn} 页图片比例偏差 {dist:.2f}%" + ("（背景图豁免阻断）" if is_bg_pic else ""))

                for gf in sp_tree.findall(f"{{{p_ns}}}graphicFrame"):
                    if (tbl := gf.find(f".//{{{a_ns}}}tbl")) is None:
                        continue
                    has_tbl = True
                    for r_el in tbl.findall(f".//{{{a_ns}}}r"):
                        t_el = r_el.find(f"{{{a_ns}}}t")
                        rtxt = (t_el.text or "").strip() if t_el is not None else ""
                        if not rtxt:
                            continue
                        if (bp := is_boilerplate_text(rtxt)):
                            bp_hits.append(bp)
                            _issue(si, sn, "BOILERPLATE_LEAK", "warning", f"第 {sn} 页表格疑似残留提示词: \"{bp}\"")
                        for fid in extract_figure_ids(rtxt):
                            ref_figs[fid].append(sn)
                        rpr = r_el.find(f"{{{a_ns}}}rPr")
                        if _resolve_run_font_pt(rpr, fallback=11.0) < MIN_FOOTER_FONT_PT:
                            _issue(si, sn, "TABLE_FONT_TOO_SMALL", "warning", f"第 {sn} 页表格字号偏小 (< 9pt)")
                        if rpr is not None and contains_cjk(rtxt) and rpr.find(f"{{{a_ns}}}ea") is None:
                            _issue(si, sn, "MISSING_EA_FONT", "warning", f"第 {sn} 页表格含中文但未绑定 <a:ea>")

            if title_pt is not None and body_pts and title_pt <= max(body_pts):
                _issue(si, sn, "HIERARCHY_BROKEN", "warning", f"第 {sn} 页字号阶梯倒挂: {title_pt:.1f}pt <= {max(body_pts):.1f}pt")
            if not is_cover:
                is_trans = ms_role in ("section", "blank") or (not has_body_txt and not has_tbl and len(pics) <= 1)
                fm_sev = "info" if is_trans else "warning"
                if has_ftr:
                    footers_seen.append((sn, ftr_txt))
                else:
                    _issue(si, sn, "MISSING_FOOTER", fm_sev, f"第 {sn} 页缺失统一页脚" + ("（过渡/纯图页）" if is_trans else ""))
                if has_num:
                    pnums_seen.append((sn, num_txt))
                else:
                    _issue(si, sn, "MISSING_PAGE_NUMBER", fm_sev, f"第 {sn} 页缺失页码" + ("（过渡/纯图页）" if is_trans else ""))

            findings.extend(si)
            slide_reports.append({
                "slide": sn, "layout_part": lp, "layout_inherited": inherited, "is_cover": is_cover,
                "title_bbox": title_bb, "title_pt": title_pt, "body_min_pt": min(body_pts) if body_pts else None,
                "has_footer": has_ftr, "footer_text": ftr_txt, "has_page_number": has_num, "page_number_text": num_txt,
                "images": pics, "boilerplate_hits": bp_hits, "issue_count": len(si), "issues": si,
            })

    for entries in title_pos.values():
        if len(entries) >= 2:
            ref_s, ref_b = entries[0]
            for sn, bb in entries[1:]:
                drift = max(abs(bb["x"] - ref_b["x"]), abs(bb["y"] - ref_b["y"]))
                if drift > TITLE_DRIFT_WARN_EMU:
                    _issue(findings, sn, "TITLE_BBOX_DRIFT", "warning", f"第 {sn} 页标题位置相对第 {ref_s} 页漂移 {drift / EMU_PER_INCH:.2f} in")
    if footers_seen:
        canon = Counter(t for _, t in footers_seen).most_common(1)[0][0]
        for sn, t in footers_seen:
            if t != canon:
                _issue(findings, sn, "FOOTER_INCONSISTENT", "warning", f"第 {sn} 页页脚 \"{t}\" 与基准 \"{canon}\" 不一致")
    seen_pn: set[str] = set()
    for sn, t in pnums_seen:
        hd = t.split("/")[0].strip()
        if hd in seen_pn:
            _issue(findings, sn, "PAGE_NUMBER_DUPLICATE", "warning", f"第 {sn} 页页码重复: {t}")
        seen_pn.add(hd)
        if hd.isdigit() and int(hd) != sn:
            _issue(findings, sn, "PAGE_NUMBER_MISMATCH", "warning", f"第 {sn} 页页码 \"{t}\" 与实际页序 {sn} 不一致")
    for fid, rslides in sorted(ref_figs.items()):
        if fid not in decl_figs:
            _issue(findings, rslides[0], "DANGLING_FIGURE_REF", "error", f"正文引用了 {fid}（页 {rslides}），但全册图注中未声明")

    font_audit = [check_font_availability(f, font_method, installed_tokens) for f in sorted(seen_fonts)]
    err_n = sum(1 for f in findings if f["severity"] == "error")
    warn_n = sum(1 for f in findings if f["severity"] == "warning")
    info_n = sum(1 for f in findings if f["severity"] == "info")
    return {
        "pptx_file": pptx_path.name, "slide_count": len(slide_reports), "content_slide_count": content_n,
        "template_hash_check": {"checked": bool(baseline), "parts_checked": len(baseline), "mismatches": hash_mismatches, "intact": not hash_mismatches},
        "all_layouts_inherited": bool(slide_reports) and all(s.get("layout_inherited", False) for s in slide_reports),
        "figure_cross_ref": {"declared": dict(sorted(decl_figs.items())), "referenced": dict(sorted(ref_figs.items())), "dangling": sorted(f for f in ref_figs if f not in decl_figs)},
        "font_audit": font_audit, "missing_fonts": [fa["family"] for fa in font_audit if fa.get("fallback_risk") == "high"],
        "summary": {"errors": err_n, "warnings": warn_n, "info": info_n, "status": "pass" if err_n == 0 else "fail"},
        "findings": findings, "slides": slide_reports,
    }


def render_deviation_markdown(report: Dict[str, Any]) -> str:
    """生成可读的 deviation_report.md 逐页偏差报告。"""
    s = report["summary"]
    lines = [
        "# 全册一致性与逐页偏差报告", "",
        f"- **文件**：`{report['pptx_file']}` | **页数/内容页**：{report['slide_count']}/{report['content_slide_count']} | **状态**：`{s['status']}` (error={s['errors']}, warn={s['warnings']}, info={s['info']})",
        f"- **母版/主题 SHA-256 完整**：`{report['template_hash_check']['intact']}` ({report['template_hash_check']['parts_checked']} parts) | **全册继承**：`{report['all_layouts_inherited']}`",
        f"- **高风险缺失字体**：{', '.join(report['missing_fonts']) or '无'} | **悬空图号**：{', '.join(report['figure_cross_ref']['dangling']) or '无'}", "",
        "## 逐页摘要", "",
        "| 页码 | 继承 | 标题pt | 正文最小pt | 页脚 | 页码标记 | 最大畸变(%) | 问题数 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for sl in report["slides"]:
        md = max((im["distortion_pct"] for im in sl.get("images", [])), default=0.0)
        lines.append(
            f"| {sl['slide']} | `{'YES' if sl.get('layout_inherited') else 'NO'}` | {sl.get('title_pt') or '-'} | "
            f"{sl.get('body_min_pt') or '-'} | {'✓' if sl.get('has_footer') else ('(cover)' if sl.get('is_cover') else '✗')} | "
            f"{sl.get('page_number_text') or ('(cover)' if sl.get('is_cover') else '✗')} | {md:.2f} | {sl.get('issue_count', 0)} |"
        )
    lines.extend(["", "## 发现明细", ""])
    if not report["findings"]:
        lines.append("- 未检测到偏差或违规项。")
    else:
        for f in report["findings"]:
            lines.append(f"- **[{f['severity'].upper()}] `{f['code']}`**（{'全册' if f['slide'] == 0 else f'第 {f['slide']} 页'}）：{f['message']}")
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="对输出 .pptx 执行全册一致性与格式量化审计")
    parser.add_argument("--pptx", required=True)
    parser.add_argument("--template")
    parser.add_argument("--manifest")
    parser.add_argument("--out-dir", required=True)
    args = parser.parse_args(argv)
    manifest = read_json(args.manifest) if args.manifest and Path(args.manifest).is_file() else None
    report = audit_deck(Path(args.pptx), Path(args.template) if args.template else None, manifest)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "deviation_report.json", report)
    (out / "deviation_report.md").write_text(render_deviation_markdown(report), encoding="utf-8")
    print(f"[audit_consistency] {report['summary']['status']}: slides={report['slide_count']}, errors={report['summary']['errors']}, warnings={report['summary']['warnings']}")
    return 0 if report["summary"]["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
