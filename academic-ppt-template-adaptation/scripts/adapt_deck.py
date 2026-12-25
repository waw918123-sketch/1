#!/usr/bin/env python3
"""真实套模与全册批量格式适配器（v3：集成 MaxRects / 多图最优网格 / WCAG 二分亮度 / 全局字号阶梯 / 匈牙利版式匹配）。"""

from __future__ import annotations

import argparse
import importlib.util
import posixpath
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from inspect_template import inspect_template  # noqa: E402
from layout_solver import (  # noqa: E402
    infer_slide_archetype,
    match_roles_to_layouts,
    optimize_contrast_color,
    rects_overlap,
    solve_global_font_ladder,
    solve_optimal_image_grid,
    solve_safe_canvas,
)
from template_common import (  # noqa: E402
    EMU_PER_INCH,
    NS,
    REL_TYPE_IMAGE,
    REL_TYPE_LAYOUT,
    REL_TYPE_NOTES,
    REL_TYPE_NOTES_MASTER,
    REL_TYPE_SLIDE,
    contains_cjk,
    discover_installed_fonts,
    extract_placeholder_meta,
    extract_text_from_pdf,
    fit_font_size_to_box,
    get_image_size,
    is_boilerplate_text,
    list_slides_in_order,
    parse_rels,
    pick_high_contrast_scheme_color,
    read_json,
    read_text_safe,
    read_xml_part,
    select_font_pair,
    sha256_bytes,
    sha256_file,
    template_parts_hashes,
    wcag_contrast,
    write_json,
    xml_escape,
)

IMG_CONTENT_TYPES = {
    "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "gif": "image/gif", "bmp": "image/bmp", "svg": "image/svg+xml",
}
_VALID_ROLES = ("cover", "section", "content", "two_content", "conclusion", "blank")


# -------------------- 内容输入加载（JSON / Markdown / 旧版 .pptx / PDF） --------------------

def _normalize_slide_dict(raw: Dict[str, Any], idx: int) -> Dict[str, Any]:
    role = str(raw.get("role") or ("cover" if idx == 1 else "content")).lower()
    if role not in _VALID_ROLES:
        role = "content"
    bullets = raw.get("bullets") or []
    if isinstance(bullets, str):
        bullets = [b.strip(" -*\t") for b in bullets.splitlines() if b.strip()]
    figs = raw.get("figures") or ([raw["figure"]] if raw.get("figure") else [])
    norm_figs = []
    for f in figs:
        if isinstance(f, str):
            norm_figs.append({"path": f, "id": "", "caption": ""})
        elif isinstance(f, dict) and f.get("path"):
            norm_figs.append({
                "path": f["path"], "id": str(f.get("id") or ""),
                "caption": str(f.get("caption") or ""), "alt": str(f.get("alt") or ""),
            })
    if norm_figs and role == "content" and raw.get("layout_hint") != "content" and bullets:
        role = "two_content"
    return {
        "index": idx, "role": role,
        "title": str(raw.get("title") or "").strip(),
        "subtitle": str(raw.get("subtitle") or "").strip(),
        "bullets": [str(b).strip() for b in bullets if str(b).strip()],
        "figures": norm_figs,
        "tables": raw.get("tables") or [],
        "notes": str(raw.get("notes") or "").strip(),
        "source_ref": str(raw.get("source_ref") or "").strip(),
        "evidence_ids": raw.get("evidence_ids") or [],
        "layout_hint": str(raw.get("layout_hint") or "").strip(),
    }


def load_content_json(path: Path) -> Dict[str, Any]:
    """加载结构化 content_mapping.json 并解析相对图像路径。"""
    data = read_json(path)
    base_dir = path.parent
    slides = []
    for i, s in enumerate(data.get("slides") or [], start=1):
        sd = _normalize_slide_dict(s, i)
        for fg in sd["figures"]:
            fp = Path(fg["path"])
            if not fp.is_absolute():
                fg["path"] = str((base_dir / fp).resolve())
        slides.append(sd)
    return {"metadata": dict(data.get("metadata") or {}), "slides": slides, "source_file": path.name}


def load_content_markdown(path: Path) -> Dict[str, Any]:
    """从 Markdown 讲稿/提纲解析幻灯片结构（--- 或 ## 分页）。"""
    text, _ = read_text_safe(path)
    base_dir = path.parent
    chunks = re.split(r"(?m)^---\s*$", text)
    if len(chunks) == 1:
        chunks = re.split(r"(?m)(?=^##\s+)", text)
    slides, meta = [], {}
    img_re = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
    src_re = re.compile(r"(?i)^\[?(?:source|来源|出处)\s*[:：]\s*(.+?)\]?$")
    for ch in chunks:
        title = subtitle = src_ref = ""
        bullets, notes, figs = [], [], []
        for ln in ch.splitlines():
            st = ln.strip()
            if not st:
                continue
            if st.startswith("# ") and not title:
                title = st[2:].strip()
                meta.setdefault("title", title)
            elif st.startswith("## ") and not title:
                title = st[3:].strip()
            elif st.startswith("### ") and not subtitle:
                subtitle = st[4:].strip()
            elif st.startswith(">"):
                notes.append(re.sub(r"(?i)^notes?\s*[:：]\s*", "", st.lstrip("> ").strip()))
            elif img_re.search(st):
                for m in img_re.finditer(st):
                    fp = Path(m.group(2).strip())
                    figs.append({"path": str((base_dir / fp).resolve() if not fp.is_absolute() else fp), "id": "", "caption": m.group(1).strip()})
            elif (sm := src_re.match(st)):
                src_ref = sm.group(1).strip()
            elif re.match(r"^(?:[-*+•]|\d+[.)、])\s+", st):
                bullets.append(re.sub(r"^(?:[-*+•]|\d+[.)、])\s+", "", st).strip())
            elif not subtitle and not slides and not bullets:
                subtitle = st
            else:
                bullets.append(st)
        if not title and not bullets and not figs:
            continue
        role = "cover" if not slides else ("two_content" if (figs and bullets) else "content")
        slides.append(_normalize_slide_dict({
            "role": role, "title": title or f"Slide {len(slides) + 1}", "subtitle": subtitle,
            "bullets": bullets, "figures": figs, "notes": "\n".join(notes), "source_ref": src_ref,
        }, len(slides) + 1))
    return {"metadata": meta, "slides": slides, "source_file": path.name}


def _iter_tree_items(sp_tree: Any, p_ns: str) -> List[Any]:
    out: List[Any] = []
    for child in sp_tree:
        if child.tag in (f"{{{p_ns}}}sp", f"{{{p_ns}}}pic", f"{{{p_ns}}}graphicFrame"):
            out.append(child)
        elif child.tag == f"{{{p_ns}}}grpSp":
            out.extend(_iter_tree_items(child, p_ns))
    return out


def _extract_table_from_frame(gf_elem: Any, a_ns: str) -> Optional[Dict[str, Any]]:
    tbl = gf_elem.find(f".//{{{a_ns}}}tbl")
    if tbl is None:
        return None
    rows_data = [
        ["".join(t.text or "" for t in tc.findall(f".//{{{a_ns}}}t")).strip() for tc in tr.findall(f"{{{a_ns}}}tc")]
        for tr in tbl.findall(f"{{{a_ns}}}tr")
    ]
    rows_data = [r for r in rows_data if any(r)]
    if not rows_data:
        return None
    return {"headers": rows_data[0], "rows": rows_data[1:]}


def extract_content_from_pptx(source_pptx: Path, extract_dir: Path) -> Dict[str, Any]:
    """从旧版草稿 .pptx 提取标题、正文、表格、嵌入图片与备注（含组合形状）。"""
    extract_dir.mkdir(parents=True, exist_ok=True)
    p_ns, a_ns, r_ns = NS["p"], NS["a"], NS["r"]
    slides, meta = [], {}
    with zipfile.ZipFile(source_pptx, "r") as zf:
        pres_root = read_xml_part(zf, "ppt/presentation.xml")
        sld_sz = pres_root.find(f"{{{p_ns}}}sldSz") if pres_root is not None else None
        canvas_w = int(sld_sz.attrib.get("cx", 0)) if sld_sz is not None else 0
        canvas_h = int(sld_sz.attrib.get("cy", 0)) if sld_sz is not None else 0
        for item in list_slides_in_order(zf):
            root = read_xml_part(zf, item["part"])
            if root is None:
                continue
            rels = {r["id"]: r for r in parse_rels(zf, item["part"])}
            sp_tree = root.find(f".//{{{p_ns}}}cSld/{{{p_ns}}}spTree")
            title = subtitle = table_caption = source_ref_txt = ""
            bullets, figs, tables, pending_caps = [], [], [], []
            pic_n = 0
            if sp_tree is not None:
                for elem in _iter_tree_items(sp_tree, p_ns):
                    if elem.tag == f"{{{p_ns}}}sp":
                        sm = extract_placeholder_meta(elem)
                        txt = sm["text"]
                        if not txt or is_boilerplate_text(txt):
                            continue
                        nlow = sm["name"].lower()
                        if sm["ph_type"] in ("ctrTitle", "title") and not title:
                            title = txt.replace("\n", " ").strip()
                        elif sm["ph_type"] == "subTitle" and not subtitle:
                            subtitle = txt.replace("\n", " ").strip()
                        elif sm["ph_type"] in ("ftr", "sldNum", "dt") or nlow in ("footer", "slidenumber"):
                            continue
                        elif nlow == "sourceref":
                            source_ref_txt = re.sub(r"(?i)^source\s*[:：]\s*", "", txt.replace("\n", " ").strip())
                        elif nlow.startswith("caption_table"):
                            table_caption = txt.replace("\n", " ").strip()
                        elif nlow.startswith("caption"):
                            pending_caps.append(txt.replace("\n", " ").strip())
                        elif not title and item["index"] == 1:
                            lines = txt.splitlines()
                            title = lines[0].strip()
                            subtitle = subtitle or " ".join(r.strip() for r in lines[1:] if r.strip())
                        else:
                            for ln in txt.splitlines():
                                cleaned = re.sub(r"^[•·\-*]\s+", "", ln.strip())
                                if cleaned and not is_boilerplate_text(cleaned):
                                    bullets.append(cleaned)
                    elif elem.tag == f"{{{p_ns}}}pic":
                        blip = elem.find(f".//{{{a_ns}}}blip")
                        rel = rels.get(blip.attrib.get(f"{{{r_ns}}}embed", "")) if blip is not None else None
                        if not rel or rel["external"] or rel["resolved"] not in zf.namelist():
                            continue
                        ext_el = elem.find(f"./{{{p_ns}}}spPr/{{{a_ns}}}xfrm/{{{a_ns}}}ext")
                        pw = int(ext_el.attrib.get("cx", 0)) if ext_el is not None else 0
                        ph = int(ext_el.attrib.get("cy", 0)) if ext_el is not None else 0
                        if pw > 0 and ph > 0:
                            if pw < int(0.55 * EMU_PER_INCH) and ph < int(0.55 * EMU_PER_INCH):
                                continue
                            if canvas_w > 0 and canvas_h > 0 and (pw * ph) >= 0.78 * (canvas_w * canvas_h):
                                continue
                        pic_n += 1
                        out_img = extract_dir / f"s{item['index']:02d}_pic{pic_n}{Path(rel['resolved']).suffix or '.png'}"
                        out_img.write_bytes(zf.read(rel["resolved"]))
                        c_nv = elem.find(f"./{{{p_ns}}}nvPicPr/{{{p_ns}}}cNvPr")
                        descr = (c_nv.attrib.get("descr") or c_nv.attrib.get("title") or "").strip() if c_nv is not None else ""
                        if re.search(r"\.(png|jpe?g|gif|bmp|webp|svg)$", descr, re.IGNORECASE):
                            descr = ""
                        figs.append({"path": str(out_img), "id": "", "caption": descr})
                    elif elem.tag == f"{{{p_ns}}}graphicFrame":
                        if (tb := _extract_table_from_frame(elem, a_ns)):
                            tables.append(tb)

            for ci, cap_txt in enumerate(pending_caps):
                if ci < len(figs) and not figs[ci].get("caption"):
                    figs[ci]["caption"] = cap_txt
            if table_caption and tables and not tables[0].get("caption"):
                tables[0]["caption"] = table_caption

            notes_text = ""
            for rel in rels.values():
                if rel["type"] == REL_TYPE_NOTES and not rel["external"]:
                    nroot = read_xml_part(zf, rel["resolved"])
                    if nroot is not None:
                        notes_text = "\n".join(
                            extract_placeholder_meta(sp)["text"]
                            for sp in nroot.findall(f".//{{{p_ns}}}sp")
                            if extract_placeholder_meta(sp)["ph_type"] == "body"
                            and extract_placeholder_meta(sp)["text"]
                            and not is_boilerplate_text(extract_placeholder_meta(sp)["text"])
                        )
                    break

            low_t = title.lower()
            role = (
                "cover" if item["index"] == 1
                else "conclusion" if any(k in low_t for k in ("conclusion", "summary", "limitation", "结论", "总结", "局限"))
                else "two_content" if (figs and bullets) else "content"
            )
            if item["index"] == 1 and title:
                meta["title"] = title
            slides.append(_normalize_slide_dict({
                "role": role, "title": title or f"Slide {item['index']}", "subtitle": subtitle,
                "bullets": bullets, "figures": figs, "tables": tables,
                "notes": notes_text, "source_ref": source_ref_txt,
            }, item["index"]))
    return {"metadata": meta, "slides": slides, "source_file": source_pptx.name}


def extract_content_from_pdf_or_txt(
    path: Path, asset_images: Optional[List[Path]] = None, max_slides: int = 12
) -> Tuple[Dict[str, Any], Optional[str]]:
    """无 JSON/MD/草稿 PPT 时，从论文 PDF 或 TXT 自动切片生成可编辑演示草稿。"""
    warn: Optional[str] = None
    chunks: List[Tuple[str, List[str], str]] = []
    if path.suffix.lower() == ".pdf":
        pages, method, warn = extract_text_from_pdf(path)
        for pg in pages[: max_slides - 1]:
            lines = [re.sub(r"\s+", " ", ln).strip() for ln in pg["text"].splitlines() if ln.strip()]
            if lines:
                chunks.append((lines[0][:72], [ln[:220] for ln in lines[1:7]] or [lines[0][:220]], f"{path.name} p.{pg['page']} ({method})"))
    else:
        text, _ = read_text_safe(path)
        paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n+", text) if p.strip()]
        step = max(1, min(4, len(paras) // max(1, min(5, len(paras))) or 1))
        for i in range(0, min(len(paras), (max_slides - 1) * step), step):
            grp = paras[i : i + step]
            chunks.append((grp[0][:68], [g[:220] for g in grp[1:]] or [grp[0][:220]], f"{path.name} section {i // step + 1}"))
    if not chunks:
        return {"metadata": {"title": path.stem}, "slides": []}, warn

    slides = [_normalize_slide_dict({
        "role": "cover", "title": chunks[0][0], "subtitle": f"Auto-extracted draft from {path.name}",
        "notes": f"自动提取自 {path.name}，建议按原论文证据逐页精修。", "source_ref": chunks[0][2],
    }, 1)]
    imgs = list(asset_images or [])
    for idx, (hd, b_lines, src_ref) in enumerate(chunks[1:], start=2):
        figs = [{"path": str(img_p), "id": f"Fig. {idx - 1}", "caption": img_p.stem}] if (img_p := (imgs.pop(0) if imgs else None)) else []
        slides.append(_normalize_slide_dict({
            "role": "two_content" if figs else "content", "title": hd, "bullets": b_lines[:5],
            "figures": figs, "notes": f"来源定位：{src_ref}", "source_ref": src_ref,
        }, idx))
    return {"metadata": {"title": chunks[0][0]}, "slides": slides, "source_file": path.name}, warn


# -------------------- 槽位规划与几何求解 --------------------

def _find_ph(layout: Dict[str, Any], want_types: Tuple[str, ...], used: set[Tuple[str, Optional[str]]]) -> Optional[Dict[str, Any]]:
    for ph in layout.get("placeholders") or []:
        key = (ph.get("ph_type", ""), ph.get("ph_idx"))
        if key not in used and ph.get("ph_type") in want_types:
            used.add(key)
            return ph
    return None


def _hits_obstacle(box: Dict[str, int], obs_list: List[Dict[str, int]]) -> bool:
    return any(rects_overlap(box, ob) for ob in obs_list)


def _split_bullets_to_fit(
    bullets: List[str], box_w_emu: int, box_h_emu: int, min_pt: float,
    line_spacing: float, space_after_pt: float, fallback_risk: bool, max_chunks: int = 6,
) -> List[List[str]]:
    chunks, cur = [], []
    for item in bullets:
        cand = cur + [item]
        fit = fit_font_size_to_box(
            cand, box_w_emu, box_h_emu, start_pt=min_pt, min_pt=min_pt,
            line_spacing=line_spacing, space_after_pt=space_after_pt, fallback_risk=fallback_risk,
        )
        if not fit["overflows"] or not cur:
            cur = cand
        else:
            chunks.append(cur)
            cur = [item]
    if cur:
        chunks.append(cur)
    if len(chunks) > max_chunks:
        tail = [x for ch in chunks[max_chunks - 1 :] for x in ch]
        return chunks[: max_chunks - 1] + [tail]
    return chunks


def _resolve_role_layout(
    slide_data: Dict[str, Any], profile: Dict[str, Any],
    role_map: Dict[str, Tuple[Dict[str, Any], bool, str]],
) -> Tuple[Dict[str, Any], bool, str, str]:
    layouts = profile.get("layouts") or []
    hint = slide_data.get("layout_hint", "")
    archetype = infer_slide_archetype(slide_data)
    if hint:
        lh = hint.lower()
        for lo in layouts:
            if lo["name"].lower() == lh or Path(lo["part"]).stem.lower() == lh:
                return lo, False, "", archetype
    lo, is_fb, msg = role_map[archetype]
    return lo, is_fb, msg, archetype


def _compute_slide_plan(
    slide_data: Dict[str, Any],
    slide_num: int,
    total_slides: int,
    profile: Dict[str, Any],
    footer_text: str,
    allow_split: bool,
    resolved_font_pack: Dict[str, Any],
    role_map: Dict[str, Tuple[Dict[str, Any], bool, str]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """用 MaxRects + 多图最优网格 + WCAG 二分亮度为单页生成精确几何与样式计划。"""
    cx, cy = int(profile["canvas"]["cx_emu"]), int(profile["canvas"]["cy_emu"])
    scale_h = max(0.75, min(1.25, (cy / EMU_PER_INCH) / 7.5))
    t_colors = (profile.get("primary_theme") or {}).get("colors") or {}
    high_risk = set(profile.get("high_risk_missing_fonts") or [])
    f_map = resolved_font_pack["fonts"]
    title_fb_risk = (f_map["major_latin"] in high_risk) or (f_map["major_ea"] in high_risk)
    body_fb_risk = (f_map["minor_latin"] in high_risk) or (f_map["minor_ea"] in high_risk)

    layout, is_fb, fb_msg, archetype = _resolve_role_layout(slide_data, profile, role_map)
    master = next((m for m in profile.get("masters", []) if m["part"] == layout["master_part"]), None)
    reserved = list((master.get("reserved_regions") if master else []) or []) + list(layout.get("reserved_regions") or [])
    obs_rects = [dict(r["bbox"]) for r in reserved if r.get("bbox") and r["bbox"].get("cx", 0) > 0 and r["bbox"].get("cy", 0) > 0]
    is_cover = slide_data["role"] == "cover"
    safe = solve_safe_canvas(cx, cy, reserved_regions=reserved, is_cover=is_cover)
    clr_map = layout.get("clr_map") or (master.get("clr_map", {}) if master else {})
    bg_hex = layout.get("bg_hex") or "#FFFFFF"

    deviations: List[Dict[str, Any]] = []
    if is_fb:
        deviations.append({"slide": slide_num, "category": "layout_fallback", "severity": "warning", "message": fb_msg})

    # 主题配色 + CIELAB/HSL 二分亮度对比度优化（保留原色相与低 ΔE）
    title_slot, title_raw_hex, _ = pick_high_contrast_scheme_color(bg_hex, t_colors, clr_map, ("dk2", "tx1", "lt1", "accent1"), 3.0)
    body_slot, body_raw_hex, _ = pick_high_contrast_scheme_color(bg_hex, t_colors, clr_map, ("tx1", "lt1", "dk2"), 4.5)
    muted_slot, muted_raw_hex, _ = pick_high_contrast_scheme_color(bg_hex, t_colors, clr_map, ("tx2", "tx1", "lt2", "lt1"), 4.5)
    accent_slot, accent_raw_hex, _ = pick_high_contrast_scheme_color(bg_hex, t_colors, clr_map, ("accent1", "accent2", "dk2", "lt1"), 3.0)

    c_title = optimize_contrast_color(title_raw_hex, bg_hex, 3.0)
    c_body = optimize_contrast_color(body_raw_hex, bg_hex, 4.5)
    c_muted = optimize_contrast_color(muted_raw_hex, bg_hex, 4.5)
    contrast_opts = []
    for tag, cr in (("title", c_title), ("body", c_body), ("muted", c_muted)):
        if cr["adjusted"]:
            contrast_opts.append({"slot": tag, **cr})
            deviations.append({
                "slide": slide_num, "category": "contrast_optimized", "severity": "info",
                "message": f"{tag} 对比度二分优化 {cr['original_hex']}->{cr['hex']} ({cr['original_contrast']}:1->{cr['contrast']}:1, ΔE={cr['delta_e']})",
            })
    table_hdr_text_hex = "#FFFFFF" if wcag_contrast("#FFFFFF", accent_raw_hex) >= wcag_contrast("#111827", accent_raw_hex) else "#111827"

    # 匹配版式真实占位符
    used: set[Tuple[str, Optional[str]]] = set()
    ph_title = _find_ph(layout, ("ctrTitle", "title"), used)
    ph_sub = _find_ph(layout, ("subTitle",), used) if slide_data["role"] in ("cover", "section") else None
    ph_body_1 = _find_ph(layout, ("body", "obj"), used)
    ph_body_2 = _find_ph(layout, ("pic", "obj", "body", "chart", "tbl"), used)
    ph_ftr = _find_ph(layout, ("ftr",), used) or next((ip for ip in layout.get("inherited_footer_slots") or [] if ip.get("ph_type") == "ftr"), None)
    ph_num = _find_ph(layout, ("sldNum",), used) or next((ip for ip in layout.get("inherited_footer_slots") or [] if ip.get("ph_type") == "sldNum"), None)

    def _ph_meta(ph: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        return {"ph_type": ph["ph_type"], "ph_idx": ph.get("ph_idx")} if ph else None

    # 标题框：优先继承未与障碍重叠的真实占位符，否则采用 MaxRects 安全版心
    if ph_title and ph_title.get("bbox") and not _hits_obstacle(ph_title["bbox"], obs_rects):
        title_box, title_ph_meta = dict(ph_title["bbox"]), _ph_meta(ph_title)
    else:
        title_box = dict(safe["title_box"])
        title_ph_meta = _ph_meta(ph_title) if (ph_title and not ph_title.get("bbox")) else None
        deviations.append({"slide": slide_num, "category": "placeholder_fallback", "severity": "info", "message": "标题区采用 MaxRects 无障碍安全版心坐标"})

    # 封面副标题
    sub_box, sub_ph_meta = None, None
    if is_cover and slide_data["subtitle"]:
        if ph_sub and ph_sub.get("bbox") and not _hits_obstacle(ph_sub["bbox"], obs_rects):
            sub_box, sub_ph_meta = dict(ph_sub["bbox"]), _ph_meta(ph_sub)
        else:
            sub_box = dict(safe["body_box"]) if is_cover else {
                "x": safe["left"], "y": title_box["y"] + title_box["cy"] + int(0.18 * EMU_PER_INCH),
                "cx": safe["content_w"], "cy": int(1.0 * EMU_PER_INCH),
            }
            sub_ph_meta = _ph_meta(ph_sub)

    # 标题字号拟合
    t_fit = fit_font_size_to_box(
        [slide_data["title"] or f"Slide {slide_num}"], title_box["cx"], title_box["cy"],
        start_pt=(36.0 if is_cover else 24.0) * scale_h, min_pt=(26.0 if is_cover else 18.0) * scale_h,
        line_spacing=1.18, space_after_pt=0.0, bold=True, fallback_risk=title_fb_risk,
    )
    if t_fit["overflows"]:
        deviations.append({"slide": slide_num, "category": "title_overflow", "severity": "warning", "message": f"标题在 {t_fit['font_pt']}pt 下仍可能溢出，建议精简"})

    bullets = list(slide_data.get("bullets") or [])
    figs = list(slide_data.get("figures") or [])
    tables = list(slide_data.get("tables") or [])
    src_ref = slide_data.get("source_ref") or ""
    source_h = int(0.28 * EMU_PER_INCH) if src_ref else 0
    caption_h = int(0.42 * EMU_PER_INCH)

    # 确定可用正文/视觉基础容器
    if ph_body_1 and ph_body_1.get("bbox") and not _hits_obstacle(ph_body_1["bbox"], obs_rects):
        full_body = dict(ph_body_1["bbox"])
    else:
        body_y = title_box["y"] + title_box["cy"] + int(0.20 * EMU_PER_INCH)
        full_body = {
            "x": safe["body_box"]["x"], "y": body_y,
            "cx": safe["body_box"]["cx"],
            "cy": max(int(1.8 * EMU_PER_INCH), safe["footer_y"] - body_y - int(0.18 * EMU_PER_INCH)),
        }
    safe_bottom = safe["footer_y"] - int(0.10 * EMU_PER_INCH) - source_h
    full_body["cy"] = max(int(1.4 * EMU_PER_INCH), min(full_body["cy"], safe_bottom - full_body["y"]))

    body_box = fig_area = body_ph_meta = fig_ph_meta = None
    if not is_cover:
        if figs and bullets:
            if (ph_body_1 and ph_body_1.get("bbox") and ph_body_2 and ph_body_2.get("bbox")
                    and not _hits_obstacle(ph_body_1["bbox"], obs_rects) and not _hits_obstacle(ph_body_2["bbox"], obs_rects)):
                body_box, body_ph_meta = dict(ph_body_1["bbox"]), _ph_meta(ph_body_1)
                fig_area, fig_ph_meta = dict(ph_body_2["bbox"]), _ph_meta(ph_body_2)
                fig_area["cy"] = max(int(1.2 * EMU_PER_INCH), min(fig_area["cy"], safe_bottom - fig_area["y"]))
            else:
                gap = int(0.32 * EMU_PER_INCH)
                left_w = int(full_body["cx"] * 0.46)
                body_box, body_ph_meta = {**full_body, "cx": left_w}, _ph_meta(ph_body_1)
                fig_area = {"x": full_body["x"] + left_w + gap, "y": full_body["y"], "cx": full_body["cx"] - left_w - gap, "cy": full_body["cy"]}
        elif figs:
            # 单图或多图无正文：独占完整安全版心以最大化渲染面积
            fig_area = dict(safe["body_box"]) if not ph_body_1 else dict(full_body)
            fig_area["cy"] = max(int(1.6 * EMU_PER_INCH), min(fig_area["cy"], safe_bottom - fig_area["y"]))
        elif bullets:
            body_box, body_ph_meta = dict(full_body), _ph_meta(ph_body_1)

        if tables and body_box:
            body_box["cy"] = max(int(1.1 * EMU_PER_INCH), int(body_box["cy"] * 0.44))

    # 正文字号拟合（锁 >= 11pt）
    body_start = min(15.0 * scale_h, max(12.0, t_fit["font_pt"] - 4.0))
    body_fit: Dict[str, Any] = {"font_pt": round(body_start, 1), "overflows": False, "action_recommendation": "none"}
    if body_box and bullets:
        body_fit = fit_font_size_to_box(
            bullets, body_box["cx"], body_box["cy"], start_pt=body_start, min_pt=11.0,
            line_spacing=1.28, space_after_pt=6.0, fallback_risk=body_fb_risk,
        )

    # 溢出自动续页（先拆分保证可读下限，再由主流程统一全局字号阶梯）
    if body_fit.get("overflows") and allow_split and len(bullets) >= 2 and body_box:
        chunks = _split_bullets_to_fit(bullets, body_box["cx"], body_box["cy"], 11.0, 1.28, 6.0, body_fb_risk)
        if len(chunks) > 1:
            all_plans, all_devs = [], []
            for ci, ch in enumerate(chunks):
                bt = slide_data["title"]
                ct = bt if (ci == 0 or "(cont." in bt or "（续" in bt) else (f"{bt} (cont.)" if len(chunks) == 2 else f"{bt} (cont. {ci + 1})")
                sub_d = dict(slide_data, title=ct, bullets=ch,
                             figures=figs if ci == 0 else [],
                             tables=tables if ci == len(chunks) - 1 else [],
                             role=slide_data["role"] if ci == 0 else "content")
                sp, sd_list = _compute_slide_plan(sub_d, slide_num + ci, total_slides + len(chunks) - 1, profile, footer_text, False, resolved_font_pack, role_map)
                all_plans.extend(sp)
                all_devs.extend(sd_list)
            all_devs.append({"slide": slide_num, "category": "overflow_split", "severity": "info", "message": f"正文超出可用版心（拒压 <10pt），自动拆分为 {len(chunks)} 页"})
            return all_plans, all_devs

    if body_fit.get("overflows"):
        deviations.append({
            "slide": slide_num, "category": "text_overflow", "severity": "warning",
            "message": f"正文在 {body_fit['font_pt']}pt 下仍溢出（需 {body_fit['required_h_pt']}pt / 可用 {body_fit['box_h_pt']}pt），建议: {body_fit['action_recommendation']}",
        })

    sub_fit = {"font_pt": round(min(19.0 * scale_h, t_fit["font_pt"] - 6.0), 1), "overflows": False}
    if sub_box and slide_data.get("subtitle"):
        sub_fit = fit_font_size_to_box([slide_data["subtitle"]], sub_box["cx"], sub_box["cy"], start_pt=sub_fit["font_pt"], min_pt=13.0, line_spacing=1.25, fallback_risk=body_fb_risk)

    # 多图最优网格枚举 + 零畸变 contain 面积最大化
    placed_figures: List[Dict[str, Any]] = []
    grid_meta: Optional[Dict[str, Any]] = None
    if fig_area and figs:
        valid_figs = []
        for fg in figs:
            fp = Path(fg["path"])
            if not fp.is_file():
                deviations.append({"slide": slide_num, "category": "missing_figure", "severity": "error", "message": f"找不到图像文件: {fp.name}"})
                continue
            dims = get_image_size(fp)
            if not dims:
                deviations.append({"slide": slide_num, "category": "unreadable_figure", "severity": "error", "message": f"无法解析图像尺寸: {fp.name}"})
                continue
            fid, cap = fg.get("id") or "", fg.get("caption") or ""
            if fid and fid.lower() not in cap.lower():
                cap = f"{fid}: {cap}".strip(": ")
            valid_figs.append({"path": str(fp), "id": fid, "caption": cap, "src_w": dims[0], "src_h": dims[1]})

        if valid_figs:
            grid = solve_optimal_image_grid(valid_figs, fig_area, caption_h_emu=caption_h)
            grid_meta = {"strategy": grid["strategy"], "fill_ratio": grid["fill_ratio"], "max_distortion_pct": grid["max_distortion_pct"], "count": len(valid_figs)}
            for i, (vf, pl) in enumerate(zip(valid_figs, grid["placements"])):
                placed_figures.append({**vf, "fit": pl["fit"], "caption_box": pl["caption_box"], "ph_meta": fig_ph_meta if i == 0 else None})

    # 页脚/页码基准（真实占位符优先，否则 MaxRects 无障碍底部条）
    ftr_box = dict(ph_ftr["bbox"]) if (ph_ftr and ph_ftr.get("bbox") and not _hits_obstacle(ph_ftr["bbox"], obs_rects)) else dict(safe["footer_box"])
    num_box = dict(ph_num["bbox"]) if (ph_num and ph_num.get("bbox") and not _hits_obstacle(ph_num["bbox"], obs_rects)) else dict(safe["num_box"])
    caption_pt = max(9.5, min(10.5, round(body_fit["font_pt"] - 1.5, 1)))
    footer_pt = min(9.5, caption_pt)
    src_box = {"x": safe["left"], "y": safe["footer_y"] - source_h - int(0.04 * EMU_PER_INCH), "cx": safe["content_w"], "cy": source_h} if (src_ref and not is_cover) else None

    # 表格与表注
    table_box = table_caption = table_caption_box = None
    if tables and not is_cover:
        tb0 = tables[0]
        tb_id, tb_cap = str(tb0.get("id") or "").strip(), str(tb0.get("caption") or "").strip()
        if tb_id and tb_id.lower() not in tb_cap.lower():
            tb_cap = f"{tb_id}: {tb_cap}".strip(": ")
        tb_x = safe["body_box"]["x"] if not body_box else min(body_box["x"], safe["body_box"]["x"])
        tb_w = body_box["cx"] if (fig_area and body_box) else safe["body_box"]["cx"]
        tb_y = (body_box["y"] + body_box["cy"] + int(0.16 * EMU_PER_INCH)) if body_box else full_body["y"]
        tb_bottom = safe["footer_y"] - int(0.12 * EMU_PER_INCH) - source_h
        if tb_cap:
            cap_sp = int(0.28 * EMU_PER_INCH)
            table_caption, table_caption_box = tb_cap, {"x": tb_x, "y": tb_y, "cx": tb_w, "cy": cap_sp}
            tb_y += cap_sp + int(0.04 * EMU_PER_INCH)
        table_box = {"x": tb_x, "y": tb_y, "cx": tb_w, "cy": max(int(1.0 * EMU_PER_INCH), tb_bottom - tb_y)}
        nrows_tb = (1 if tb0.get("headers") else 0) + len(tb0.get("rows") or [])
        if nrows_tb > 0 and nrows_tb * int(0.18 * EMU_PER_INCH) > table_box["cy"]:
            deviations.append({"slide": slide_num, "code": "table_overflow", "severity": "warning", "message": f"表格共 {nrows_tb} 行，可用高度 {table_box['cy']/EMU_PER_INCH:.2f}in，已压缩行高至下限 0.18in，可能仍偏紧。"})

    plan: Dict[str, Any] = {
        "slide_num": slide_num, "role": slide_data["role"], "archetype": archetype,
        "layout_part": layout["part"], "layout_name": layout["name"], "layout_fallback": is_fb,
        "bg_hex": bg_hex, "fonts": dict(f_map),
        "colors": {
            "title_slot": title_slot, "title_hex": c_title["hex"] if c_title["adjusted"] else None,
            "body_slot": body_slot, "body_hex": c_body["hex"] if c_body["adjusted"] else None,
            "muted_slot": muted_slot, "muted_hex": c_muted["hex"] if c_muted["adjusted"] else None,
            "accent_slot": accent_slot, "accent_hex": accent_raw_hex, "table_hdr_text_hex": table_hdr_text_hex,
        },
        "title": {"text": slide_data["title"] or f"Slide {slide_num}", "bbox": title_box, "ph_meta": title_ph_meta, "font_pt": t_fit["font_pt"], "overflows": t_fit["overflows"]},
        "subtitle": ({"text": slide_data["subtitle"], "bbox": sub_box, "ph_meta": sub_ph_meta, "font_pt": sub_fit["font_pt"]} if (sub_box and slide_data.get("subtitle")) else None),
        "body": ({"bullets": bullets, "bbox": body_box, "ph_meta": body_ph_meta, "font_pt": body_fit["font_pt"], "overflows": body_fit["overflows"]} if (body_box and bullets) else None),
        "figures": placed_figures, "grid_meta": grid_meta, "contrast_opts": contrast_opts,
        "safe_area_ratio": safe["free_area_ratio"],
        "tables": tables, "table_box": table_box, "table_caption": table_caption, "table_caption_box": table_caption_box,
        "caption_pt": caption_pt,
        "footer": {"text": footer_text, "bbox": ftr_box, "ph_meta": _ph_meta(ph_ftr), "font_pt": footer_pt},
        "slide_num_box": {"bbox": num_box, "ph_meta": _ph_meta(ph_num), "font_pt": footer_pt},
        "source_ref": {"text": src_ref, "bbox": src_box, "font_pt": 9.5} if src_box else None,
        "notes": slide_data.get("notes") or "", "evidence_ids": slide_data.get("evidence_ids") or [],
        "show_footer": not is_cover,
    }
    return [plan], deviations


# -------------------- 纯标准库 OpenXML 写入通道 --------------------

def _color_xml(slot: str, direct_hex: Optional[str]) -> str:
    if direct_hex:
        return f'<a:solidFill><a:srgbClr val="{direct_hex.lstrip("#").upper()}"/></a:solidFill>'
    return f'<a:solidFill><a:schemeClr val="{xml_escape(slot, True)}"/></a:solidFill>'


def _ph_xml(ph_meta: Optional[Dict[str, Any]]) -> str:
    if not ph_meta:
        return ""
    attrs = ([f'type="{xml_escape(ph_meta["ph_type"], True)}"'] if ph_meta.get("ph_type") else []) + (
        [f'idx="{xml_escape(str(ph_meta["ph_idx"]), True)}"'] if ph_meta.get("ph_idx") is not None else []
    )
    return f'<p:ph {" ".join(attrs)}/>'


def _sp_xml(
    sp_id: int, name: str, bbox: Dict[str, int], paragraphs: List[str],
    font_pt: float, latin: str, ea: str, color_slot: str, direct_hex: Optional[str] = None,
    bold: bool = False, align: str = "l", anchor: str = "t", bullet: bool = False,
    ph_meta: Optional[Dict[str, Any]] = None, line_spc_pct: int = 122000, space_after_pt: float = 4.0,
) -> str:
    sz, b_attr, clr, ph = int(round(font_pt * 100)), (' b="1"' if bold else ' b="0"'), _color_xml(color_slot, direct_hex), _ph_xml(ph_meta)
    bu_xml = '<a:buChar char="•"/>' if bullet else '<a:buNone/>'
    ind_xml = ' marL="228600" indent="-171450"' if bullet else ""
    sp_aft = int(round(space_after_pt * 100))
    p_elems = [
        f'<a:p><a:pPr algn="{align}"{ind_xml}><a:lnSpc><a:spcPct val="{line_spc_pct}"/></a:lnSpc>'
        f'<a:spcAft><a:spcPts val="{sp_aft}"/></a:spcAft>{bu_xml}</a:pPr>'
        f'<a:r><a:rPr lang="{"zh-CN" if contains_cjk(p) else "en-US"}" sz="{sz}"{b_attr} dirty="0">'
        f'{clr}<a:latin typeface="{xml_escape(latin, True)}"/><a:ea typeface="{xml_escape(ea, True)}"/></a:rPr>'
        f'<a:t>{xml_escape(p)}</a:t></a:r><a:endParaRPr lang="{"zh-CN" if contains_cjk(p) else "en-US"}" sz="{sz}"/></a:p>'
        for p in paragraphs
    ] or [f'<a:p><a:endParaRPr lang="zh-CN" sz="{sz}"/></a:p>']
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{sp_id}" name="{xml_escape(name, True)}"/>'
        f'<p:cNvSpPr txBox="{"0" if ph_meta else "1"}"/><p:nvPr>{ph}</p:nvPr></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{bbox["x"]}" y="{bbox["y"]}"/><a:ext cx="{bbox["cx"]}" cy="{bbox["cy"]}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom><a:noFill/></p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" lIns="91440" rIns="91440" tIns="45720" bIns="45720" anchor="{anchor}"/>'
        f'<a:lstStyle/>{"".join(p_elems)}</p:txBody></p:sp>'
    )


def _pic_xml(sp_id: int, name: str, rid: str, fit: Dict[str, Any], descr: str = "", ph_meta: Optional[Dict[str, Any]] = None) -> str:
    return (
        f'<p:pic><p:nvPicPr><p:cNvPr id="{sp_id}" name="{xml_escape(name, True)}" descr="{xml_escape(descr, True)}"/>'
        f'<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr>{_ph_xml(ph_meta)}</p:nvPr></p:nvPicPr>'
        f'<p:blipFill><a:blip r:embed="{xml_escape(rid, True)}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr><a:xfrm><a:off x="{fit["x"]}" y="{fit["y"]}"/><a:ext cx="{fit["cx"]}" cy="{fit["cy"]}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
    )


def _table_xml(
    sp_id: int, name: str, bbox: Dict[str, int], table: Dict[str, Any],
    latin: str, ea: str, accent_slot: str, body_slot: str, body_hex: Optional[str],
    hdr_text_hex: str = "#FFFFFF", font_pt: float = 11.0,
) -> str:
    headers = [str(h) for h in (table.get("headers") or [])]
    rows = [[str(c) for c in r] for r in (table.get("rows") or [])]
    ncols = max([len(headers)] + [len(r) for r in rows] + [1])
    nrows = (1 if headers else 0) + len(rows)
    if nrows == 0:
        return ""
    col_w, row_h = bbox["cx"] // ncols, max(int(0.18 * EMU_PER_INCH), bbox["cy"] // nrows)
    sz = int(round(max(10.0, min(12.5, font_pt)) * 100))

    def _cell(val: str, is_hdr: bool) -> str:
        bg = f'<a:solidFill><a:schemeClr val="{xml_escape(accent_slot, True)}"/></a:solidFill>' if is_hdr else '<a:noFill/>'
        fg = _color_xml("", hdr_text_hex) if is_hdr else _color_xml(body_slot, body_hex)
        return (
            f'<a:tc><a:txBody><a:bodyPr/><a:lstStyle/><a:p><a:pPr algn="ctr"/>'
            f'<a:r><a:rPr lang="{"zh-CN" if contains_cjk(val) else "en-US"}" sz="{sz}" b="{"1" if is_hdr else "0"}">{fg}'
            f'<a:latin typeface="{xml_escape(latin, True)}"/><a:ea typeface="{xml_escape(ea, True)}"/></a:rPr>'
            f'<a:t>{xml_escape(val)}</a:t></a:r></a:p></a:txBody>'
            f'<a:tcPr marL="63500" marR="63500" marT="31750" marB="31750">{bg}</a:tcPr></a:tc>'
        )

    tr_xmls = ([f'<a:tr h="{row_h}">{"".join(_cell(v, True) for v in headers + [""] * (ncols - len(headers)))}</a:tr>'] if headers else []) + [
        f'<a:tr h="{row_h}">{"".join(_cell(v, False) for v in r + [""] * (ncols - len(r)))}</a:tr>' for r in rows
    ]
    return (
        f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{sp_id}" name="{xml_escape(name, True)}"/>'
        f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{bbox["x"]}" y="{bbox["y"]}"/><a:ext cx="{bbox["cx"]}" cy="{row_h * nrows}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{"".join(f"<a:gridCol w=\"{col_w}\"/>" for _ in range(ncols))}</a:tblGrid>'
        f'{"".join(tr_xmls)}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>'
    )


def _build_slide_xml(plan: Dict[str, Any], img_rids: List[str], slide_idx: int, total_slides: int) -> str:
    shapes: List[str] = []
    sp_id, fonts, colors, is_cov = 2, plan["fonts"], plan["colors"], plan["role"] == "cover"
    t = plan["title"]
    shapes.append(_sp_xml(
        sp_id, "Title", t["bbox"], [t["text"]], t["font_pt"], fonts["major_latin"], fonts["major_ea"],
        colors["title_slot"], colors["title_hex"], bold=True, align="ctr" if is_cov else "l",
        anchor="ctr" if is_cov else "b", ph_meta=t["ph_meta"], line_spc_pct=115000, space_after_pt=0.0,
    ))
    sp_id += 1
    if (sub := plan.get("subtitle")):
        shapes.append(_sp_xml(
            sp_id, "Subtitle", sub["bbox"], [sub["text"]], sub["font_pt"], fonts["minor_latin"], fonts["minor_ea"],
            colors["muted_slot"], colors["muted_hex"], align="ctr" if is_cov else "l", ph_meta=sub["ph_meta"], line_spc_pct=120000,
        ))
        sp_id += 1
    if (bd := plan.get("body")):
        shapes.append(_sp_xml(
            sp_id, "Body", bd["bbox"], bd["bullets"], bd["font_pt"], fonts["minor_latin"], fonts["minor_ea"],
            colors["body_slot"], colors["body_hex"], bullet=True, ph_meta=bd["ph_meta"], line_spc_pct=126000, space_after_pt=6.0,
        ))
        sp_id += 1
    for fg, rid in zip(plan.get("figures") or [], img_rids):
        shapes.append(_pic_xml(sp_id, f"Figure_{fg.get('id') or sp_id}", rid, fg["fit"], fg.get("caption") or "", fg.get("ph_meta")))
        sp_id += 1
        if fg.get("caption") and fg.get("caption_box"):
            shapes.append(_sp_xml(
                sp_id, f"Caption_{fg.get('id') or sp_id}", fg["caption_box"], [fg["caption"]], plan["caption_pt"],
                fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["muted_hex"],
                align="ctr", line_spc_pct=115000, space_after_pt=0.0,
            ))
            sp_id += 1
    if plan.get("tables") and plan.get("table_box"):
        if plan.get("table_caption") and plan.get("table_caption_box"):
            shapes.append(_sp_xml(
                sp_id, "Caption_Table", plan["table_caption_box"], [plan["table_caption"]], plan["caption_pt"],
                fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["muted_hex"],
                bold=True, anchor="b", line_spc_pct=110000, space_after_pt=0.0,
            ))
            sp_id += 1
        tb_pt = max(10.0, (plan["body"]["font_pt"] if plan.get("body") else 12.0) - 1.5)
        shapes.append(_table_xml(
            sp_id, "DataTable", plan["table_box"], plan["tables"][0], fonts["minor_latin"], fonts["minor_ea"],
            colors["accent_slot"], colors["body_slot"], colors["body_hex"], colors.get("table_hdr_text_hex", "#FFFFFF"), tb_pt,
        ))
        sp_id += 1
    if (sr := plan.get("source_ref")):
        shapes.append(_sp_xml(
            sp_id, "SourceRef", sr["bbox"], [f"Source: {sr['text']}"], sr["font_pt"],
            fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["muted_hex"],
            anchor="b", line_spc_pct=105000, space_after_pt=0.0,
        ))
        sp_id += 1
    if plan.get("show_footer"):
        ftr, nb = plan["footer"], plan["slide_num_box"]
        if ftr.get("text"):
            shapes.append(_sp_xml(
                sp_id, "Footer", ftr["bbox"], [ftr["text"]], ftr["font_pt"], fonts["minor_latin"], fonts["minor_ea"],
                colors["muted_slot"], colors["muted_hex"], anchor="ctr", ph_meta=ftr["ph_meta"], line_spc_pct=100000, space_after_pt=0.0,
            ))
            sp_id += 1
        shapes.append(_sp_xml(
            sp_id, "SlideNumber", nb["bbox"], [f"{slide_idx} / {total_slides}"], nb["font_pt"], fonts["minor_latin"], fonts["minor_ea"],
            colors["muted_slot"], colors["muted_hex"], align="r", anchor="ctr", ph_meta=nb["ph_meta"], line_spc_pct=100000, space_after_pt=0.0,
        ))
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sld xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}" showMasterSp="1"><p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'{"".join(shapes)}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'
    )


def _build_notes_xml(notes_text: str, slide_num: int, latin: str, ea: str) -> str:
    paras = [ln.strip() for ln in (notes_text or "").splitlines() if ln.strip()] or [""]
    p_xml = "".join(
        f'<a:p><a:r><a:rPr lang="{"zh-CN" if contains_cjk(ln) else "en-US"}" sz="1200">'
        f'<a:latin typeface="{xml_escape(latin, True)}"/><a:ea typeface="{xml_escape(ea, True)}"/></a:rPr>'
        f'<a:t>{xml_escape(ln)}</a:t></a:r></a:p>'
        for ln in paras
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:notes xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}"><p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder"/><p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/>{p_xml}</p:txBody></p:sp>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number"/><p:cNvSpPr/><p:nvPr><p:ph type="sldNum" idx="10"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="en-US"/><a:t>{slide_num}</a:t></a:r></a:p></p:txBody></p:sp>'
        '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:notes>'
    )


def _rel_path(from_part: str, to_part: str) -> str:
    return posixpath.relpath(to_part, posixpath.dirname(from_part))


def _write_deck_openxml(template_path: Path, out_pptx: Path, plans: List[Dict[str, Any]], profile: Dict[str, Any]) -> None:
    """纯标准库 OpenXML 套模写入器：母版/版式/主题原字节零改动。"""
    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    notes_master = profile.get("notes_master_part")
    with zipfile.ZipFile(template_path, "r") as zin:
        drop_parts: set[str] = set()
        drop_rids: set[str] = set()
        for osld in list_slides_in_order(zin):
            if osld["rid"]:
                drop_rids.add(osld["rid"])
            if osld["part"]:
                drop_parts.update({osld["part"], f"ppt/slides/_rels/{Path(osld['part']).name}.rels"})
                for rel in parse_rels(zin, osld["part"]):
                    if rel["type"] == REL_TYPE_NOTES and not rel["external"]:
                        drop_parts.update({rel["resolved"], f"ppt/notesSlides/_rels/{Path(rel['resolved']).name}.rels"})

        used_rids = {r["id"] for r in parse_rels(zin, "ppt/presentation.xml") if r["id"] not in drop_rids}
        rid_seq = 1
        existing_media = {n for n in zin.namelist() if n.startswith("ppt/media/")}
        media_cache: Dict[str, str] = {}
        new_media: Dict[str, bytes] = {}
        new_exts: set[str] = set()
        m_seq = 1

        def _alloc_rid() -> str:
            nonlocal rid_seq
            while f"rId{rid_seq}" in used_rids:
                rid_seq += 1
            used_rids.add(f"rId{rid_seq}")
            return f"rId{rid_seq}"

        def _reg_img(path_str: str) -> str:
            nonlocal m_seq
            p = Path(path_str)
            data = p.read_bytes()
            dig = sha256_bytes(data)
            if dig in media_cache:
                return media_cache[dig]
            ext = p.suffix.lower().lstrip(".")
            ext = ext if ext in IMG_CONTENT_TYPES else "png"
            while f"ppt/media/adapted_img_{m_seq}.{ext}" in existing_media or f"ppt/media/adapted_img_{m_seq}.{ext}" in new_media:
                m_seq += 1
            pn = f"ppt/media/adapted_img_{m_seq}.{ext}"
            m_seq += 1
            media_cache[dig] = pn
            new_media[pn] = data
            new_exts.add(ext)
            return pn

        new_files: Dict[str, bytes] = {}
        pres_rel_tags, sld_id_tags, ct_overrides = [], [], []
        total = len(plans)
        for idx, plan in enumerate(plans, start=1):
            spart, srels = f"ppt/slides/slide{idx}.xml", f"ppt/slides/_rels/slide{idx}.xml.rels"
            prid = _alloc_rid()
            pres_rel_tags.append(f'<Relationship Id="{prid}" Type="{REL_TYPE_SLIDE}" Target="slides/slide{idx}.xml"/>')
            sld_id_tags.append(f'<p:sldId id="{255 + idx}" r:id="{prid}"/>')
            ct_overrides.append(f'<Override PartName="/{spart}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>')

            rel_entries = [f'<Relationship Id="rId1" Type="{REL_TYPE_LAYOUT}" Target="{xml_escape(_rel_path(spart, plan["layout_part"]), True)}"/>']
            lrid, img_rids = 2, []
            for fg in plan.get("figures") or []:
                mpart, irid = _reg_img(fg["path"]), f"rId{lrid}"
                lrid += 1
                img_rids.append(irid)
                rel_entries.append(f'<Relationship Id="{irid}" Type="{REL_TYPE_IMAGE}" Target="{xml_escape(_rel_path(spart, mpart), True)}"/>')

            if plan.get("notes"):
                npart, nrels_p, nrid = f"ppt/notesSlides/notesSlide{idx}.xml", f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels", f"rId{lrid}"
                rel_entries.append(f'<Relationship Id="{nrid}" Type="{REL_TYPE_NOTES}" Target="{xml_escape(_rel_path(spart, npart), True)}"/>')
                n_rels = [f'<Relationship Id="rId1" Type="{REL_TYPE_SLIDE}" Target="{xml_escape(_rel_path(npart, spart), True)}"/>']
                if notes_master and notes_master in zin.namelist():
                    n_rels.append(f'<Relationship Id="rId2" Type="{REL_TYPE_NOTES_MASTER}" Target="{xml_escape(_rel_path(npart, notes_master), True)}"/>')
                new_files[npart] = _build_notes_xml(plan["notes"], idx, plan["fonts"]["minor_latin"], plan["fonts"]["minor_ea"]).encode("utf-8")
                new_files[nrels_p] = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{NS["rel"]}">{"".join(n_rels)}</Relationships>'.encode("utf-8")
                ct_overrides.append(f'<Override PartName="/{npart}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>')

            new_files[spart] = _build_slide_xml(plan, img_rids, idx, total).encode("utf-8")
            new_files[srels] = f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{NS["rel"]}">{"".join(rel_entries)}</Relationships>'.encode("utf-8")

        pres_xml = zin.read("ppt/presentation.xml").decode("utf-8")
        new_lst = f'<p:sldIdLst>{"".join(sld_id_tags)}</p:sldIdLst>'
        if re.search(r"<p:sldIdLst\b[^>]*>.*?</p:sldIdLst>", pres_xml, flags=re.S):
            pres_xml = re.sub(r"<p:sldIdLst\b[^>]*>.*?</p:sldIdLst>", new_lst, pres_xml, count=1, flags=re.S)
        elif re.search(r"<p:sldIdLst\s*/>", pres_xml):
            pres_xml = re.sub(r"<p:sldIdLst\s*/>", new_lst, pres_xml, count=1)
        elif "</p:sldMasterIdLst>" in pres_xml:
            pres_xml = pres_xml.replace("</p:sldMasterIdLst>", "</p:sldMasterIdLst>" + new_lst, 1)
        else:
            pres_xml = pres_xml.replace("</p:presentation>", new_lst + "</p:presentation>", 1)

        pres_rels_xml = zin.read("ppt/_rels/presentation.xml.rels").decode("utf-8")
        for rid in drop_rids:
            pres_rels_xml = re.sub(rf'<Relationship\b[^>]*\bId="{re.escape(rid)}"[^>]*(?:/>|>\s*</Relationship>)\s*', "", pres_rels_xml, flags=re.S)
        pres_rels_xml = pres_rels_xml.replace("</Relationships>", "".join(pres_rel_tags) + "</Relationships>", 1)

        ct_xml = zin.read("[Content_Types].xml").decode("utf-8")
        for dp in drop_parts:
            if dp.endswith(".xml") and "/_rels/" not in dp:
                ct_xml = re.sub(rf'<Override\b[^>]*\bPartName="/{re.escape(dp)}"[^>]*(?:/>|>\s*</Override>)\s*', "", ct_xml, flags=re.I | re.S)
        existing_exts = {m.group(1).lower() for m in re.finditer(r'<Default\b[^>]*\bExtension="([^"]+)"', ct_xml, flags=re.I)}
        new_defs = [f'<Default Extension="{e}" ContentType="{IMG_CONTENT_TYPES[e]}"/>' for e in sorted(new_exts) if e not in existing_exts]
        ct_xml = ct_xml.replace("</Types>", "".join(new_defs) + "".join(ct_overrides) + "</Types>", 1)

        with zipfile.ZipFile(out_pptx, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                nm = info.filename
                if nm in drop_parts or nm in new_files or nm in new_media:
                    continue
                if nm == "ppt/presentation.xml":
                    zout.writestr(info, pres_xml.encode("utf-8"))
                elif nm == "ppt/_rels/presentation.xml.rels":
                    zout.writestr(info, pres_rels_xml.encode("utf-8"))
                elif nm == "[Content_Types].xml":
                    zout.writestr(info, ct_xml.encode("utf-8"))
                else:
                    zout.writestr(info, zin.read(nm))
            for nm, data in sorted(new_media.items()):
                zout.writestr(nm, data)
            for nm, data in sorted(new_files.items()):
                zout.writestr(nm, data)


# -------------------- 可选 python-pptx 写入通道 --------------------

def _restore_untouched_template_parts(template_path: Path, out_pptx: Path) -> List[str]:
    """确保 python-pptx 保存后母版/版式/主题原字节零漂移。"""
    tpl_parts: Dict[str, bytes] = {}
    with zipfile.ZipFile(template_path, "r") as zt:
        for nm in zt.namelist():
            if (nm.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/theme/"))
                    and nm.endswith(".xml") and "/_rels/" not in nm):
                tpl_parts[nm] = zt.read(nm)
    with zipfile.ZipFile(out_pptx, "r") as zo:
        restored = [nm for nm, orig in tpl_parts.items() if nm in zo.namelist() and sha256_bytes(zo.read(nm)) != sha256_bytes(orig)]
    if not restored:
        return []
    tmp_out = out_pptx.with_suffix(".tmp_restore.pptx")
    with zipfile.ZipFile(out_pptx, "r") as zin, zipfile.ZipFile(tmp_out, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            zout.writestr(info, tpl_parts[info.filename] if info.filename in restored else zin.read(info.filename))
    tmp_out.replace(out_pptx)
    return restored


def _write_deck_python_pptx(template_path: Path, out_pptx: Path, plans: List[Dict[str, Any]]) -> List[str]:
    """使用 python-pptx 在原始模板上真实继承版式写入（严格 OOXML 顺序、原生表格、清理残留空占位符）。"""
    from pptx import Presentation  # type: ignore
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore
    from pptx.oxml.ns import qn  # type: ignore
    from pptx.oxml.xmlchemy import OxmlElement  # type: ignore
    from pptx.util import Emu, Pt  # type: ignore

    prs = Presentation(str(template_path))
    sld_id_lst = prs.slides._sldIdLst
    for sld_id in list(sld_id_lst):
        rid = sld_id.get(qn("r:id"))
        if rid:
            try:
                prs.part.drop_rel(rid)
            except Exception:
                pass
        sld_id_lst.remove(sld_id)

    layout_map = {str(lo.part.partname).lstrip("/"): lo for lo in prs.slide_layouts}
    after_fill = {qn(t) for t in ("a:effectLst", "a:effectDag", "a:highlight", "a:uLnTx", "a:uLn", "a:uFillTx", "a:uFill", "a:latin", "a:ea", "a:cs", "a:sym", "a:hlinkClick", "a:hlinkMouseOver", "a:rtl", "a:extLst")}
    after_latin = {qn(t) for t in ("a:cs", "a:sym", "a:hlinkClick", "a:hlinkMouseOver", "a:rtl", "a:extLst")}
    fill_tags = {qn(t) for t in ("a:noFill", "a:solidFill", "a:gradFill", "a:blipFill", "a:pattFill", "a:grpFill")}

    def _style_run(run: Any, font_pt: float, latin: str, ea: str, slot: str, direct_hex: Optional[str], bold: bool, txt: str = "") -> None:
        run.font.size, run.font.bold = Pt(font_pt), bold
        rPr = run._r.get_or_add_rPr()
        rPr.set("lang", "zh-CN" if contains_cjk(txt or run.text or "") else "en-US")
        rPr.set("dirty", "0")
        for ch in list(rPr):
            if ch.tag in fill_tags or ch.tag in (qn("a:latin"), qn("a:ea")):
                rPr.remove(ch)
        sf = OxmlElement("a:solidFill")
        if direct_hex:
            c_el = OxmlElement("a:srgbClr")
            c_el.set("val", direct_hex.lstrip("#").upper())
        else:
            c_el = OxmlElement("a:schemeClr")
            c_el.set("val", slot)
        sf.append(c_el)
        ln_el = rPr.find(qn("a:ln"))
        if ln_el is not None:
            rPr.insert(list(rPr).index(ln_el) + 1, sf)
        else:
            ins = next((i for i, ch in enumerate(list(rPr)) if ch.tag in after_fill), len(list(rPr)))
            rPr.insert(ins, sf)
        le, ee = OxmlElement("a:latin"), OxmlElement("a:ea")
        le.set("typeface", latin)
        ee.set("typeface", ea)
        pos = next((i for i, ch in enumerate(list(rPr)) if ch.tag in after_latin), len(list(rPr)))
        rPr.insert(pos, le)
        rPr.insert(pos + 1, ee)

    def _fill_box(shp: Any, name: str, paras: List[str], font_pt: float, latin: str, ea: str, slot: str,
                  direct_hex: Optional[str], bold: bool, align: Any, anchor: Any,
                  line_spc: int = 122000, space_after: float = 0.0, bullet: bool = False,
                  ins: Tuple[int, int, int, int] = (91440, 91440, 45720, 45720)) -> None:
        shp.name = name
        tf = shp.text_frame
        tf.clear()
        tf.word_wrap, tf.vertical_anchor = True, anchor
        tf.margin_left, tf.margin_right, tf.margin_top, tf.margin_bottom = (Emu(v) for v in ins)
        for pi, line in enumerate(paras):
            p = tf.paragraphs[0] if pi == 0 else tf.add_paragraph()
            p.alignment = align
            pPr = p._p.get_or_add_pPr()
            for tg in ("a:lnSpc", "a:spcAft", "a:buNone", "a:buChar", "a:buAutoNum"):
                if (old := pPr.find(qn(tg))) is not None:
                    pPr.remove(old)
            ls, sp = OxmlElement("a:lnSpc"), OxmlElement("a:spcPct")
            sp.set("val", str(line_spc))
            ls.append(sp)
            pPr.append(ls)
            sa, pts = OxmlElement("a:spcAft"), OxmlElement("a:spcPts")
            pts.set("val", str(int(round(space_after * 100))))
            sa.append(pts)
            pPr.append(sa)
            if bullet:
                pPr.set("marL", "228600")
                pPr.set("indent", "-171450")
                bu = OxmlElement("a:buChar")
                bu.set("char", "•")
                pPr.append(bu)
            else:
                pPr.append(OxmlElement("a:buNone"))
            r = p.add_run()
            r.text = line
            _style_run(r, font_pt, latin, ea, slot, direct_hex, bold, line)

    total = len(plans)
    for idx, plan in enumerate(plans, start=1):
        slide = prs.slides.add_slide(layout_map.get(plan["layout_part"]) or prs.slide_layouts[0])
        fonts, colors, is_cov = plan["fonts"], plan["colors"], plan["role"] == "cover"
        claimed: set[int] = set()

        def _slot_or_box(ph_meta: Optional[Dict[str, Any]], bb: Dict[str, int]) -> Any:
            if ph_meta:
                w_idx = str(ph_meta["ph_idx"]) if ph_meta.get("ph_idx") is not None else None
                pt = str(ph_meta.get("ph_type") or "")
                aliases = {"ctrTitle", "title"} if pt in ("ctrTitle", "title") else ({"body", "obj"} if pt in ("body", "obj") else ({pt} if pt else set()))
                match = None
                if w_idx is not None:
                    for shp in slide.placeholders:
                        if shp.shape_id not in claimed and str(shp.placeholder_format.idx) == w_idx:
                            match = shp
                            break
                if match is None and aliases:
                    for shp in slide.placeholders:
                        if shp.shape_id in claimed:
                            continue
                        ph_el = shp._element.find(f".//{qn('p:nvPr')}/{qn('p:ph')}")
                        if ph_el is not None and (ph_el.attrib.get("type", "") or "body") in aliases:
                            match = shp
                            break
                if match is not None:
                    claimed.add(match.shape_id)
                    match.left, match.top, match.width, match.height = Emu(bb["x"]), Emu(bb["y"]), Emu(bb["cx"]), Emu(bb["cy"])
                    return match
            shp = slide.shapes.add_textbox(Emu(bb["x"]), Emu(bb["y"]), Emu(bb["cx"]), Emu(bb["cy"]))
            claimed.add(shp.shape_id)
            return shp

        t = plan["title"]
        _fill_box(_slot_or_box(t["ph_meta"], t["bbox"]), "Title", [t["text"]], t["font_pt"], fonts["major_latin"], fonts["major_ea"],
                  colors["title_slot"], colors["title_hex"], True, PP_ALIGN.CENTER if is_cov else PP_ALIGN.LEFT,
                  MSO_ANCHOR.MIDDLE if is_cov else MSO_ANCHOR.BOTTOM, 115000, 0.0)
        if (sub := plan.get("subtitle")):
            _fill_box(_slot_or_box(sub["ph_meta"], sub["bbox"]), "Subtitle", [sub["text"]], sub["font_pt"], fonts["minor_latin"], fonts["minor_ea"],
                      colors["muted_slot"], colors["muted_hex"], False, PP_ALIGN.CENTER if is_cov else PP_ALIGN.LEFT, MSO_ANCHOR.TOP, 120000, 4.0)
        if (bd := plan.get("body")):
            _fill_box(_slot_or_box(bd["ph_meta"], bd["bbox"]), "Body", bd["bullets"], bd["font_pt"], fonts["minor_latin"], fonts["minor_ea"],
                      colors["body_slot"], colors["body_hex"], False, PP_ALIGN.LEFT, MSO_ANCHOR.TOP, 126000, 6.0, bullet=True)
        for fg in plan.get("figures") or []:
            fit = fg["fit"]
            pic = slide.shapes.add_picture(fg["path"], Emu(fit["x"]), Emu(fit["y"]), width=Emu(fit["cx"]), height=Emu(fit["cy"]))
            pic.name = f"Figure_{fg.get('id') or idx}"
            if (c_nv := pic._element.find(f"./{qn('p:nvPicPr')}/{qn('p:cNvPr')}")) is not None and fg.get("caption"):
                c_nv.set("descr", fg["caption"])
            if (c_nvp := pic._element.find(f"./{qn('p:nvPicPr')}/{qn('p:cNvPicPr')}")) is not None and c_nvp.find(qn("a:picLocks")) is None:
                lk = OxmlElement("a:picLocks")
                lk.set("noChangeAspect", "1")
                c_nvp.append(lk)
            claimed.add(pic.shape_id)
            if fg.get("caption") and fg.get("caption_box"):
                _fill_box(_slot_or_box(None, fg["caption_box"]), f"Caption_{fg.get('id') or idx}", [fg["caption"]], plan["caption_pt"],
                          fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["muted_hex"], False,
                          PP_ALIGN.CENTER, MSO_ANCHOR.TOP, 115000, 0.0, ins=(45720, 45720, 22860, 22860))
        if plan.get("tables") and plan.get("table_box"):
            if plan.get("table_caption") and plan.get("table_caption_box"):
                _fill_box(_slot_or_box(None, plan["table_caption_box"]), "Caption_Table", [plan["table_caption"]], plan["caption_pt"],
                          fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["muted_hex"], True,
                          PP_ALIGN.LEFT, MSO_ANCHOR.BOTTOM, 110000, 0.0, ins=(45720, 45720, 0, 22860))
            tb_d = plan["tables"][0]
            headers = [str(h) for h in (tb_d.get("headers") or [])]
            rows = [[str(c) for c in r] for r in (tb_d.get("rows") or [])]
            ncols = max([len(headers)] + [len(r) for r in rows] + [1])
            nrows = (1 if headers else 0) + len(rows)
            if nrows > 0:
                tbb = plan["table_box"]
                row_h = max(int(0.18 * EMU_PER_INCH), tbb["cy"] // nrows)
                gf = slide.shapes.add_table(nrows, ncols, Emu(tbb["x"]), Emu(tbb["y"]), Emu(tbb["cx"]), Emu(row_h * nrows))
                gf.name = "DataTable"
                tbl = gf.table
                tb_pt = max(10.0, min(12.5, (plan["body"]["font_pt"] if plan.get("body") else 12.0) - 1.5))
                hx = colors.get("accent_hex", "#134074").lstrip("#").upper()
                hdr_rgb = RGBColor(int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
                for ri, rvals in enumerate(([headers] if headers else []) + rows):
                    is_hdr = bool(headers) and ri == 0
                    tbl.rows[ri].height = Emu(row_h)
                    for ci in range(ncols):
                        val = rvals[ci] if ci < len(rvals) else ""
                        cell = tbl.cell(ri, ci)
                        cell.margin_left = cell.margin_right = Emu(63500)
                        cell.margin_top = cell.margin_bottom = Emu(31750)
                        if is_hdr:
                            cell.fill.solid()
                            cell.fill.fore_color.rgb = hdr_rgb
                        else:
                            cell.fill.background()
                        ctf = cell.text_frame
                        ctf.clear()
                        ctf.word_wrap = True
                        cp = ctf.paragraphs[0]
                        cp.alignment = PP_ALIGN.CENTER
                        cr = cp.add_run()
                        cr.text = val
                        _style_run(cr, tb_pt, fonts["minor_latin"], fonts["minor_ea"], colors["body_slot"],
                                   colors.get("table_hdr_text_hex", "#FFFFFF") if is_hdr else colors["body_hex"], is_hdr, val)
        if (sr := plan.get("source_ref")):
            _fill_box(_slot_or_box(None, sr["bbox"]), "SourceRef", [f"Source: {sr['text']}"], sr["font_pt"], fonts["minor_latin"],
                      fonts["minor_ea"], colors["muted_slot"], colors["muted_hex"], False, PP_ALIGN.LEFT, MSO_ANCHOR.BOTTOM, 105000, 0.0, ins=(45720, 45720, 0, 0))
        if plan.get("show_footer"):
            ftr, nb = plan["footer"], plan["slide_num_box"]
            if ftr.get("text"):
                _fill_box(_slot_or_box(ftr["ph_meta"], ftr["bbox"]), "Footer", [ftr["text"]], ftr["font_pt"], fonts["minor_latin"],
                          fonts["minor_ea"], colors["muted_slot"], colors["muted_hex"], False, PP_ALIGN.LEFT, MSO_ANCHOR.MIDDLE, 100000, 0.0, ins=(45720, 45720, 0, 0))
            _fill_box(_slot_or_box(nb["ph_meta"], nb["bbox"]), "SlideNumber", [f"{idx} / {total}"], nb["font_pt"], fonts["minor_latin"],
                      fonts["minor_ea"], colors["muted_slot"], colors["muted_hex"], False, PP_ALIGN.RIGHT, MSO_ANCHOR.MIDDLE, 100000, 0.0, ins=(45720, 45720, 0, 0))

        # 仅删除当前 slide.xml 未认领的空占位符，绝不修改 slideLayout
        sp_tree = slide.shapes._spTree
        for shp in list(slide.placeholders):
            if shp.shape_id not in claimed:
                try:
                    sp_tree.remove(shp._element)
                except ValueError:
                    pass
        if plan.get("notes"):
            try:
                slide.notes_slide.notes_text_frame.text = plan["notes"]
            except Exception:
                pass

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_pptx))
    return _restore_untouched_template_parts(template_path, out_pptx)


# -------------------- 主流程 --------------------

def adapt_deck(
    template_path: Path,
    content_data: Dict[str, Any],
    out_pptx: Path,
    profile: Optional[Dict[str, Any]] = None,
    engine: str = "auto",
    allow_split: bool = True,
    case_json_path: Optional[Path] = None,
    source_paths: Optional[List[Path]] = None,
) -> Dict[str, Any]:
    """执行真实套模（两遍式：版式匈牙利匹配 + 几何求解拆分 → 全局字号阶梯统一）并生成 manifest。"""
    if profile is None:
        profile = inspect_template(template_path)
    tpl_sha_before = sha256_file(template_path)
    meta = content_data.get("metadata") or {}
    footer_text = str(meta.get("footer_text") or meta.get("title") or "Academic Presentation").strip()
    slides_raw = content_data.get("slides") or []
    if not slides_raw:
        raise ValueError("输入内容不含任何幻灯片页")

    theme_fonts = (profile.get("primary_theme") or {}).get("fonts") or {"major": {}, "minor": {}}
    font_method, font_tokens = discover_installed_fonts()
    resolved_font_pack = select_font_pair(theme_fonts, method=font_method, installed_tokens=font_tokens, substitute_missing=True)

    # Pass 0: 全册角色 -> 模板版式 匈牙利最优二分匹配
    archetypes = [infer_slide_archetype(sd) for sd in slides_raw]
    role_map = match_roles_to_layouts(archetypes, profile.get("layouts") or [])

    plans: List[Dict[str, Any]] = []
    all_devs: List[Dict[str, Any]] = [
        {"slide": 0, "category": "font_substitution", "severity": "info" if s["reason"] == "template_empty" else "warning",
         "message": f"字体槽位 {s['slot']}: {s['from']} -> {s['to']} ({s['reason']})"}
        for s in resolved_font_pack.get("substitutions") or []
    ]

    # Pass 1: 单页 MaxRects + 多图最优网格 + WCAG 二分亮度 + 溢出拆分
    cur_num = 1
    for sd in slides_raw:
        sub_plans, sub_devs = _compute_slide_plan(sd, cur_num, len(slides_raw), profile, footer_text, allow_split, resolved_font_pack, role_map)
        plans.extend(sub_plans)
        all_devs.extend(sub_devs)
        cur_num += len(sub_plans)
    for i, p in enumerate(plans, start=1):
        p["slide_num"] = i

    # Pass 2: 全册全局字号阶梯一致性统一化（>= 11pt，标准差降至 0）
    font_ladder = solve_global_font_ladder(plans, min_body_pt=11.0, max_body_pt=15.0)

    has_pptx = importlib.util.find_spec("pptx") is not None
    chosen = ("python-pptx" if has_pptx else "openxml") if engine == "auto" else engine
    if chosen == "python-pptx" and not has_pptx:
        raise RuntimeError("请求 --engine python-pptx，但环境未安装 python-pptx")

    restored_parts: List[str] = []
    if chosen == "python-pptx":
        try:
            restored_parts = _write_deck_python_pptx(template_path, out_pptx, plans)
            if restored_parts:
                all_devs.append({"slide": 0, "category": "template_bytes_restored", "severity": "info",
                                 "message": f"已按原字节还原 {len(restored_parts)} 个未改动的母版/版式/主题 XML"})
        except Exception as exc:
            if engine != "auto":
                raise
            all_devs.append({"slide": 0, "category": "engine_fallback", "severity": "warning", "message": f"python-pptx 异常（{exc}），回退 OpenXML"})
            chosen = "openxml"
            _write_deck_openxml(template_path, out_pptx, plans, profile)
    else:
        _write_deck_openxml(template_path, out_pptx, plans, profile)

    input_hashes: Dict[str, str] = {template_path.name: tpl_sha_before}
    for sp in ([case_json_path] if case_json_path else []) + list(source_paths or []):
        if sp and sp.is_file() and sp.name not in input_hashes:
            input_hashes[sp.name] = sha256_file(sp)

    return {
        "engine_used": chosen,
        "template_file": template_path.name,
        "template_sha256": tpl_sha_before,
        "template_part_hashes": profile.get("part_hashes") or template_parts_hashes(template_path),
        "input_hashes": input_hashes,
        "output_pptx": out_pptx.name,
        "output_pptx_sha256": sha256_file(out_pptx),
        "footer_text": footer_text,
        "slide_count": len(plans),
        "allow_split": allow_split,
        "fonts_used": resolved_font_pack["fonts"],
        "font_substitutions": resolved_font_pack["substitutions"],
        "template_parts_restored": restored_parts,
        "high_risk_missing_fonts": profile.get("high_risk_missing_fonts") or [],
        "solver_metrics": {
            "font_ladder": font_ladder,
            "role_layout_assignments": {r: lo["name"] for r, (lo, _, _) in role_map.items()},
            "multi_fig_grids": [p["grid_meta"] for p in plans if p.get("grid_meta") and p["grid_meta"]["count"] >= 2],
            "contrast_optimizations": [co for p in plans for co in p.get("contrast_opts") or []],
        },
        "adaptation_deviations": all_devs,
        "slides": [
            {
                "slide_num": p["slide_num"], "role": p["role"], "archetype": p["archetype"],
                "layout_part": p["layout_part"], "layout_name": p["layout_name"], "layout_fallback": p["layout_fallback"],
                "title": p["title"]["text"], "title_pt": p["title"]["font_pt"],
                "body_pt": p["body"]["font_pt"] if p.get("body") else None,
                "caption_pt": p["caption_pt"], "footer_pt": p["footer"]["font_pt"], "show_footer": p["show_footer"],
                "figure_ids": [fg["id"] for fg in p.get("figures") or [] if fg.get("id")],
                "figure_fits": [
                    {"id": fg["id"], "file": Path(fg["path"]).name, "src_size": [fg["src_w"], fg["src_h"]],
                     "distortion_pct": fg["fit"]["distortion_pct"], "mode": fg["fit"]["mode"]}
                    for fg in p.get("figures") or []
                ],
                "source_ref": p["source_ref"]["text"] if p.get("source_ref") else "",
                "evidence_ids": p.get("evidence_ids") or [],
            }
            for p in plans
        ],
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="将内容 JSON/MD 或旧 .pptx 真实套入指定模板")
    parser.add_argument("--template", required=True, help="目标 .pptx 模板路径")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--content", help="内容映射文件（.json 或 .md）")
    src.add_argument("--source-pptx", help="待迁移的旧版草稿 .pptx")
    parser.add_argument("--profile", help="可选：template_profile.json")
    parser.add_argument("--case-json", help="可选：case.json 路径")
    parser.add_argument("--out-pptx", required=True, help="输出 .pptx 路径")
    parser.add_argument("--manifest", required=True, help="输出 adaptation_manifest.json 路径")
    parser.add_argument("--engine", choices=["auto", "openxml", "python-pptx"], default="auto")
    parser.add_argument("--no-split", action="store_true", help="禁止溢出自动续页")
    args = parser.parse_args(argv)

    profile = read_json(args.profile) if args.profile else None
    source_paths: List[Path] = []
    with tempfile.TemporaryDirectory(prefix="ppt_adapt_") as tmpd:
        if args.content:
            cp = Path(args.content)
            source_paths.append(cp)
            content = load_content_markdown(cp) if cp.suffix.lower() in (".md", ".markdown") else load_content_json(cp)
        else:
            sp = Path(args.source_pptx)
            source_paths.append(sp)
            content = extract_content_from_pptx(sp, Path(tmpd) / "extracted_media")
        manifest = adapt_deck(
            Path(args.template), content, Path(args.out_pptx), profile=profile,
            engine=args.engine, allow_split=not args.no_split,
            case_json_path=Path(args.case_json) if args.case_json else None,
            source_paths=source_paths,
        )
    write_json(args.manifest, manifest)
    print(f"[adapt_deck] ok: engine={manifest['engine_used']}, slides={manifest['slide_count']}, out={Path(args.out_pptx).name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
