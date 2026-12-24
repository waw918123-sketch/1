#!/usr/bin/env python3
"""真实套模与全册批量格式适配器（python-pptx 优先 + 纯标准库 OpenXML 双通道）。"""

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
from template_common import (  # noqa: E402
    EMU_PER_INCH,
    EMU_PER_PT,
    NS,
    REL_TYPE_IMAGE,
    REL_TYPE_LAYOUT,
    REL_TYPE_NOTES,
    REL_TYPE_NOTES_MASTER,
    REL_TYPE_SLIDE,
    compute_contain_fit,
    contains_cjk,
    discover_installed_fonts,
    extract_placeholder_meta,
    extract_shape_text,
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
    wcag_pass,
    write_json,
    xml_escape,
)

# 扩展名 -> Content-Type 映射
IMG_CONTENT_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "bmp": "image/bmp",
    "svg": "image/svg+xml",
}


# -------------------- 内容输入加载（JSON / Markdown / 旧版 .pptx） --------------------

def _normalize_slide_dict(raw: Dict[str, Any], idx: int) -> Dict[str, Any]:
    role = str(raw.get("role") or ("cover" if idx == 1 else "content")).lower()
    if role not in ("cover", "section", "content", "two_content", "conclusion", "blank"):
        role = "content"
    bullets = raw.get("bullets") or []
    if isinstance(bullets, str):
        bullets = [b.strip(" -*\t") for b in bullets.splitlines() if b.strip()]
    figs = raw.get("figures") or []
    if raw.get("figure") and not figs:
        figs = [raw["figure"]]
    norm_figs = []
    for f in figs:
        if isinstance(f, str):
            norm_figs.append({"path": f, "id": "", "caption": ""})
        elif isinstance(f, dict) and f.get("path"):
            norm_figs.append(
                {
                    "path": f["path"],
                    "id": str(f.get("id") or ""),
                    "caption": str(f.get("caption") or ""),
                    "alt": str(f.get("alt") or ""),
                }
            )
    if norm_figs and role == "content" and raw.get("layout_hint") != "content":
        # 有图且有正文要点时优先选用双栏版式（若模板提供）
        if bullets:
            role = "two_content"
    return {
        "index": idx,
        "role": role,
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
    meta = dict(data.get("metadata") or {})
    slides_raw = data.get("slides") or []
    slides = []
    for i, s in enumerate(slides_raw, start=1):
        sd = _normalize_slide_dict(s, i)
        for fg in sd["figures"]:
            fp = Path(fg["path"])
            if not fp.is_absolute():
                fg["path"] = str((base_dir / fp).resolve())
        slides.append(sd)
    return {"metadata": meta, "slides": slides, "source_file": path.name}


def load_content_markdown(path: Path) -> Dict[str, Any]:
    """从 Markdown 讲稿/提纲解析幻灯片结构（--- 或 ## 分页）。"""
    text, _ = read_text_safe(path)
    base_dir = path.parent
    chunks = re.split(r"(?m)^---\s*$", text)
    if len(chunks) == 1:
        chunks = re.split(r"(?m)(?=^##\s+)", text)
    slides = []
    meta: Dict[str, Any] = {}
    img_re = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
    src_re = re.compile(r"(?i)^\[?(?:source|来源|出处)\s*[:：]\s*(.+?)\]?$")
    for ch in chunks:
        lines = [ln.rstrip() for ln in ch.splitlines()]
        title = ""
        subtitle = ""
        bullets: List[str] = []
        notes: List[str] = []
        figs: List[Dict[str, str]] = []
        src_ref = ""
        for ln in lines:
            st = ln.strip()
            if not st:
                continue
            if st.startswith("# ") and not title:
                title = st[2:].strip()
                if not meta.get("title"):
                    meta["title"] = title
            elif st.startswith("## ") and not title:
                title = st[3:].strip()
            elif st.startswith("### ") and not subtitle:
                subtitle = st[4:].strip()
            elif st.startswith(">"):
                note_txt = st.lstrip("> ").strip()
                note_txt = re.sub(r"(?i)^notes?\s*[:：]\s*", "", note_txt)
                notes.append(note_txt)
            elif img_re.search(st):
                for m in img_re.finditer(st):
                    cap, p_str = m.group(1).strip(), m.group(2).strip()
                    fp = Path(p_str)
                    if not fp.is_absolute():
                        fp = (base_dir / fp).resolve()
                    figs.append({"path": str(fp), "id": "", "caption": cap})
            elif src_re.match(st):
                src_ref = src_re.match(st).group(1).strip()  # type: ignore[union-attr]
            elif re.match(r"^[-*+•]\s+", st) or re.match(r"^\d+[.)、]\s+", st):
                bullets.append(re.sub(r"^(?:[-*+•]|\d+[.)、])\s+", "", st).strip())
            elif not subtitle and len(slides) == 0 and not bullets:
                subtitle = st
            else:
                bullets.append(st)
        if not title and not bullets and not figs:
            continue
        role = "cover" if len(slides) == 0 else ("two_content" if (figs and bullets) else "content")
        slides.append(
            _normalize_slide_dict(
                {
                    "role": role,
                    "title": title or f"Slide {len(slides) + 1}",
                    "subtitle": subtitle,
                    "bullets": bullets,
                    "figures": figs,
                    "notes": "\n".join(notes),
                    "source_ref": src_ref,
                },
                len(slides) + 1,
            )
        )
    return {"metadata": meta, "slides": slides, "source_file": path.name}


def _iter_tree_items(sp_tree: Any, p_ns: str) -> List[Any]:
    """递归展开 <p:grpSp> 组合形状，返回全部 sp / pic / graphicFrame 元素。"""
    out: List[Any] = []
    for child in sp_tree:
        tag = child.tag
        if tag in (f"{{{p_ns}}}sp", f"{{{p_ns}}}pic", f"{{{p_ns}}}graphicFrame"):
            out.append(child)
        elif tag == f"{{{p_ns}}}grpSp":
            out.extend(_iter_tree_items(child, p_ns))
    return out


def _extract_table_from_frame(gf_elem: Any, a_ns: str) -> Optional[Dict[str, Any]]:
    tbl = gf_elem.find(f".//{{{a_ns}}}tbl")
    if tbl is None:
        return None
    rows_data: List[List[str]] = []
    for tr in tbl.findall(f"{{{a_ns}}}tr"):
        row_vals: List[str] = []
        for tc in tr.findall(f"{{{a_ns}}}tc"):
            txt = "".join(t.text or "" for t in tc.findall(f".//{{{a_ns}}}t")).strip()
            row_vals.append(txt)
        if any(row_vals):
            rows_data.append(row_vals)
    if not rows_data:
        return None
    if len(rows_data) == 1:
        return {"headers": rows_data[0], "rows": []}
    return {"headers": rows_data[0], "rows": rows_data[1:]}


def extract_content_from_pptx(source_pptx: Path, extract_dir: Path) -> Dict[str, Any]:
    """用纯标准库 OpenXML 从旧版草稿 .pptx 提取标题、正文、表格、嵌入图片与备注（含组合形状）。"""
    extract_dir.mkdir(parents=True, exist_ok=True)
    p_ns, a_ns, r_ns = NS["p"], NS["a"], NS["r"]
    slides: List[Dict[str, Any]] = []
    meta: Dict[str, Any] = {}

    with zipfile.ZipFile(source_pptx, "r") as zf:
        ordered = list_slides_in_order(zf)
        for item in ordered:
            part = item["part"]
            root = read_xml_part(zf, part)
            if root is None:
                continue
            rels = {r["id"]: r for r in parse_rels(zf, part)}
            sp_tree = root.find(f".//{{{p_ns}}}cSld/{{{p_ns}}}spTree")
            title = ""
            subtitle = ""
            bullets: List[str] = []
            figs: List[Dict[str, str]] = []
            tables: List[Dict[str, Any]] = []
            table_caption = ""
            source_ref_txt = ""
            pending_fig_captions: List[str] = []
            pic_counter = 0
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
                        elif sm["ph_type"] in ("ftr", "sldNum", "dt"):
                            continue
                        elif nlow in ("footer", "slidenumber"):
                            continue
                        elif nlow == "sourceref":
                            source_ref_txt = re.sub(r"(?i)^source\s*[:：]\s*", "", txt.replace("\n", " ").strip())
                        elif nlow.startswith("caption_table"):
                            table_caption = txt.replace("\n", " ").strip()
                        elif nlow.startswith("caption"):
                            pending_fig_captions.append(txt.replace("\n", " ").strip())
                        else:
                            if not title and item["index"] == 1:
                                lines = txt.splitlines()
                                title = lines[0].strip()
                                rest = lines[1:]
                                if rest and not subtitle:
                                    subtitle = " ".join(r.strip() for r in rest if r.strip())
                            else:
                                for ln in txt.splitlines():
                                    cleaned = re.sub(r"^[•·\-*]\s+", "", ln.strip())
                                    if cleaned and not is_boilerplate_text(cleaned):
                                        bullets.append(cleaned)
                    elif elem.tag == f"{{{p_ns}}}pic":
                        blip = elem.find(f".//{{{a_ns}}}blip")
                        if blip is None:
                            continue
                        rid = blip.attrib.get(f"{{{r_ns}}}embed", "")
                        rel = rels.get(rid)
                        if not rel or rel["external"] or rel["resolved"] not in zf.namelist():
                            continue
                        pic_counter += 1
                        img_bytes = zf.read(rel["resolved"])
                        ext = Path(rel["resolved"]).suffix or ".png"
                        out_img = extract_dir / f"s{item['index']:02d}_pic{pic_counter}{ext}"
                        out_img.write_bytes(img_bytes)
                        c_nv = elem.find(f"./{{{p_ns}}}nvPicPr/{{{p_ns}}}cNvPr")
                        descr = (c_nv.attrib.get("descr") or c_nv.attrib.get("title") or "") if c_nv is not None else ""
                        figs.append({"path": str(out_img), "id": "", "caption": descr})
                    elif elem.tag == f"{{{p_ns}}}graphicFrame":
                        tb = _extract_table_from_frame(elem, a_ns)
                        if tb:
                            tables.append(tb)

            # 回填提取到的独立图注/表注形状（避免误塞正文导致 DANGLING_FIGURE_REF）
            for ci, cap_txt in enumerate(pending_fig_captions):
                if ci < len(figs) and not figs[ci].get("caption"):
                    figs[ci]["caption"] = cap_txt
            if table_caption and tables and not tables[0].get("caption"):
                tables[0]["caption"] = table_caption

            notes_text = ""
            for rel in rels.values():
                if rel["type"] == REL_TYPE_NOTES and not rel["external"]:
                    nroot = read_xml_part(zf, rel["resolved"])
                    if nroot is not None:
                        chunks = []
                        for sp in nroot.findall(f".//{{{p_ns}}}sp"):
                            sm = extract_placeholder_meta(sp)
                            if sm["ph_type"] == "body" and sm["text"] and not is_boilerplate_text(sm["text"]):
                                chunks.append(sm["text"])
                        notes_text = "\n".join(chunks)
                    break

            low_title = title.lower()
            if item["index"] == 1:
                role = "cover"
            elif any(k in low_title for k in ("conclusion", "summary", "limitation", "结论", "总结", "局限")):
                role = "conclusion"
            elif figs and bullets:
                role = "two_content"
            else:
                role = "content"
            if item["index"] == 1 and title:
                meta["title"] = title
            slides.append(
                _normalize_slide_dict(
                    {
                        "role": role,
                        "title": title or f"Slide {item['index']}",
                        "subtitle": subtitle,
                        "bullets": bullets,
                        "figures": figs,
                        "tables": tables,
                        "notes": notes_text,
                        "source_ref": source_ref_txt,
                    },
                    item["index"],
                )
            )
    return {"metadata": meta, "slides": slides, "source_file": source_pptx.name}


def extract_content_from_pdf_or_txt(
    path: Path, asset_images: Optional[List[Path]] = None, max_slides: int = 12
) -> Tuple[Dict[str, Any], Optional[str]]:
    """无 JSON/MD/草稿 PPT 时，从论文 PDF 或 TXT 自动切片生成可编辑演示草稿。"""
    ext = path.suffix.lower()
    warn: Optional[str] = None
    chunks: List[Tuple[str, List[str], str]] = []
    if ext == ".pdf":
        pages, method, warn = extract_text_from_pdf(path)
        if not pages:
            return {"metadata": {"title": path.stem}, "slides": []}, warn
        for pg in pages[: max_slides - 1]:
            lines = [re.sub(r"\s+", " ", ln).strip() for ln in pg["text"].splitlines() if ln.strip()]
            if not lines:
                continue
            heading = lines[0][:72]
            body = [ln[:220] for ln in lines[1:7]] or [lines[0][:220]]
            chunks.append((heading, body, f"{path.name} p.{pg['page']} ({method})"))
    else:
        text, _ = read_text_safe(path)
        paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n+", text) if p.strip()]
        step = max(1, min(4, len(paras) // max(1, min(5, len(paras))) or 1))
        for i in range(0, min(len(paras), (max_slides - 1) * step), step):
            grp = paras[i : i + step]
            heading = grp[0][:68]
            body = [g[:220] for g in grp[1:]] if len(grp) > 1 else [grp[0][:220]]
            chunks.append((heading, body, f"{path.name} section {i // step + 1}"))

    if not chunks:
        return {"metadata": {"title": path.stem}, "slides": []}, warn

    slides: List[Dict[str, Any]] = [
        _normalize_slide_dict(
            {
                "role": "cover",
                "title": chunks[0][0],
                "subtitle": f"Auto-extracted draft from {path.name}",
                "notes": f"自动提取自 {path.name}，建议按原论文证据逐页精修。",
                "source_ref": chunks[0][2],
            },
            1,
        )
    ]
    imgs = list(asset_images or [])
    for idx, (hd, b_lines, src_ref) in enumerate(chunks[1:], start=2):
        figs = []
        if imgs:
            img_p = imgs.pop(0)
            figs.append({"path": str(img_p), "id": f"Fig. {idx - 1}", "caption": img_p.stem})
        slides.append(
            _normalize_slide_dict(
                {
                    "role": "two_content" if figs else "content",
                    "title": hd,
                    "bullets": b_lines[:5],
                    "figures": figs,
                    "notes": f"来源定位：{src_ref}",
                    "source_ref": src_ref,
                },
                idx,
            )
        )
    return {"metadata": {"title": chunks[0][0]}, "slides": slides, "source_file": path.name}, warn


# -------------------- 版式匹配与槽位计算 --------------------

def _select_layout(
    profile: Dict[str, Any], role: str, layout_hint: str = ""
) -> Tuple[Dict[str, Any], bool, str]:
    layouts = profile.get("layouts") or []
    if not layouts:
        raise ValueError("目标模板不包含任何可用 slideLayout")

    if layout_hint:
        low_hint = layout_hint.lower()
        for lo in layouts:
            if lo["name"].lower() == low_hint or Path(lo["part"]).stem.lower() == low_hint:
                return lo, False, ""

    fallback_order = {
        "cover": ["cover", "section", "content", "blank", "other"],
        "section": ["section", "cover", "content", "blank", "other"],
        "two_content": ["two_content", "content", "blank", "other"],
        "content": ["content", "two_content", "blank", "other"],
        "conclusion": ["content", "two_content", "blank", "other"],
        "blank": ["blank", "content", "other"],
    }.get(role, ["content", "two_content", "blank", "other"])

    for idx, want in enumerate(fallback_order):
        for lo in layouts:
            if lo.get("role") == want:
                if idx == 0:
                    return lo, False, ""
                return lo, True, f"模板缺少 {role} 版式，显式降级为 {lo['name']} ({lo['role']})"
    return layouts[0], True, f"模板缺少匹配版式，降级使用首个版式 {layouts[0]['name']}"


def _find_ph(layout: Dict[str, Any], want_types: Tuple[str, ...], used_keys: set[Tuple[str, Optional[str]]]) -> Optional[Dict[str, Any]]:
    for ph in layout.get("placeholders") or []:
        key = (ph.get("ph_type", ""), ph.get("ph_idx"))
        if key in used_keys:
            continue
        if ph.get("ph_type") in want_types:
            used_keys.add(key)
            return ph
    return None


def _default_margins(cx: int, cy: int, reserved_regions: Optional[List[Dict[str, Any]]] = None) -> Dict[str, int]:
    mx = int(round(0.6 * EMU_PER_INCH))
    mt = int(round(0.45 * EMU_PER_INCH))
    footer_h = int(round(0.36 * EMU_PER_INCH))
    mb = int(round(0.2 * EMU_PER_INCH))
    footer_y = cy - mb - footer_h
    pad_gap = int(round(0.10 * EMU_PER_INCH))
    title_pad_l = 0
    title_pad_r = 0

    for reg in reserved_regions or []:
        bb = reg.get("bbox")
        if not bb or bb.get("cx", 0) <= 0 or bb.get("cy", 0) <= 0:
            continue
        x0, y0, w, h = int(bb["x"]), int(bb["y"]), int(bb["cx"]), int(bb["cy"])
        x1, y1 = x0 + w, y0 + h
        # 顶部横条或较宽页眉区域：下推内容顶部，避免遮挡
        if y0 < int(cy * 0.22) and y1 <= int(cy * 0.28):
            if w >= int(cx * 0.35):
                mt = max(mt, y1 + pad_gap)
            elif h >= int(0.28 * EMU_PER_INCH):
                # 角落 Logo：给标题区预留水平避让空间，过高则同时下推正文
                if x0 < cx // 2:
                    title_pad_l = max(title_pad_l, max(0, x1 + pad_gap - mx))
                else:
                    title_pad_r = max(title_pad_r, max(0, (cx - mx) - (x0 - pad_gap)))
        # 底部横条/页脚装饰条：上抬页脚基准线，避免压住装饰带
        elif y0 >= int(cy * 0.78) and y1 >= int(cy * 0.85) and w >= int(cx * 0.35):
            footer_y = min(footer_y, y0 - pad_gap - footer_h)

    footer_y = max(mt + int(2.2 * EMU_PER_INCH), footer_y)
    return {
        "left": mx,
        "right": mx,
        "top": mt,
        "bottom": mb,
        "footer_y": footer_y,
        "footer_h": footer_h,
        "content_w": cx - 2 * mx,
        "title_pad_l": title_pad_l,
        "title_pad_r": title_pad_r,
    }


def _split_bullets_to_fit(
    bullets: List[str],
    box_w_emu: int,
    box_h_emu: int,
    start_pt: float,
    min_pt: float,
    line_spacing: float,
    space_after_pt: float,
    fallback_risk: bool,
    max_chunks: int = 6,
) -> List[List[str]]:
    """按 11pt 可读下限贪心分块，避免单次二分后仍严重溢出。"""
    chunks: List[List[str]] = []
    cur: List[str] = []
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
            if len(chunks) >= max_chunks - 1:
                continue
    if cur:
        chunks.append(cur)
    # 超过 max_chunks 时并入末页并交由偏差报告提示精简
    if len(chunks) > max_chunks:
        merged = chunks[: max_chunks - 1]
        tail: List[str] = []
        for ch in chunks[max_chunks - 1 :]:
            tail.extend(ch)
        merged.append(tail)
        return merged
    return chunks


def _compute_slide_plan(
    slide_data: Dict[str, Any],
    slide_num: int,
    total_slides: int,
    profile: Dict[str, Any],
    footer_text: str,
    allow_split: bool,
    resolved_font_pack: Optional[Dict[str, Any]] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """为单页计算版式、占位符 bbox、字号阶梯、WCAG 配色与图表 contain 坐标。"""
    canvas = profile["canvas"]
    cx, cy = int(canvas["cx_emu"]), int(canvas["cy_emu"])
    scale_h = max(0.75, min(1.25, (cy / EMU_PER_INCH) / 7.5))

    theme = profile.get("primary_theme") or {"colors": {}, "fonts": {"major": {}, "minor": {}}}
    t_colors = theme.get("colors") or {}
    t_fonts = theme.get("fonts") or {"major": {}, "minor": {}}
    high_risk = set(profile.get("high_risk_missing_fonts") or [])

    if resolved_font_pack is None:
        resolved_font_pack = select_font_pair(t_fonts, substitute_missing=True)
    f_map = resolved_font_pack["fonts"]
    major_latin = f_map["major_latin"]
    major_ea = f_map["major_ea"]
    minor_latin = f_map["minor_latin"]
    minor_ea = f_map["minor_ea"]
    title_fb_risk = (major_latin in high_risk) or (major_ea in high_risk)
    body_fb_risk = (minor_latin in high_risk) or (minor_ea in high_risk)

    layout, is_fb, fb_msg = _select_layout(profile, slide_data["role"], slide_data.get("layout_hint", ""))
    master = next((m for m in profile.get("masters", []) if m["part"] == layout["master_part"]), None)
    reserved_regions = list((master.get("reserved_regions") if master else []) or []) + list(layout.get("reserved_regions") or [])
    margins = _default_margins(cx, cy, reserved_regions)
    clr_map = layout.get("clr_map") or (master.get("clr_map", {}) if master else {})
    bg_hex = layout.get("bg_hex") or "#FFFFFF"

    deviations: List[Dict[str, Any]] = []
    if is_fb:
        deviations.append(
            {
                "slide": slide_num,
                "category": "layout_fallback",
                "severity": "warning",
                "message": fb_msg,
            }
        )

    # 选定通过 WCAG 的主题配色槽位
    title_slot, title_hex, _ = pick_high_contrast_scheme_color(
        bg_hex, t_colors, clr_map, candidates=("dk2", "tx1", "lt1", "accent1"), min_ratio=3.0
    )
    body_slot, body_hex, _ = pick_high_contrast_scheme_color(
        bg_hex, t_colors, clr_map, candidates=("tx1", "lt1", "dk2"), min_ratio=4.5
    )
    muted_slot, muted_hex, _ = pick_high_contrast_scheme_color(
        bg_hex, t_colors, clr_map, candidates=("tx2", "tx1", "lt2", "lt1"), min_ratio=4.5
    )
    accent_slot, accent_hex, _ = pick_high_contrast_scheme_color(
        bg_hex, t_colors, clr_map, candidates=("accent1", "accent2", "dk2", "lt1"), min_ratio=3.0
    )
    table_hdr_text_hex = "#FFFFFF" if wcag_contrast("#FFFFFF", accent_hex) >= wcag_contrast("#111827", accent_hex) else "#111827"

    # 兜底：若模板主题槽位都不达标，显式使用深黑/纯白并记录偏差
    title_direct_hex = None
    body_direct_hex = None
    if not wcag_pass(wcag_contrast(title_hex, bg_hex), 22.0, bold=True)[0]:
        title_direct_hex = "#FFFFFF" if wcag_contrast("#FFFFFF", bg_hex) >= wcag_contrast("#111827", bg_hex) else "#111827"
        deviations.append({"slide": slide_num, "category": "contrast_override", "severity": "warning", "message": f"标题主题色对比度不足，覆盖为 {title_direct_hex}"})
    if not wcag_pass(wcag_contrast(body_hex, bg_hex), 14.0, bold=False)[0]:
        body_direct_hex = "#FFFFFF" if wcag_contrast("#FFFFFF", bg_hex) >= wcag_contrast("#111827", bg_hex) else "#111827"
        deviations.append({"slide": slide_num, "category": "contrast_override", "severity": "warning", "message": f"正文主题色对比度不足，覆盖为 {body_direct_hex}"})

    # 获取占位符
    used: set[Tuple[str, Optional[str]]] = set()
    ph_title = _find_ph(layout, ("ctrTitle", "title"), used)
    ph_sub = _find_ph(layout, ("subTitle",), used) if slide_data["role"] in ("cover", "section") else None
    ph_body_1 = _find_ph(layout, ("body", "obj"), used)
    ph_body_2 = _find_ph(layout, ("pic", "obj", "body", "chart", "tbl"), used)
    ph_ftr = _find_ph(layout, ("ftr",), used)
    ph_num = _find_ph(layout, ("sldNum",), used)

    # 补齐模板缺失的母版页脚/页码继承槽位
    if ph_ftr is None:
        for ip in layout.get("inherited_footer_slots") or []:
            if ip.get("ph_type") == "ftr":
                ph_ftr = ip
                break
    if ph_num is None:
        for ip in layout.get("inherited_footer_slots") or []:
            if ip.get("ph_type") == "sldNum":
                ph_num = ip
                break

    # 缺标题占位符时安全降级 bbox（自动避让母版/版式 Logo 与横条）
    is_cover = slide_data["role"] == "cover"
    if ph_title and ph_title.get("bbox"):
        title_box = dict(ph_title["bbox"])
        title_ph_meta = {"ph_type": ph_title["ph_type"], "ph_idx": ph_title.get("ph_idx")}
    else:
        t_left = margins["left"] + (0 if is_cover else margins["title_pad_l"])
        t_w = max(int(3.0 * EMU_PER_INCH), margins["content_w"] - (0 if is_cover else (margins["title_pad_l"] + margins["title_pad_r"])))
        title_box = (
            {"x": t_left, "y": max(margins["top"], int(cy * 0.30)), "cx": t_w, "cy": int(cy * 0.22)}
            if is_cover
            else {"x": t_left, "y": margins["top"], "cx": t_w, "cy": int(0.82 * EMU_PER_INCH)}
        )
        title_ph_meta = None
        deviations.append({"slide": slide_num, "category": "placeholder_fallback", "severity": "info", "message": "版式缺少 title 占位符，使用避让固定元素后的版心基准坐标写入"})

    # 封面副标题
    sub_box = None
    sub_ph_meta = None
    if is_cover and slide_data["subtitle"]:
        if ph_sub and ph_sub.get("bbox"):
            sub_box = dict(ph_sub["bbox"])
            sub_ph_meta = {"ph_type": ph_sub["ph_type"], "ph_idx": ph_sub.get("ph_idx")}
        else:
            sub_box = {
                "x": margins["left"],
                "y": title_box["y"] + title_box["cy"] + int(0.2 * EMU_PER_INCH),
                "cx": margins["content_w"],
                "cy": int(1.0 * EMU_PER_INCH),
            }
            sub_ph_meta = None

    # 标题字号阶梯拟合
    t_start = (36.0 if is_cover else 24.0) * scale_h
    t_min = (26.0 if is_cover else 18.0) * scale_h
    t_fit = fit_font_size_to_box(
        [slide_data["title"] or f"Slide {slide_num}"],
        title_box["cx"],
        title_box["cy"],
        start_pt=t_start,
        min_pt=t_min,
        line_spacing=1.18,
        space_after_pt=0.0,
        bold=True,
        fallback_risk=title_fb_risk,
    )
    if t_fit["overflows"]:
        deviations.append(
            {
                "slide": slide_num,
                "category": "title_overflow",
                "severity": "warning",
                "message": f"标题在 {t_fit['font_pt']}pt 下仍可能溢出（需 {t_fit['required_h_pt']}pt / 可用 {t_fit['box_h_pt']}pt），建议精简标题",
            }
        )

    # 非封面正文与图表区域规划
    bullets = list(slide_data.get("bullets") or [])
    figs = list(slide_data.get("figures") or [])
    tables = list(slide_data.get("tables") or [])
    src_ref = slide_data.get("source_ref") or ""

    default_body_y = title_box["y"] + title_box["cy"] + int(0.24 * EMU_PER_INCH)
    default_body_h = max(int(2.0 * EMU_PER_INCH), margins["footer_y"] - default_body_y - int(0.22 * EMU_PER_INCH))
    full_body_box = (
        dict(ph_body_1["bbox"])
        if (ph_body_1 and ph_body_1.get("bbox"))
        else {"x": margins["left"], "y": default_body_y, "cx": margins["content_w"], "cy": default_body_h}
    )

    body_box: Optional[Dict[str, int]] = None
    body_ph_meta = None
    fig_area: Optional[Dict[str, int]] = None
    fig_ph_meta = None
    caption_h = int(0.48 * EMU_PER_INCH)
    source_h = int(0.30 * EMU_PER_INCH) if src_ref else 0

    if not is_cover:
        safe_bottom = margins["footer_y"] - int(0.10 * EMU_PER_INCH) - source_h
        if figs and bullets:
            if ph_body_1 and ph_body_1.get("bbox") and ph_body_2 and ph_body_2.get("bbox"):
                body_box = dict(ph_body_1["bbox"])
                body_ph_meta = {"ph_type": ph_body_1["ph_type"], "ph_idx": ph_body_1.get("ph_idx")}
                fig_area = dict(ph_body_2["bbox"])
                fig_ph_meta = {"ph_type": ph_body_2["ph_type"], "ph_idx": ph_body_2.get("ph_idx")}
            else:
                gap = int(0.35 * EMU_PER_INCH)
                left_w = int(full_body_box["cx"] * 0.50)
                body_box = {
                    "x": full_body_box["x"],
                    "y": full_body_box["y"],
                    "cx": left_w,
                    "cy": min(full_body_box["cy"], safe_bottom - full_body_box["y"]),
                }
                body_ph_meta = {"ph_type": ph_body_1["ph_type"], "ph_idx": ph_body_1.get("ph_idx")} if ph_body_1 else None
                fig_area = {
                    "x": full_body_box["x"] + left_w + gap,
                    "y": full_body_box["y"],
                    "cx": full_body_box["cx"] - left_w - gap,
                    "cy": min(full_body_box["cy"], safe_bottom - full_body_box["y"]),
                }
        elif figs and not bullets:
            fig_area = {
                "x": full_body_box["x"],
                "y": full_body_box["y"],
                "cx": full_body_box["cx"],
                "cy": min(full_body_box["cy"], safe_bottom - full_body_box["y"]),
            }
        elif bullets:
            body_box = {
                "x": full_body_box["x"],
                "y": full_body_box["y"],
                "cx": full_body_box["cx"],
                "cy": min(full_body_box["cy"], safe_bottom - full_body_box["y"]),
            }
            body_ph_meta = {"ph_type": ph_body_1["ph_type"], "ph_idx": ph_body_1.get("ph_idx")} if ph_body_1 else None

        if tables and body_box:
            body_box["cy"] = max(int(1.2 * EMU_PER_INCH), int(body_box["cy"] * 0.45))

    # 正文字号阶梯拟合（严格 < title_pt，且 >= 11pt）
    body_start = min(15.0 * scale_h, max(12.0, t_fit["font_pt"] - 4.0))
    body_min = 11.0
    body_fit = {"font_pt": round(body_start, 1), "overflows": False, "action_recommendation": "none"}
    if body_box and bullets:
        body_fit = fit_font_size_to_box(
            bullets,
            body_box["cx"],
            body_box["cy"],
            start_pt=body_start,
            min_pt=body_min,
            line_spacing=1.28,
            space_after_pt=6.0,
            fallback_risk=body_fb_risk,
        )

    # 溢出时支持多页自动续页（保留可读下限字号 >=11pt，最多拆为 6 页）
    if body_fit.get("overflows") and allow_split and len(bullets) >= 2 and body_box:
        chunks = _split_bullets_to_fit(
            bullets, body_box["cx"], body_box["cy"],
            start_pt=body_start, min_pt=body_min,
            line_spacing=1.28, space_after_pt=6.0,
            fallback_risk=body_fb_risk, max_chunks=6,
        )
        if len(chunks) > 1:
            all_plans: List[Dict[str, Any]] = []
            all_devs: List[Dict[str, Any]] = []
            for ci, ch in enumerate(chunks):
                if ci == 0:
                    sub_d = dict(slide_data, bullets=ch, tables=[])
                else:
                    base_title = slide_data["title"]
                    if "(cont." not in base_title and "（续" not in base_title:
                        c_title = f"{base_title} (cont.)" if len(chunks) == 2 else f"{base_title} (cont. {ci + 1})"
                    else:
                        c_title = base_title
                    sub_d = dict(
                        slide_data,
                        title=c_title,
                        bullets=ch,
                        figures=[],
                        tables=tables if ci == len(chunks) - 1 else [],
                        role="content",
                    )
                sp, sd_list = _compute_slide_plan(
                    sub_d, slide_num + ci, total_slides + len(chunks) - 1,
                    profile, footer_text, allow_split=False, resolved_font_pack=resolved_font_pack,
                )
                all_plans.extend(sp)
                all_devs.extend(sd_list)
            all_devs.append(
                {
                    "slide": slide_num,
                    "category": "overflow_split",
                    "severity": "info",
                    "message": f"正文超出可用版心且拒绝压至 <10pt，已自动拆分为 {len(chunks)} 页",
                }
            )
            return all_plans, all_devs

    if body_fit.get("overflows"):
        deviations.append(
            {
                "slide": slide_num,
                "category": "text_overflow",
                "severity": "warning",
                "message": (
                    f"正文在可读下限 {body_fit['font_pt']}pt 下仍溢出"
                    f"（需 {body_fit['required_h_pt']}pt / 可用 {body_fit['box_h_pt']}pt），"
                    f"建议操作: {body_fit['action_recommendation']}"
                ),
            }
        )

    # 副标题拟合
    sub_fit = {"font_pt": round(min(19.0 * scale_h, t_fit["font_pt"] - 6.0), 1), "overflows": False}
    if sub_box and slide_data.get("subtitle"):
        sub_fit = fit_font_size_to_box(
            [slide_data["subtitle"]],
            sub_box["cx"],
            sub_box["cy"],
            start_pt=sub_fit["font_pt"],
            min_pt=13.0,
            line_spacing=1.25,
            fallback_risk=body_fb_risk,
        )

    # 图表等比 contain 拟合
    placed_figures: List[Dict[str, Any]] = []
    if fig_area and figs:
        n_figs = len(figs)
        gap_f = int(0.18 * EMU_PER_INCH)
        slot_w = (fig_area["cx"] - gap_f * (n_figs - 1)) // n_figs
        for i, fg in enumerate(figs):
            fp = Path(fg["path"])
            if not fp.is_file():
                deviations.append(
                    {
                        "slide": slide_num,
                        "category": "missing_figure",
                        "severity": "error",
                        "message": f"找不到图像文件: {fp.name}",
                    }
                )
                continue
            dims = get_image_size(fp)
            if not dims:
                deviations.append(
                    {
                        "slide": slide_num,
                        "category": "unreadable_figure",
                        "severity": "error",
                        "message": f"无法解析图像尺寸: {fp.name}",
                    }
                )
                continue
            sx = fig_area["x"] + i * (slot_w + gap_f)
            sy = fig_area["y"]
            cap_text = fg.get("caption") or ""
            fid = fg.get("id") or ""
            if fid and fid.lower() not in cap_text.lower():
                cap_text = f"{fid}: {cap_text}".strip(": ")
            reserve_cap = caption_h if cap_text else 0
            avail_h = max(int(0.8 * EMU_PER_INCH), fig_area["cy"] - reserve_cap)
            fit = compute_contain_fit(dims[0], dims[1], sx, sy, slot_w, avail_h)
            cap_box = (
                {
                    "x": sx,
                    "y": fit["y"] + fit["cy"] + int(0.06 * EMU_PER_INCH),
                    "cx": slot_w,
                    "cy": caption_h,
                }
                if cap_text
                else None
            )
            placed_figures.append(
                {
                    "path": str(fp),
                    "id": fid,
                    "caption": cap_text,
                    "caption_box": cap_box,
                    "src_w": dims[0],
                    "src_h": dims[1],
                    "fit": fit,
                    "ph_meta": fig_ph_meta if i == 0 else None,
                }
            )

    # 页脚与页码坐标（全册统一基准）
    if ph_ftr and ph_ftr.get("bbox"):
        ftr_box = dict(ph_ftr["bbox"])
        ftr_ph_meta = {"ph_type": ph_ftr["ph_type"], "ph_idx": ph_ftr.get("ph_idx")}
    else:
        ftr_box = {
            "x": margins["left"],
            "y": margins["footer_y"],
            "cx": int(margins["content_w"] * 0.78),
            "cy": margins["footer_h"],
        }
        ftr_ph_meta = None

    if ph_num and ph_num.get("bbox"):
        num_box = dict(ph_num["bbox"])
        num_ph_meta = {"ph_type": ph_num["ph_type"], "ph_idx": ph_num.get("ph_idx")}
    else:
        num_w = int(1.2 * EMU_PER_INCH)
        num_box = {
            "x": cx - margins["right"] - num_w,
            "y": margins["footer_y"],
            "cx": num_w,
            "cy": margins["footer_h"],
        }
        num_ph_meta = None

    caption_pt = max(9.5, min(10.5, round(body_fit["font_pt"] - 1.5, 1)))
    footer_pt = min(9.5, caption_pt)

    src_box = None
    if src_ref and not is_cover:
        src_box = {
            "x": margins["left"],
            "y": margins["footer_y"] - source_h - int(0.04 * EMU_PER_INCH),
            "cx": margins["content_w"],
            "cy": source_h,
        }

    # 表格与可选表注框
    table_box = None
    table_caption = None
    table_caption_box = None
    if tables and not is_cover:
        tb0 = tables[0]
        tb_id = str(tb0.get("id") or "").strip()
        tb_cap = str(tb0.get("caption") or "").strip()
        if tb_id and tb_id.lower() not in tb_cap.lower():
            tb_cap = f"{tb_id}: {tb_cap}".strip(": ")
        cap_space = int(0.30 * EMU_PER_INCH) if tb_cap else 0
        tb_y = (body_box["y"] + body_box["cy"] + int(0.18 * EMU_PER_INCH)) if body_box else full_body_box["y"]
        tb_bottom = margins["footer_y"] - int(0.14 * EMU_PER_INCH) - source_h
        if tb_cap:
            table_caption = tb_cap
            table_caption_box = {"x": margins["left"], "y": tb_y, "cx": margins["content_w"], "cy": cap_space}
            tb_y += cap_space + int(0.04 * EMU_PER_INCH)
        table_box = {
            "x": margins["left"],
            "y": tb_y,
            "cx": margins["content_w"],
            "cy": max(int(1.0 * EMU_PER_INCH), tb_bottom - tb_y),
        }

    plan: Dict[str, Any] = {
        "slide_num": slide_num,
        "role": slide_data["role"],
        "layout_part": layout["part"],
        "layout_name": layout["name"],
        "layout_fallback": is_fb,
        "bg_hex": bg_hex,
        "fonts": {
            "major_latin": major_latin,
            "major_ea": major_ea,
            "minor_latin": minor_latin,
            "minor_ea": minor_ea,
        },
        "colors": {
            "title_slot": title_slot,
            "title_hex": title_direct_hex,
            "body_slot": body_slot,
            "body_hex": body_direct_hex,
            "muted_slot": muted_slot,
            "accent_slot": accent_slot,
            "accent_hex": accent_hex,
            "table_hdr_text_hex": table_hdr_text_hex,
        },
        "title": {
            "text": slide_data["title"] or f"Slide {slide_num}",
            "bbox": title_box,
            "ph_meta": title_ph_meta,
            "font_pt": t_fit["font_pt"],
            "overflows": t_fit["overflows"],
        },
        "subtitle": (
            {
                "text": slide_data["subtitle"],
                "bbox": sub_box,
                "ph_meta": sub_ph_meta,
                "font_pt": sub_fit["font_pt"],
            }
            if sub_box and slide_data.get("subtitle")
            else None
        ),
        "body": (
            {
                "bullets": bullets,
                "bbox": body_box,
                "ph_meta": body_ph_meta,
                "font_pt": body_fit["font_pt"],
                "overflows": body_fit["overflows"],
            }
            if body_box and bullets
            else None
        ),
        "figures": placed_figures,
        "tables": tables,
        "table_box": table_box,
        "table_caption": table_caption,
        "table_caption_box": table_caption_box,
        "caption_pt": caption_pt,
        "footer": {
            "text": footer_text,
            "bbox": ftr_box,
            "ph_meta": ftr_ph_meta,
            "font_pt": footer_pt,
        },
        "slide_num_box": {
            "bbox": num_box,
            "ph_meta": num_ph_meta,
            "font_pt": footer_pt,
        },
        "source_ref": {"text": src_ref, "bbox": src_box, "font_pt": 9.5} if src_box else None,
        "notes": slide_data.get("notes") or "",
        "evidence_ids": slide_data.get("evidence_ids") or [],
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
    attrs = []
    if ph_meta.get("ph_type"):
        attrs.append(f'type="{xml_escape(ph_meta["ph_type"], True)}"')
    if ph_meta.get("ph_idx") is not None:
        attrs.append(f'idx="{xml_escape(str(ph_meta["ph_idx"]), True)}"')
    return f'<p:ph {" ".join(attrs)}/>'


def _sp_xml(
    sp_id: int,
    name: str,
    bbox: Dict[str, int],
    paragraphs: List[str],
    font_pt: float,
    latin: str,
    ea: str,
    color_slot: str,
    direct_hex: Optional[str] = None,
    bold: bool = False,
    align: str = "l",
    anchor: str = "t",
    bullet: bool = False,
    ph_meta: Optional[Dict[str, Any]] = None,
    line_spc_pct: int = 122000,
    space_after_pt: float = 4.0,
) -> str:
    sz = int(round(font_pt * 100))
    b_attr = ' b="1"' if bold else ' b="0"'
    clr = _color_xml(color_slot, direct_hex)
    ph = _ph_xml(ph_meta)
    p_elems = []
    for para in paragraphs:
        lang = "zh-CN" if contains_cjk(para) else "en-US"
        bu_xml = '<a:buChar char="•"/>' if bullet else '<a:buNone/>'
        ind_xml = ' marL="228600" indent="-171450"' if bullet else ""
        sp_after = int(round(space_after_pt * 100))
        p_elems.append(
            f'<a:p>'
            f'<a:pPr algn="{align}"{ind_xml}>'
            f'<a:lnSpc><a:spcPct val="{line_spc_pct}"/></a:lnSpc>'
            f'<a:spcAft><a:spcPts val="{sp_after}"/></a:spcAft>'
            f'{bu_xml}'
            f'</a:pPr>'
            f'<a:r>'
            f'<a:rPr lang="{lang}" sz="{sz}"{b_attr} dirty="0">'
            f'{clr}'
            f'<a:latin typeface="{xml_escape(latin, True)}"/>'
            f'<a:ea typeface="{xml_escape(ea, True)}"/>'
            f'</a:rPr>'
            f'<a:t>{xml_escape(para)}</a:t>'
            f'</a:r>'
            f'<a:endParaRPr lang="{lang}" sz="{sz}"/>'
            f'</a:p>'
        )
    if not p_elems:
        p_elems.append(f'<a:p><a:endParaRPr lang="zh-CN" sz="{sz}"/></a:p>')
    return (
        f'<p:sp>'
        f'<p:nvSpPr>'
        f'<p:cNvPr id="{sp_id}" name="{xml_escape(name, True)}"/>'
        f'<p:cNvSpPr txBox="{"0" if ph_meta else "1"}"/>'
        f'<p:nvPr>{ph}</p:nvPr>'
        f'</p:nvSpPr>'
        f'<p:spPr>'
        f'<a:xfrm><a:off x="{bbox["x"]}" y="{bbox["y"]}"/><a:ext cx="{bbox["cx"]}" cy="{bbox["cy"]}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'<a:noFill/>'
        f'</p:spPr>'
        f'<p:txBody>'
        f'<a:bodyPr wrap="square" lIns="91440" rIns="91440" tIns="45720" bIns="45720" anchor="{anchor}"/>'
        f'<a:lstStyle/>'
        f'{"".join(p_elems)}'
        f'</p:txBody>'
        f'</p:sp>'
    )


def _pic_xml(
    sp_id: int,
    name: str,
    rid: str,
    fit: Dict[str, Any],
    descr: str = "",
    ph_meta: Optional[Dict[str, Any]] = None,
) -> str:
    ph = _ph_xml(ph_meta)
    return (
        f'<p:pic>'
        f'<p:nvPicPr>'
        f'<p:cNvPr id="{sp_id}" name="{xml_escape(name, True)}" descr="{xml_escape(descr, True)}"/>'
        f'<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr>'
        f'<p:nvPr>{ph}</p:nvPr>'
        f'</p:nvPicPr>'
        f'<p:blipFill>'
        f'<a:blip r:embed="{xml_escape(rid, True)}"/>'
        f'<a:stretch><a:fillRect/></a:stretch>'
        f'</p:blipFill>'
        f'<p:spPr>'
        f'<a:xfrm><a:off x="{fit["x"]}" y="{fit["y"]}"/><a:ext cx="{fit["cx"]}" cy="{fit["cy"]}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'</p:spPr>'
        f'</p:pic>'
    )


def _table_xml(
    sp_id: int,
    name: str,
    bbox: Dict[str, int],
    table: Dict[str, Any],
    latin: str,
    ea: str,
    accent_slot: str,
    body_slot: str,
    body_hex: Optional[str],
    hdr_text_hex: str = "#FFFFFF",
    font_pt: float = 11.0,
) -> str:
    headers = [str(h) for h in (table.get("headers") or [])]
    rows = [[str(c) for c in r] for r in (table.get("rows") or [])]
    ncols = max([len(headers)] + [len(r) for r in rows] + [1])
    nrows = (1 if headers else 0) + len(rows)
    if nrows == 0:
        return ""
    col_w = bbox["cx"] // ncols
    row_h = max(int(0.32 * EMU_PER_INCH), bbox["cy"] // nrows)
    sz = int(round(max(10.0, min(12.5, font_pt)) * 100))

    grid_cols = "".join(f'<a:gridCol w="{col_w}"/>' for _ in range(ncols))

    def _cell(val: str, is_hdr: bool) -> str:
        lang = "zh-CN" if contains_cjk(val) else "en-US"
        bg = f'<a:solidFill><a:schemeClr val="{xml_escape(accent_slot, True)}"/></a:solidFill>' if is_hdr else '<a:noFill/>'
        fg = f'<a:solidFill><a:srgbClr val="{hdr_text_hex.lstrip("#").upper()}"/></a:solidFill>' if is_hdr else _color_xml(body_slot, body_hex)
        b_attr = ' b="1"' if is_hdr else ' b="0"'
        return (
            f'<a:tc>'
            f'<a:txBody><a:bodyPr/><a:lstStyle/>'
            f'<a:p><a:pPr algn="ctr"/>'
            f'<a:r><a:rPr lang="{lang}" sz="{sz}"{b_attr}>{fg}'
            f'<a:latin typeface="{xml_escape(latin, True)}"/><a:ea typeface="{xml_escape(ea, True)}"/>'
            f'</a:rPr><a:t>{xml_escape(val)}</a:t></a:r>'
            f'</a:p></a:txBody>'
            f'<a:tcPr marL="63500" marR="63500" marT="31750" marB="31750">{bg}</a:tcPr>'
            f'</a:tc>'
        )

    tr_xmls = []
    if headers:
        padded = headers + [""] * (ncols - len(headers))
        tr_xmls.append(f'<a:tr h="{row_h}">{"".join(_cell(v, True) for v in padded)}</a:tr>')
    for r in rows:
        padded = r + [""] * (ncols - len(r))
        tr_xmls.append(f'<a:tr h="{row_h}">{"".join(_cell(v, False) for v in padded)}</a:tr>')

    return (
        f'<p:graphicFrame>'
        f'<p:nvGraphicFramePr>'
        f'<p:cNvPr id="{sp_id}" name="{xml_escape(name, True)}"/>'
        f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr>'
        f'<p:nvPr/>'
        f'</p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{bbox["x"]}" y="{bbox["y"]}"/><a:ext cx="{bbox["cx"]}" cy="{row_h * nrows}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid_cols}</a:tblGrid>{"".join(tr_xmls)}</a:tbl>'
        f'</a:graphicData></a:graphic>'
        f'</p:graphicFrame>'
    )


def _build_slide_xml(plan: Dict[str, Any], img_rids: List[str], slide_idx: int, total_slides: int) -> str:
    shapes: List[str] = []
    sp_id = 2
    fonts = plan["fonts"]
    colors = plan["colors"]

    # 标题
    t = plan["title"]
    shapes.append(
        _sp_xml(
            sp_id, "Title", t["bbox"], [t["text"]], t["font_pt"],
            fonts["major_latin"], fonts["major_ea"],
            colors["title_slot"], colors["title_hex"],
            bold=True, align="ctr" if plan["role"] == "cover" else "l",
            anchor="ctr" if plan["role"] == "cover" else "b",
            ph_meta=t["ph_meta"], line_spc_pct=115000, space_after_pt=0.0,
        )
    )
    sp_id += 1

    # 封面副标题
    if plan.get("subtitle"):
        sub = plan["subtitle"]
        shapes.append(
            _sp_xml(
                sp_id, "Subtitle", sub["bbox"], [sub["text"]], sub["font_pt"],
                fonts["minor_latin"], fonts["minor_ea"],
                colors["muted_slot"], colors["body_hex"],
                bold=False, align="ctr" if plan["role"] == "cover" else "l",
                anchor="t", ph_meta=sub["ph_meta"], line_spc_pct=120000,
            )
        )
        sp_id += 1

    # 正文要点
    if plan.get("body"):
        bd = plan["body"]
        shapes.append(
            _sp_xml(
                sp_id, "Body", bd["bbox"], bd["bullets"], bd["font_pt"],
                fonts["minor_latin"], fonts["minor_ea"],
                colors["body_slot"], colors["body_hex"],
                bold=False, align="l", anchor="t", bullet=True,
                ph_meta=bd["ph_meta"], line_spc_pct=126000, space_after_pt=6.0,
            )
        )
        sp_id += 1

    # 图片（锁比例 contain）与图注
    for fg, rid in zip(plan.get("figures") or [], img_rids):
        shapes.append(
            _pic_xml(
                sp_id, f"Figure_{fg.get('id') or sp_id}", rid, fg["fit"],
                descr=fg.get("caption") or "", ph_meta=fg.get("ph_meta"),
            )
        )
        sp_id += 1
        if fg.get("caption") and fg.get("caption_box"):
            shapes.append(
                _sp_xml(
                    sp_id, f"Caption_{fg.get('id') or sp_id}", fg["caption_box"], [fg["caption"]],
                    plan["caption_pt"], fonts["minor_latin"], fonts["minor_ea"],
                    colors["muted_slot"], colors["body_hex"],
                    bold=False, align="ctr", anchor="t", line_spc_pct=115000, space_after_pt=0.0,
                )
            )
            sp_id += 1

    # 表格与可选表注
    if plan.get("tables") and plan.get("table_box"):
        if plan.get("table_caption") and plan.get("table_caption_box"):
            shapes.append(
                _sp_xml(
                    sp_id, "Caption_Table", plan["table_caption_box"], [plan["table_caption"]],
                    plan["caption_pt"], fonts["minor_latin"], fonts["minor_ea"],
                    colors["muted_slot"], colors["body_hex"],
                    bold=True, align="l", anchor="b", line_spc_pct=110000, space_after_pt=0.0,
                )
            )
            sp_id += 1
        shapes.append(
            _table_xml(
                sp_id, "DataTable", plan["table_box"], plan["tables"][0],
                fonts["minor_latin"], fonts["minor_ea"],
                colors["accent_slot"], colors["body_slot"], colors["body_hex"],
                hdr_text_hex=colors.get("table_hdr_text_hex", "#FFFFFF"),
                font_pt=max(10.0, (plan["body"]["font_pt"] if plan.get("body") else 12.0) - 1.5),
            )
        )
        sp_id += 1

    # 源定位引用行
    if plan.get("source_ref"):
        sr = plan["source_ref"]
        shapes.append(
            _sp_xml(
                sp_id, "SourceRef", sr["bbox"], [f"Source: {sr['text']}"], sr["font_pt"],
                fonts["minor_latin"], fonts["minor_ea"],
                colors["muted_slot"], colors["body_hex"],
                align="l", anchor="b", line_spc_pct=105000, space_after_pt=0.0,
            )
        )
        sp_id += 1

    # 全册统一页脚与页码（封面可关闭）
    if plan.get("show_footer"):
        ftr = plan["footer"]
        if ftr.get("text"):
            shapes.append(
                _sp_xml(
                    sp_id, "Footer", ftr["bbox"], [ftr["text"]], ftr["font_pt"],
                    fonts["minor_latin"], fonts["minor_ea"],
                    colors["muted_slot"], colors["body_hex"],
                    align="l", anchor="ctr", ph_meta=ftr["ph_meta"],
                    line_spc_pct=100000, space_after_pt=0.0,
                )
            )
            sp_id += 1
        nb = plan["slide_num_box"]
        shapes.append(
            _sp_xml(
                sp_id, "SlideNumber", nb["bbox"], [f"{slide_idx} / {total_slides}"], nb["font_pt"],
                fonts["minor_latin"], fonts["minor_ea"],
                colors["muted_slot"], colors["body_hex"],
                align="r", anchor="ctr", ph_meta=nb["ph_meta"],
                line_spc_pct=100000, space_after_pt=0.0,
            )
        )

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:sld xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}" showMasterSp="1">'
        '<p:cSld>'
        '<p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'{"".join(shapes)}'
        '</p:spTree>'
        '</p:cSld>'
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
        '</p:sld>'
    )


def _build_notes_xml(notes_text: str, slide_num: int, latin: str = "Calibri", ea: str = "Noto Sans CJK SC") -> str:
    paras = [ln.strip() for ln in (notes_text or "").splitlines() if ln.strip()] or [""]
    p_xml = "".join(
        f'<a:p><a:r><a:rPr lang="{"zh-CN" if contains_cjk(ln) else "en-US"}" sz="1200">'
        f'<a:latin typeface="{xml_escape(latin, True)}"/><a:ea typeface="{xml_escape(ea, True)}"/></a:rPr>'
        f'<a:t>{xml_escape(ln)}</a:t></a:r></a:p>'
        for ln in paras
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<p:notes xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}">'
        '<p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Slide Image Placeholder"/><p:cNvSpPr><a:spLocks noGrp="1" noRot="1" noChangeAspect="1"/></p:cNvSpPr><p:nvPr><p:ph type="sldImg"/></p:nvPr></p:nvSpPr><p:spPr/></p:sp>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="3" name="Notes Placeholder"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr><p:spPr/>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/>{p_xml}</p:txBody></p:sp>'
        f'<p:sp><p:nvSpPr><p:cNvPr id="4" name="Slide Number"/><p:cNvSpPr/><p:nvPr><p:ph type="sldNum" idx="10"/></p:nvPr></p:nvSpPr><p:spPr/>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="en-US"/><a:t>{slide_num}</a:t></a:r></a:p></p:txBody></p:sp>'
        '</p:spTree></p:cSld>'
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
        '</p:notes>'
    )


def _rel_path(from_part: str, to_part: str) -> str:
    return posixpath.relpath(to_part, posixpath.dirname(from_part))


def _write_deck_openxml(
    template_path: Path,
    out_pptx: Path,
    plans: List[Dict[str, Any]],
    profile: Dict[str, Any],
) -> None:
    """纯标准库 OpenXML 套模写入器：保留母版/版式/主题原字节不变。"""
    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    notes_master_part = profile.get("notes_master_part")

    with zipfile.ZipFile(template_path, "r") as zin:
        # 记录旧幻灯片与旧备注以便干净移除（绝不触碰母版/版式/主题/媒体）
        old_slides = list_slides_in_order(zin)
        drop_parts: set[str] = set()
        drop_rids: set[str] = set()
        for osld in old_slides:
            if osld["rid"]:
                drop_rids.add(osld["rid"])
            if osld["part"]:
                drop_parts.add(osld["part"])
                drop_parts.add(f"ppt/slides/_rels/{Path(osld['part']).name}.rels")
                for rel in parse_rels(zin, osld["part"]):
                    if rel["type"] == REL_TYPE_NOTES and not rel["external"]:
                        drop_parts.add(rel["resolved"])
                        drop_parts.add(f"ppt/notesSlides/_rels/{Path(rel['resolved']).name}.rels")

        existing_pres_rels = parse_rels(zin, "ppt/presentation.xml")
        used_rids = {r["id"] for r in existing_pres_rels if r["id"] not in drop_rids}
        next_rid_num = 1
        def _alloc_rid() -> str:
            nonlocal next_rid_num
            while f"rId{next_rid_num}" in used_rids:
                next_rid_num += 1
            rid = f"rId{next_rid_num}"
            used_rids.add(rid)
            return rid

        # 读取现有媒体避免重名，并对新增图片按 SHA-256 去重
        existing_media = {n for n in zin.namelist() if n.startswith("ppt/media/")}
        media_cache: Dict[str, str] = {}
        new_media_bytes: Dict[str, bytes] = {}
        new_img_exts: set[str] = set()
        media_counter = 1

        def _register_image(path_str: str) -> str:
            nonlocal media_counter
            p = Path(path_str)
            data = p.read_bytes()
            digest = sha256_bytes(data)
            if digest in media_cache:
                return media_cache[digest]
            ext = p.suffix.lower().lstrip(".") or "png"
            if ext not in IMG_CONTENT_TYPES:
                ext = "png"
            while f"ppt/media/adapted_img_{media_counter}.{ext}" in existing_media or f"ppt/media/adapted_img_{media_counter}.{ext}" in new_media_bytes:
                media_counter += 1
            part_name = f"ppt/media/adapted_img_{media_counter}.{ext}"
            media_counter += 1
            media_cache[digest] = part_name
            new_media_bytes[part_name] = data
            new_img_exts.add(ext)
            return part_name

        # 生成新幻灯片 XML、rels 与 notesSlide XML
        new_files: Dict[str, bytes] = {}
        new_pres_rel_tags: List[str] = []
        new_sld_id_tags: List[str] = []
        new_ct_overrides: List[str] = []
        total = len(plans)

        for idx, plan in enumerate(plans, start=1):
            slide_part = f"ppt/slides/slide{idx}.xml"
            slide_rels_part = f"ppt/slides/_rels/slide{idx}.xml.rels"
            pres_rid = _alloc_rid()
            sld_id = 255 + idx
            new_pres_rel_tags.append(
                f'<Relationship Id="{pres_rid}" Type="{REL_TYPE_SLIDE}" Target="slides/slide{idx}.xml"/>'
            )
            new_sld_id_tags.append(f'<p:sldId id="{sld_id}" r:id="{pres_rid}"/>')
            new_ct_overrides.append(
                f'<Override PartName="/{slide_part}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            )

            rel_entries = [
                f'<Relationship Id="rId1" Type="{REL_TYPE_LAYOUT}" Target="{xml_escape(_rel_path(slide_part, plan["layout_part"]), True)}"/>'
            ]
            local_rid = 2
            img_rids: List[str] = []
            for fg in plan.get("figures") or []:
                mpart = _register_image(fg["path"])
                irid = f"rId{local_rid}"
                local_rid += 1
                img_rids.append(irid)
                rel_entries.append(
                    f'<Relationship Id="{irid}" Type="{REL_TYPE_IMAGE}" Target="{xml_escape(_rel_path(slide_part, mpart), True)}"/>'
                )

            if plan.get("notes"):
                notes_part = f"ppt/notesSlides/notesSlide{idx}.xml"
                notes_rels_part = f"ppt/notesSlides/_rels/notesSlide{idx}.xml.rels"
                nrid = f"rId{local_rid}"
                local_rid += 1
                rel_entries.append(
                    f'<Relationship Id="{nrid}" Type="{REL_TYPE_NOTES}" Target="{xml_escape(_rel_path(slide_part, notes_part), True)}"/>'
                )
                n_rels = [
                    f'<Relationship Id="rId1" Type="{REL_TYPE_SLIDE}" Target="{xml_escape(_rel_path(notes_part, slide_part), True)}"/>'
                ]
                if notes_master_part and notes_master_part in zin.namelist():
                    n_rels.append(
                        f'<Relationship Id="rId2" Type="{REL_TYPE_NOTES_MASTER}" Target="{xml_escape(_rel_path(notes_part, notes_master_part), True)}"/>'
                    )
                new_files[notes_part] = _build_notes_xml(
                    plan["notes"], idx, plan["fonts"]["minor_latin"], plan["fonts"]["minor_ea"]
                ).encode("utf-8")
                new_files[notes_rels_part] = (
                    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    f'<Relationships xmlns="{NS["rel"]}">{"".join(n_rels)}</Relationships>'
                ).encode("utf-8")
                new_ct_overrides.append(
                    f'<Override PartName="/{notes_part}" ContentType="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml"/>'
                )

            new_files[slide_part] = _build_slide_xml(plan, img_rids, idx, total).encode("utf-8")
            new_files[slide_rels_part] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<Relationships xmlns="{NS["rel"]}">{"".join(rel_entries)}</Relationships>'
            ).encode("utf-8")

        # 精准拼接更新 presentation.xml（保留原有前缀、mc:Ignorable 与 sldMasterIdLst）
        pres_xml = zin.read("ppt/presentation.xml").decode("utf-8")
        new_lst = f'<p:sldIdLst>{"".join(new_sld_id_tags)}</p:sldIdLst>'
        if re.search(r"<p:sldIdLst\b[^>]*>.*?</p:sldIdLst>", pres_xml, flags=re.S):
            pres_xml = re.sub(r"<p:sldIdLst\b[^>]*>.*?</p:sldIdLst>", new_lst, pres_xml, count=1, flags=re.S)
        elif re.search(r"<p:sldIdLst\s*/>", pres_xml):
            pres_xml = re.sub(r"<p:sldIdLst\s*/>", new_lst, pres_xml, count=1)
        elif "</p:sldMasterIdLst>" in pres_xml:
            pres_xml = pres_xml.replace("</p:sldMasterIdLst>", "</p:sldMasterIdLst>" + new_lst, 1)
        else:
            pres_xml = pres_xml.replace("</p:presentation>", new_lst + "</p:presentation>", 1)

        # 精准更新 presentation.xml.rels（兼容自闭合与成对标签）
        pres_rels_xml = zin.read("ppt/_rels/presentation.xml.rels").decode("utf-8")
        for rid in drop_rids:
            pres_rels_xml = re.sub(
                rf'<Relationship\b[^>]*\bId="{re.escape(rid)}"[^>]*(?:/>|>\s*</Relationship>)\s*',
                "", pres_rels_xml, flags=re.S,
            )
        pres_rels_xml = pres_rels_xml.replace("</Relationships>", "".join(new_pres_rel_tags) + "</Relationships>", 1)

        # 精准更新 [Content_Types].xml
        ct_xml = zin.read("[Content_Types].xml").decode("utf-8")
        for dp in drop_parts:
            if dp.endswith(".xml") and "/_rels/" not in dp:
                ct_xml = re.sub(
                    rf'<Override\b[^>]*\bPartName="/{re.escape(dp)}"[^>]*(?:/>|>\s*</Override>)\s*',
                    "", ct_xml, flags=re.I | re.S,
                )
        existing_exts = {m.group(1).lower() for m in re.finditer(r'<Default\b[^>]*\bExtension="([^"]+)"', ct_xml, flags=re.I)}
        new_defaults = [
            f'<Default Extension="{ext}" ContentType="{IMG_CONTENT_TYPES[ext]}"/>'
            for ext in sorted(new_img_exts)
            if ext not in existing_exts
        ]
        ct_xml = ct_xml.replace("</Types>", "".join(new_defaults) + "".join(new_ct_overrides) + "</Types>", 1)

        # 写回目标 ZIP（模板其余部件原样 byte-for-byte 复制！）
        with zipfile.ZipFile(out_pptx, "w", compression=zipfile.ZIP_DEFLATED) as zout:
            for info in zin.infolist():
                name = info.filename
                if name in drop_parts or name in new_files or name in new_media_bytes:
                    continue
                if name == "ppt/presentation.xml":
                    zout.writestr(info, pres_xml.encode("utf-8"))
                elif name == "ppt/_rels/presentation.xml.rels":
                    zout.writestr(info, pres_rels_xml.encode("utf-8"))
                elif name == "[Content_Types].xml":
                    zout.writestr(info, ct_xml.encode("utf-8"))
                else:
                    zout.writestr(info, zin.read(name))
            for name, data in sorted(new_media_bytes.items()):
                zout.writestr(name, data)
            for name, data in sorted(new_files.items()):
                zout.writestr(name, data)


# -------------------- 可选 python-pptx 写入通道 --------------------

def _restore_untouched_template_parts(template_path: Path, out_pptx: Path) -> List[str]:
    """确保 python-pptx 保存后母版/版式/主题原字节零漂移，返回被还原的 part 名。"""
    restored: List[str] = []
    tpl_parts: Dict[str, bytes] = {}
    with zipfile.ZipFile(template_path, "r") as zt:
        for name in zt.namelist():
            if (
                (name.startswith("ppt/slideMasters/") or name.startswith("ppt/slideLayouts/") or name.startswith("ppt/theme/"))
                and name.endswith(".xml")
                and "/_rels/" not in name
            ):
                tpl_parts[name] = zt.read(name)
    with zipfile.ZipFile(out_pptx, "r") as zo:
        for name, orig in tpl_parts.items():
            if name in zo.namelist() and sha256_bytes(zo.read(name)) != sha256_bytes(orig):
                restored.append(name)
    if not restored:
        return []
    tmp_out = out_pptx.with_suffix(".tmp_restore.pptx")
    with zipfile.ZipFile(out_pptx, "r") as zin, zipfile.ZipFile(tmp_out, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            if info.filename in restored:
                zout.writestr(info, tpl_parts[info.filename])
            else:
                zout.writestr(info, zin.read(info.filename))
    tmp_out.replace(out_pptx)
    return restored


def _write_deck_python_pptx(
    template_path: Path,
    out_pptx: Path,
    plans: List[Dict[str, Any]],
) -> List[str]:
    """使用 python-pptx 在原始模板上真实继承版式写入（严格 OOXML 顺序、原生表格、清理残留占位符）。"""
    from pptx import Presentation  # type: ignore
    from pptx.dml.color import RGBColor  # type: ignore
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore
    from pptx.oxml.ns import qn  # type: ignore
    from pptx.oxml.xmlchemy import OxmlElement  # type: ignore
    from pptx.util import Emu, Pt  # type: ignore

    prs = Presentation(str(template_path))
    # 清空旧示例页但保留母版/版式/主题
    sld_id_lst = prs.slides._sldIdLst
    for sld_id in list(sld_id_lst):
        rid = sld_id.get(qn("r:id"))
        if rid:
            try:
                prs.part.drop_rel(rid)
            except Exception:
                pass
        sld_id_lst.remove(sld_id)

    layout_map = {}
    for lo in prs.slide_layouts:
        try:
            part_name = str(lo.part.partname).lstrip("/")
        except Exception:
            part_name = lo.name
        layout_map[part_name] = lo

    # DrawingML CT_TextCharacterProperties 合法子元素顺序锚点
    _AFTER_FILL_TAGS = {
        qn("a:effectLst"), qn("a:effectDag"), qn("a:highlight"),
        qn("a:uLnTx"), qn("a:uLn"), qn("a:uFillTx"), qn("a:uFill"),
        qn("a:latin"), qn("a:ea"), qn("a:cs"), qn("a:sym"),
        qn("a:hlinkClick"), qn("a:hlinkMouseOver"), qn("a:rtl"), qn("a:extLst"),
    }
    _AFTER_LATIN_TAGS = {
        qn("a:cs"), qn("a:sym"), qn("a:hlinkClick"), qn("a:hlinkMouseOver"),
        qn("a:rtl"), qn("a:extLst"),
    }
    _FILL_TAGS = {qn("a:noFill"), qn("a:solidFill"), qn("a:gradFill"), qn("a:blipFill"), qn("a:pattFill"), qn("a:grpFill")}

    def _style_run(
        run: Any, font_pt: float, latin: str, ea: str, slot: str,
        direct_hex: Optional[str], bold: bool, text_for_lang: str = "",
    ) -> None:
        run.font.size = Pt(font_pt)
        run.font.bold = bold
        rPr = run._r.get_or_add_rPr()
        rPr.set("lang", "zh-CN" if contains_cjk(text_for_lang or run.text or "") else "en-US")
        rPr.set("dirty", "0")

        # 清理旧填充与旧字体节点，杜绝重复节点与顺序违规
        for child in list(rPr):
            if child.tag in _FILL_TAGS or child.tag in (qn("a:latin"), qn("a:ea")):
                rPr.remove(child)

        # 1) 插入 a:solidFill（严格位于 a:ln 之后、a:latin/a:ea 之前）
        sf = OxmlElement("a:solidFill")
        if direct_hex:
            hx = direct_hex.lstrip("#").upper()
            srgb = OxmlElement("a:srgbClr")
            srgb.set("val", hx)
            sf.append(srgb)
        else:
            sc = OxmlElement("a:schemeClr")
            sc.set("val", slot)
            sf.append(sc)

        ln_el = rPr.find(qn("a:ln"))
        if ln_el is not None:
            rPr.insert(list(rPr).index(ln_el) + 1, sf)
        else:
            insert_idx = 0
            for ci, ch in enumerate(list(rPr)):
                if ch.tag in _AFTER_FILL_TAGS:
                    insert_idx = ci
                    break
                insert_idx = ci + 1
            rPr.insert(insert_idx, sf)

        # 2) 按顺序插入 a:latin 与 a:ea（严格位于 a:cs/a:sym/a:hlinkClick 之前）
        latin_el = OxmlElement("a:latin")
        latin_el.set("typeface", latin)
        ea_el = OxmlElement("a:ea")
        ea_el.set("typeface", ea)
        pos = len(list(rPr))
        for ci, ch in enumerate(list(rPr)):
            if ch.tag in _AFTER_LATIN_TAGS:
                pos = ci
                break
        rPr.insert(pos, latin_el)
        rPr.insert(pos + 1, ea_el)

    def _set_tf_defaults(tf: Any, anchor: Any, l_emu: int = 91440, r_emu: int = 91440, t_emu: int = 45720, b_emu: int = 45720) -> None:
        tf.word_wrap = True
        tf.vertical_anchor = anchor
        tf.margin_left = Emu(l_emu)
        tf.margin_right = Emu(r_emu)
        tf.margin_top = Emu(t_emu)
        tf.margin_bottom = Emu(b_emu)

    def _set_para_spacing_and_bullet(p: Any, line_spc_pct: int, space_after_pt: float, bullet: bool) -> None:
        pPr = p._p.get_or_add_pPr()
        for tag in (qn("a:lnSpc"), qn("a:spcAft"), qn("a:buNone"), qn("a:buChar"), qn("a:buAutoNum")):
            old = pPr.find(tag)
            if old is not None:
                pPr.remove(old)
        ln_spc = OxmlElement("a:lnSpc")
        spc_pct = OxmlElement("a:spcPct")
        spc_pct.set("val", str(line_spc_pct))
        ln_spc.append(spc_pct)
        pPr.append(ln_spc)
        spc_aft = OxmlElement("a:spcAft")
        spc_pts = OxmlElement("a:spcPts")
        spc_pts.set("val", str(int(round(space_after_pt * 100))))
        spc_aft.append(spc_pts)
        pPr.append(spc_aft)
        if bullet:
            pPr.set("marL", "228600")
            pPr.set("indent", "-171450")
            bu = OxmlElement("a:buChar")
            bu.set("char", "•")
            pPr.append(bu)
        else:
            pPr.append(OxmlElement("a:buNone"))

    def _ph_type_aliases(pt: str) -> set[str]:
        if pt in ("ctrTitle", "title"):
            return {"ctrTitle", "title"}
        if pt in ("body", "obj"):
            return {"body", "obj"}
        return {pt} if pt else set()

    total = len(plans)
    for idx, plan in enumerate(plans, start=1):
        lo = layout_map.get(plan["layout_part"]) or prs.slide_layouts[0]
        slide = prs.slides.add_slide(lo)
        fonts, colors = plan["fonts"], plan["colors"]
        claimed_ids: set[int] = set()

        def _get_or_box(ph_meta: Optional[Dict[str, Any]], bbox: Dict[str, int]) -> Any:
            if ph_meta:
                want_idx = str(ph_meta["ph_idx"]) if ph_meta.get("ph_idx") is not None else None
                want_aliases = _ph_type_aliases(str(ph_meta.get("ph_type") or ""))
                cand_match = None
                # 1) 优先按 idx 精确匹配（跳过已占用）
                if want_idx is not None:
                    for shp in slide.placeholders:
                        if shp.shape_id in claimed_ids:
                            continue
                        try:
                            if str(shp.placeholder_format.idx) == want_idx:
                                cand_match = shp
                                break
                        except Exception:
                            continue
                # 2) idx 为空或未命中时按占位符 type 语义匹配
                if cand_match is None and want_aliases:
                    for shp in slide.placeholders:
                        if shp.shape_id in claimed_ids:
                            continue
                        ph_el = shp._element.find(f".//{qn('p:nvPr')}/{qn('p:ph')}")
                        st = ph_el.attrib.get("type", "") or "body" if ph_el is not None else ""
                        if st in want_aliases:
                            cand_match = shp
                            break
                if cand_match is not None:
                    claimed_ids.add(cand_match.shape_id)
                    cand_match.left = Emu(bbox["x"])
                    cand_match.top = Emu(bbox["y"])
                    cand_match.width = Emu(bbox["cx"])
                    cand_match.height = Emu(bbox["cy"])
                    return cand_match
            shp = slide.shapes.add_textbox(Emu(bbox["x"]), Emu(bbox["y"]), Emu(bbox["cx"]), Emu(bbox["cy"]))
            claimed_ids.add(shp.shape_id)
            return shp

        # 标题
        t = plan["title"]
        t_shp = _get_or_box(t["ph_meta"], t["bbox"])
        t_shp.name = "Title"
        tf = t_shp.text_frame
        tf.clear()
        _set_tf_defaults(tf, MSO_ANCHOR.MIDDLE if plan["role"] == "cover" else MSO_ANCHOR.BOTTOM)
        p0 = tf.paragraphs[0]
        p0.alignment = PP_ALIGN.CENTER if plan["role"] == "cover" else PP_ALIGN.LEFT
        _set_para_spacing_and_bullet(p0, 115000, 0.0, bullet=False)
        r0 = p0.add_run()
        r0.text = t["text"]
        _style_run(r0, t["font_pt"], fonts["major_latin"], fonts["major_ea"], colors["title_slot"], colors["title_hex"], True, t["text"])

        if plan.get("subtitle"):
            sub = plan["subtitle"]
            s_shp = _get_or_box(sub["ph_meta"], sub["bbox"])
            s_shp.name = "Subtitle"
            stf = s_shp.text_frame
            stf.clear()
            _set_tf_defaults(stf, MSO_ANCHOR.TOP)
            sp0 = stf.paragraphs[0]
            sp0.alignment = PP_ALIGN.CENTER if plan["role"] == "cover" else PP_ALIGN.LEFT
            _set_para_spacing_and_bullet(sp0, 120000, 4.0, bullet=False)
            sr0 = sp0.add_run()
            sr0.text = sub["text"]
            _style_run(sr0, sub["font_pt"], fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["body_hex"], False, sub["text"])

        if plan.get("body"):
            bd = plan["body"]
            b_shp = _get_or_box(bd["ph_meta"], bd["bbox"])
            b_shp.name = "Body"
            btf = b_shp.text_frame
            btf.clear()
            _set_tf_defaults(btf, MSO_ANCHOR.TOP)
            for bi, line in enumerate(bd["bullets"]):
                bp = btf.paragraphs[0] if bi == 0 else btf.add_paragraph()
                bp.alignment = PP_ALIGN.LEFT
                _set_para_spacing_and_bullet(bp, 126000, 6.0, bullet=True)
                br = bp.add_run()
                br.text = line
                _style_run(br, bd["font_pt"], fonts["minor_latin"], fonts["minor_ea"], colors["body_slot"], colors["body_hex"], False, line)

        for fg in plan.get("figures") or []:
            fit = fg["fit"]
            pic = slide.shapes.add_picture(fg["path"], Emu(fit["x"]), Emu(fit["y"]), width=Emu(fit["cx"]), height=Emu(fit["cy"]))
            pic.name = f"Figure_{fg.get('id') or idx}"
            c_nv = pic._element.find(f"./{qn('p:nvPicPr')}/{qn('p:cNvPr')}")
            if c_nv is not None and fg.get("caption"):
                c_nv.set("descr", fg["caption"])
            c_nv_pic = pic._element.find(f"./{qn('p:nvPicPr')}/{qn('p:cNvPicPr')}")
            if c_nv_pic is not None and c_nv_pic.find(qn("a:picLocks")) is None:
                lk = OxmlElement("a:picLocks")
                lk.set("noChangeAspect", "1")
                c_nv_pic.append(lk)
            claimed_ids.add(pic.shape_id)
            if fg.get("caption") and fg.get("caption_box"):
                cb = fg["caption_box"]
                c_shp = slide.shapes.add_textbox(Emu(cb["x"]), Emu(cb["y"]), Emu(cb["cx"]), Emu(cb["cy"]))
                c_shp.name = f"Caption_{fg.get('id') or idx}"
                ctf = c_shp.text_frame
                ctf.clear()
                _set_tf_defaults(ctf, MSO_ANCHOR.TOP, 45720, 45720, 22860, 22860)
                cp = ctf.paragraphs[0]
                cp.alignment = PP_ALIGN.CENTER
                _set_para_spacing_and_bullet(cp, 115000, 0.0, bullet=False)
                cr = cp.add_run()
                cr.text = fg["caption"]
                _style_run(cr, plan["caption_pt"], fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["body_hex"], False, fg["caption"])

        # 原生表格写入（修复 v1 python-pptx 静默丢表 bug！）
        if plan.get("tables") and plan.get("table_box"):
            if plan.get("table_caption") and plan.get("table_caption_box"):
                tcb = plan["table_caption_box"]
                tc_shp = slide.shapes.add_textbox(Emu(tcb["x"]), Emu(tcb["y"]), Emu(tcb["cx"]), Emu(tcb["cy"]))
                tc_shp.name = "Caption_Table"
                tctf = tc_shp.text_frame
                tctf.clear()
                _set_tf_defaults(tctf, MSO_ANCHOR.BOTTOM, 45720, 45720, 0, 22860)
                tcp = tctf.paragraphs[0]
                tcp.alignment = PP_ALIGN.LEFT
                tcr = tcp.add_run()
                tcr.text = plan["table_caption"]
                _style_run(tcr, plan["caption_pt"], fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["body_hex"], True, plan["table_caption"])

            tb_data = plan["tables"][0]
            headers = [str(h) for h in (tb_data.get("headers") or [])]
            rows = [[str(c) for c in r] for r in (tb_data.get("rows") or [])]
            ncols = max([len(headers)] + [len(r) for r in rows] + [1])
            nrows = (1 if headers else 0) + len(rows)
            if nrows > 0:
                tbb = plan["table_box"]
                row_h = max(int(0.32 * EMU_PER_INCH), tbb["cy"] // nrows)
                tbl_gf = slide.shapes.add_table(nrows, ncols, Emu(tbb["x"]), Emu(tbb["y"]), Emu(tbb["cx"]), Emu(row_h * nrows))
                tbl_gf.name = "DataTable"
                tbl = tbl_gf.table
                tb_font_pt = max(10.0, min(12.5, (plan["body"]["font_pt"] if plan.get("body") else 12.0) - 1.5))
                all_rows = ([headers] if headers else []) + rows
                for ri, rvals in enumerate(all_rows):
                    is_hdr = bool(headers) and ri == 0
                    tbl.rows[ri].height = Emu(row_h)
                    for ci in range(ncols):
                        val = rvals[ci] if ci < len(rvals) else ""
                        cell = tbl.cell(ri, ci)
                        cell.margin_left = Emu(63500)
                        cell.margin_right = Emu(63500)
                        cell.margin_top = Emu(31750)
                        cell.margin_bottom = Emu(31750)
                        if is_hdr:
                            cell.fill.solid()
                            hx = colors.get("accent_hex", "#134074").lstrip("#").upper()
                            cell.fill.fore_color.rgb = RGBColor(int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
                        else:
                            cell.fill.background()
                        ctf = cell.text_frame
                        ctf.clear()
                        ctf.word_wrap = True
                        cp = ctf.paragraphs[0]
                        cp.alignment = PP_ALIGN.CENTER
                        cr = cp.add_run()
                        cr.text = val
                        _style_run(
                            cr, tb_font_pt, fonts["minor_latin"], fonts["minor_ea"],
                            colors["body_slot"],
                            colors.get("table_hdr_text_hex", "#FFFFFF") if is_hdr else colors["body_hex"],
                            is_hdr, val,
                        )

        if plan.get("source_ref"):
            sr = plan["source_ref"]
            sb = sr["bbox"]
            sr_shp = slide.shapes.add_textbox(Emu(sb["x"]), Emu(sb["y"]), Emu(sb["cx"]), Emu(sb["cy"]))
            sr_shp.name = "SourceRef"
            srtf = sr_shp.text_frame
            srtf.clear()
            _set_tf_defaults(srtf, MSO_ANCHOR.BOTTOM, 45720, 45720, 0, 0)
            srun = srtf.paragraphs[0].add_run()
            sr_txt = f"Source: {sr['text']}"
            srun.text = sr_txt
            _style_run(srun, sr["font_pt"], fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["body_hex"], False, sr_txt)

        if plan.get("show_footer"):
            ftr = plan["footer"]
            if ftr.get("text"):
                f_shp = _get_or_box(ftr["ph_meta"], ftr["bbox"])
                f_shp.name = "Footer"
                ftf = f_shp.text_frame
                ftf.clear()
                _set_tf_defaults(ftf, MSO_ANCHOR.MIDDLE, 45720, 45720, 0, 0)
                fp0 = ftf.paragraphs[0]
                fp0.alignment = PP_ALIGN.LEFT
                fr = fp0.add_run()
                fr.text = ftr["text"]
                _style_run(fr, ftr["font_pt"], fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["body_hex"], False, ftr["text"])
            nb = plan["slide_num_box"]
            n_shp = _get_or_box(nb["ph_meta"], nb["bbox"])
            n_shp.name = "SlideNumber"
            ntf = n_shp.text_frame
            ntf.clear()
            _set_tf_defaults(ntf, MSO_ANCHOR.MIDDLE, 45720, 45720, 0, 0)
            np0 = ntf.paragraphs[0]
            np0.alignment = PP_ALIGN.RIGHT
            nr = np0.add_run()
            ntxt = f"{idx} / {total}"
            nr.text = ntxt
            _style_run(nr, nb["font_pt"], fonts["minor_latin"], fonts["minor_ea"], colors["muted_slot"], colors["body_hex"], False, ntxt)

        # 移除未认领的克隆空占位符（仅当前 slide.xml，绝不修改 slideLayout！）
        sp_tree = slide.shapes._spTree
        for shp in list(slide.placeholders):
            if shp.shape_id not in claimed_ids:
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
    """执行真实套模并生成完整 adaptation_manifest 记录。"""
    if profile is None:
        profile = inspect_template(template_path)

    tpl_sha_before = sha256_file(template_path)
    meta = content_data.get("metadata") or {}
    footer_text = str(meta.get("footer_text") or meta.get("title") or "Academic Presentation").strip()
    slides_raw = content_data.get("slides") or []
    if not slides_raw:
        raise ValueError("输入内容不含任何幻灯片页")

    # 统一探测本机可用拉丁/东亚双字体（模板未声明或本机缺失时诚实记录替代映射）
    theme_fonts = (profile.get("primary_theme") or {}).get("fonts") or {"major": {}, "minor": {}}
    font_method, font_tokens = discover_installed_fonts()
    resolved_font_pack = select_font_pair(theme_fonts, method=font_method, installed_tokens=font_tokens, substitute_missing=True)

    plans: List[Dict[str, Any]] = []
    all_devs: List[Dict[str, Any]] = []
    for sub in resolved_font_pack.get("substitutions") or []:
        all_devs.append(
            {
                "slide": 0,
                "category": "font_substitution",
                "severity": "info" if sub["reason"] == "template_empty" else "warning",
                "message": f"字体槽位 {sub['slot']}: {sub['from']} -> {sub['to']} ({sub['reason']})",
            }
        )

    cur_num = 1
    for sd in slides_raw:
        sub_plans, sub_devs = _compute_slide_plan(
            sd, cur_num, len(slides_raw), profile, footer_text,
            allow_split=allow_split, resolved_font_pack=resolved_font_pack,
        )
        plans.extend(sub_plans)
        all_devs.extend(sub_devs)
        cur_num += len(sub_plans)

    # 重排最终连续页号
    for i, p in enumerate(plans, start=1):
        p["slide_num"] = i

    has_pptx = importlib.util.find_spec("pptx") is not None
    chosen = engine
    if chosen == "auto":
        chosen = "python-pptx" if has_pptx else "openxml"
    elif chosen == "python-pptx" and not has_pptx:
        raise RuntimeError("请求 --engine python-pptx，但环境未安装 python-pptx")

    restored_parts: List[str] = []
    if chosen == "python-pptx":
        try:
            restored_parts = _write_deck_python_pptx(template_path, out_pptx, plans)
            if restored_parts:
                all_devs.append(
                    {
                        "slide": 0,
                        "category": "template_bytes_restored",
                        "severity": "info",
                        "message": f"python-pptx 重写序列化了 {len(restored_parts)} 个未改动的母版/版式/主题 XML，已按原字节还原以确保 SHA-256 严格一致",
                    }
                )
        except Exception as exc:
            if engine == "auto":
                all_devs.append(
                    {
                        "slide": 0,
                        "category": "engine_fallback",
                        "severity": "warning",
                        "message": f"python-pptx 写入异常（{exc}），自动切纯标准库 OpenXML 通道",
                    }
                )
                chosen = "openxml"
                _write_deck_openxml(template_path, out_pptx, plans, profile)
            else:
                raise
    else:
        _write_deck_openxml(template_path, out_pptx, plans, profile)

    input_hashes: Dict[str, str] = {template_path.name: tpl_sha_before}
    if case_json_path and case_json_path.is_file():
        input_hashes[case_json_path.name] = sha256_file(case_json_path)
    for sp in source_paths or []:
        if sp.is_file() and sp.name not in input_hashes:
            input_hashes[sp.name] = sha256_file(sp)

    manifest: Dict[str, Any] = {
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
        "adaptation_deviations": all_devs,
        "slides": [
            {
                "slide_num": p["slide_num"],
                "role": p["role"],
                "layout_part": p["layout_part"],
                "layout_name": p["layout_name"],
                "layout_fallback": p["layout_fallback"],
                "title": p["title"]["text"],
                "title_pt": p["title"]["font_pt"],
                "body_pt": p["body"]["font_pt"] if p.get("body") else None,
                "caption_pt": p["caption_pt"],
                "footer_pt": p["footer"]["font_pt"],
                "show_footer": p["show_footer"],
                "figure_ids": [fg["id"] for fg in p.get("figures") or [] if fg.get("id")],
                "figure_fits": [
                    {
                        "id": fg["id"],
                        "file": Path(fg["path"]).name,
                        "src_size": [fg["src_w"], fg["src_h"]],
                        "distortion_pct": fg["fit"]["distortion_pct"],
                        "mode": fg["fit"]["mode"],
                    }
                    for fg in p.get("figures") or []
                ],
                "source_ref": p["source_ref"]["text"] if p.get("source_ref") else "",
                "evidence_ids": p.get("evidence_ids") or [],
            }
            for p in plans
        ],
    }
    return manifest


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="将内容 JSON/MD 或旧 .pptx 真实套入指定模板")
    parser.add_argument("--template", required=True, help="目标 .pptx 模板路径")
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--content", help="内容映射文件（.json 或 .md）")
    src.add_argument("--source-pptx", help="待迁移的旧版草稿 .pptx")
    parser.add_argument("--profile", help="可选：inspect_template.py 生成的 template_profile.json")
    parser.add_argument("--case-json", help="可选：/input/case.json 路径")
    parser.add_argument("--out-pptx", required=True, help="输出适配后的 .pptx 路径")
    parser.add_argument("--manifest", required=True, help="输出 adaptation_manifest.json 路径")
    parser.add_argument("--engine", choices=["auto", "openxml", "python-pptx"], default="auto")
    parser.add_argument("--no-split", action="store_true", help="禁止溢出自动续页（用于锁定页数场景）")
    args = parser.parse_args(argv)

    tpl_path = Path(args.template)
    profile = read_json(args.profile) if args.profile else None
    source_paths: List[Path] = []

    with tempfile.TemporaryDirectory(prefix="ppt_adapt_") as tmpd:
        if args.content:
            cp = Path(args.content)
            source_paths.append(cp)
            if cp.suffix.lower() in (".md", ".markdown"):
                content = load_content_markdown(cp)
            else:
                content = load_content_json(cp)
        else:
            sp = Path(args.source_pptx)
            source_paths.append(sp)
            content = extract_content_from_pptx(sp, Path(tmpd) / "extracted_media")

        manifest = adapt_deck(
            template_path=tpl_path,
            content_data=content,
            out_pptx=Path(args.out_pptx),
            profile=profile,
            engine=args.engine,
            allow_split=not args.no_split,
            case_json_path=Path(args.case_json) if args.case_json else None,
            source_paths=source_paths,
        )

    write_json(args.manifest, manifest)
    print(
        f"[adapt_deck] ok: engine={manifest['engine_used']}, slides={manifest['slide_count']}, "
        f"deviations={len(manifest['adaptation_deviations'])}, out={Path(args.out_pptx).name}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
