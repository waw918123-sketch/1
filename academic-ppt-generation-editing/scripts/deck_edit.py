#!/usr/bin/env python3
"""精准局部编辑引擎（支持自动版本快照、字节级保留未编辑页与母版、一键回退）。

支持的声明式操作 (edit_ops.json)：
- replace_text          精确替换目标页文本（支持跨 run 段落替换）
- compress_bullets      压缩要点数量/字数，硬性保留科学数字、单位与图表引用
- update_notes          替换目标页演讲备注
- expand_notes          追加或扩展目标页演讲备注
- retarget_audience     按受众（导师/评审/同行/公众）改写备注叙事重点与导语
- reorder_slides        仅调整 presentation.xml 的 sldIdLst 顺序，不改任何 slide XML
- add_slide             新增独立 slideM.xml + notesSlideM.xml，不碰既有页
- delete_slide          移除目标页引用及孤立部件，不碰其余页
- update_chart_caption  仅更新图注与清单说明，严禁改写图表序列或臆造重绘
- swap_image_keep_aspect 替换图片并按真实像素比例居中缩放，防拉伸防裁切
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_io import (
    NS,
    PROTECTED_PREFIXES,
    REL_TYPE_NOTES,
    REL_TYPE_SLIDE,
    atomic_write_json,
    detect_cjk_and_latin_fonts,
    ensure_run_fonts,
    extract_citations,
    extract_numeric_tokens,
    parse_pptx,
    read_image_dimensions,
    resolve_part_target,
    safe_read_json,
    sha256_bytes,
    sha256_file,
    utc_now_iso,
    validate_pptx_integrity,
)

for _pfx, _uri in (
    ("a", NS["a"]),
    ("r", NS["r"]),
    ("p", NS["p"]),
    ("c", NS["c"]),
    ("mc", "http://schemas.openxmlformats.org/markup-compatibility/2006"),
    ("p14", "http://schemas.microsoft.com/office/powerpoint/2010/main"),
    ("a14", "http://schemas.microsoft.com/office/drawing/2010/main"),
):
    ET.register_namespace(_pfx, _uri)

AUDIENCE_PROFILES: dict[str, dict[str, str]] = {
    "advisor": {
        "label": "导师",
        "focus": "聚焦研究进展、关键卡点、阶段结论与下一步实验计划",
        "prompt": "汇报重点：说明相比上一阶段推进了哪些可核验结论、当前存在何种不确定性及需导师拍板的选择。",
    },
    "reviewer": {
        "label": "评审专家",
        "focus": "聚焦证据链完备性、对照基线公平性、统计显著性、适用边界与潜在质疑",
        "prompt": "答辩重点：提前回应样本量、对照条件、外推限制与图表来源，确保每个定量结论均可回查原文。",
    },
    "peer": {
        "label": "同行",
        "focus": "聚焦方法创新细节、实验设计差异、可复现参数与领域对比",
        "prompt": "交流重点：突出关键参数/机制差异及可复跑口径，主动列出与现有工作的边界。",
    },
    "public": {
        "label": "公众/跨学科",
        "focus": "聚焦核心问题直觉、主要发现意义与避免过度专业缩写",
        "prompt": "讲解重点：先解释术语直觉，再呈现关键数量级结果与现实意义，保持数字精确不夸大。",
    },
}

AUDIENCE_ALIAS = {
    "advisor": "advisor",
    "导师": "advisor",
    "reviewer": "reviewer",
    "评审": "reviewer",
    "评审专家": "reviewer",
    "答辩评委": "reviewer",
    "peer": "peer",
    "同行": "peer",
    "专家同行": "peer",
    "public": "public",
    "公众": "public",
    "跨学科": "public",
}

MIME_BY_EXT = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "bmp": "image/bmp",
}


def _xml_bytes(root: ET.Element) -> bytes:
    return b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + ET.tostring(root, encoding="utf-8")


def _default_ns_xml_bytes(root: ET.Element, default_ns: str) -> bytes:
    """无全局副作用地将单一默认命名空间 XML（.rels / Content_Types）序列化为无前缀合法字节串。"""
    from xml.sax.saxutils import quoteattr

    root_tag = root.tag.split("}", 1)[-1]
    parts = [f"<{root_tag} xmlns={quoteattr(default_ns)}>"]
    for child in root:
        ctag = child.tag.split("}", 1)[-1]
        attrs = " ".join(f"{k.split('}', 1)[-1]}={quoteattr(v)}" for k, v in child.attrib.items())
        parts.append(f"<{ctag} {attrs}/>" if attrs else f"<{ctag}/>")
    parts.append(f"</{root_tag}>")
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n' + "".join(parts)).encode("utf-8")


def _has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" or "\u3000" <= ch <= "\u303f" or "\uff00" <= ch <= "\uffef" for ch in text)


def _apply_run_fonts(r_pr: ET.Element, override: bool = False) -> None:
    fi = detect_cjk_and_latin_fonts()
    ensure_run_fonts(r_pr, latin_font=fi["latin_font"], cjk_font=fi["cjk_font"], override=override)


def _next_rid(rels_root: ET.Element) -> str:
    used = set()
    for rel in rels_root:
        rid = rel.attrib.get("Id", "")
        if rid.startswith("rId") and rid[3:].isdigit():
            used.add(int(rid[3:]))
    n = max(used, default=0) + 1
    return f"rId{n}"


def _next_part_num(existing_names: set[str], prefix: str, suffix: str) -> int:
    pat = re.compile(rf"^{re.escape(prefix)}(\d+){re.escape(suffix)}$")
    nums = [int(m.group(1)) for name in existing_names if (m := pat.match(name))]
    return max(nums, default=0) + 1


def _next_shape_id(sp_tree: ET.Element) -> int:
    nums = []
    for el in sp_tree.findall(f".//{{{NS['p']}}}cNvPr"):
        sid = el.attrib.get("id", "")
        if sid.isdigit():
            nums.append(int(sid))
    return max(nums, default=1) + 1


def _ensure_content_type(ct_bytes: bytes, part_name: str | None = None, content_type: str | None = None, default_ext: str | None = None, default_mime: str | None = None) -> bytes:
    root = ET.fromstring(ct_bytes)
    changed = False
    if default_ext and default_mime:
        exists = any(
            el.attrib.get("Extension", "").lower() == default_ext.lower()
            for el in root.findall(f"{{{NS['ct']}}}Default")
        )
        if not exists:
            el = ET.Element(f"{{{NS['ct']}}}Default", {"Extension": default_ext.lower(), "ContentType": default_mime})
            root.insert(0, el)
            changed = True
    if part_name and content_type:
        norm = "/" + part_name.lstrip("/")
        exists = any(
            el.attrib.get("PartName", "") == norm
            for el in root.findall(f"{{{NS['ct']}}}Override")
        )
        if not exists:
            ET.SubElement(root, f"{{{NS['ct']}}}Override", {"PartName": norm, "ContentType": content_type})
            changed = True
    return _default_ns_xml_bytes(root, NS["ct"]) if changed else ct_bytes


def _remove_content_type_override(ct_bytes: bytes, part_name: str) -> bytes:
    root = ET.fromstring(ct_bytes)
    norm = "/" + part_name.lstrip("/")
    for el in list(root.findall(f"{{{NS['ct']}}}Override")):
        if el.attrib.get("PartName", "") == norm:
            root.remove(el)
    return _default_ns_xml_bytes(root, NS["ct"])


def _get_slide_entries(pres_bytes: bytes, pres_rels_bytes: bytes) -> list[dict[str, Any]]:
    pres_root = ET.fromstring(pres_bytes)
    rels_root = ET.fromstring(pres_rels_bytes)
    rid_map = {el.attrib.get("Id", ""): el.attrib.get("Target", "") for el in rels_root}
    sld_id_lst = pres_root.find(f"{{{NS['p']}}}sldIdLst")
    entries: list[dict[str, Any]] = []
    if sld_id_lst is not None:
        for idx, el in enumerate(sld_id_lst.findall(f"{{{NS['p']}}}sldId"), start=1):
            rid = el.attrib.get(f"{{{NS['r']}}}id", "")
            sld_id = el.attrib.get("id", "")
            target = rid_map.get(rid, "")
            part = resolve_part_target("ppt/_rels/presentation.xml.rels", target) if target else ""
            entries.append({"index": idx, "slide_id": sld_id, "rid": rid, "part": part})
    return entries


def _resolve_target_slide(entries: list[dict[str, Any]], op: dict[str, Any]) -> dict[str, Any]:
    if op.get("slide_id") is not None:
        sid = str(op["slide_id"])
        for e in entries:
            if e["slide_id"] == sid:
                return e
        raise ValueError(f"未找到 slide_id={sid}")
    if op.get("slide_index") is not None:
        idx = int(op["slide_index"])
        if 1 <= idx <= len(entries):
            return entries[idx - 1]
        raise IndexError(f"slide_index 越界: {idx}（当前共 {len(entries)} 页）")
    raise ValueError(f"操作缺少 slide_index 或 slide_id: {op.get('op')}")


def _paragraph_text(p_el: ET.Element) -> str:
    return "".join(t.text or "" for t in p_el.findall(f"{{{NS['a']}}}r/{{{NS['a']}}}t"))


def _set_paragraph_text_preserve_style(p_el: ET.Element, new_text: str) -> None:
    """替换段落文字，保留首 run 字号/颜色并补齐中英双字体（a:solidFill 先于 a:latin/a:ea）。"""
    runs = p_el.findall(f"{{{NS['a']}}}r")
    if runs:
        first_r = runs[0]
        r_pr = first_r.find(f"{{{NS['a']}}}rPr")
        if r_pr is None:
            r_pr = ET.Element(f"{{{NS['a']}}}rPr", {"lang": "zh-CN"})
            first_r.insert(0, r_pr)
        if _has_cjk(new_text) or r_pr.find(f"{{{NS['a']}}}ea") is None:
            _apply_run_fonts(r_pr)
        t_el = first_r.find(f"{{{NS['a']}}}t")
        if t_el is None:
            t_el = ET.SubElement(first_r, f"{{{NS['a']}}}t")
        t_el.text = new_text
        for extra_r in runs[1:]:
            p_el.remove(extra_r)
    else:
        r_el = ET.SubElement(p_el, f"{{{NS['a']}}}r")
        r_pr = ET.SubElement(r_el, f"{{{NS['a']}}}rPr", {"lang": "zh-CN"})
        _apply_run_fonts(r_pr)
        t_el = ET.SubElement(r_el, f"{{{NS['a']}}}t")
        t_el.text = new_text


def _smart_compress_line(line: str, max_chars: int) -> str:
    """压缩单条要点文本，硬性保护全部科学数字/单位与图表引用不被删除或取整（保留原文空格）。"""
    if len(line) <= max_chars:
        return line
    # 记录规范化 token -> 原文精确片段，修复带空格单位（如 "12.5 ms"）被误判丢失重复回补的问题
    raw_anchors = extract_numeric_tokens(line) + extract_citations(line)
    anchor_norm_pairs: list[tuple[str, str]] = []
    seen_norm: set[str] = set()
    for a in raw_anchors:
        na = re.sub(r"\s+", "", a)
        if na and na not in seen_norm:
            seen_norm.add(na)
            pat = r"\s*".join(re.escape(ch) for ch in na)
            m = re.search(pat, line, re.IGNORECASE)
            anchor_norm_pairs.append((na, m.group(0) if m else a))

    compressed = line
    for filler in ("结果表明，", "实验表明，", "我们可以看到", "值得注意的是，", "进一步说明", "在本文提出的", "非常显著地", "明显地", "大幅度", "有效地"):
        compressed = compressed.replace(filler, "")
    compressed = re.sub(r"\s+", " ", compressed).strip()
    if len(compressed) <= max_chars:
        return compressed
    clauses = re.split(r"[；;。]|(?<!\d),(?!\d)|，", compressed)
    qual_re = re.compile(
        r"(preliminar|approx|suggest|\bmight\b|\blimit(?:ed|s|ation|ations)?\b|without\s+external|unconfirm|tentative|exploratory|caveat|"
        r"初步|(?<![节合约])约(?![束定会])|可能|提示|小样本|尚未|未经过|风险|局限|探索阶段)",
        re.IGNORECASE,
    )
    kept: list[str] = []
    for cl in clauses:
        cl = cl.strip()
        if not cl:
            continue
        cl_norm = re.sub(r"\s+", "", cl)
        has_anchor = any(na in cl_norm for na, _ in anchor_norm_pairs)
        has_qual = bool(qual_re.search(cl)) or bool(re.search(r"\bmay\b", cl))
        if has_anchor or has_qual or not kept:
            kept.append(cl)
    result = "；".join(kept)
    res_norm = re.sub(r"\s+", "", result)
    missing = [raw for na, raw in anchor_norm_pairs if na not in res_norm]
    if missing:
        result = result + " (" + ", ".join(missing) + ")"
    return result


def _ensure_notes_part(
    files: dict[str, bytes],
    slide_entry: dict[str, Any],
    touched: set[str],
) -> tuple[str, bytes]:
    slide_part = slide_entry["part"]
    s_rels_path = slide_part.replace("ppt/slides/", "ppt/slides/_rels/") + ".rels"
    rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    if s_rels_path in files:
        rels_root = ET.fromstring(files[s_rels_path])
        for rel in rels_root:
            if rel.attrib.get("Type") == REL_TYPE_NOTES:
                n_part = resolve_part_target(s_rels_path, rel.attrib.get("Target", ""))
                if n_part in files:
                    return n_part, files[n_part]
    else:
        rels_root = ET.Element(f"{{{rel_ns}}}Relationships")

    fi = detect_cjk_and_latin_fonts()
    lat_esc = fi["latin_font"].replace('"', "&quot;")
    cjk_esc = fi["cjk_font"].replace('"', "&quot;")
    num = _next_part_num(set(files.keys()), "ppt/notesSlides/notesSlide", ".xml")
    n_part = f"ppt/notesSlides/notesSlide{num}.xml"
    n_rels_path = f"ppt/notesSlides/_rels/notesSlide{num}.xml.rels"
    n_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="NotesPlaceholder"/><p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr><a:xfrm><a:off x="457200" y="457200"/><a:ext cx="5943600" cy="8229600"/></a:xfrm></p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="zh-CN" sz="1200"><a:latin typeface="{lat_esc}"/><a:ea typeface="{cjk_esc}"/></a:rPr><a:t></a:t></a:r></a:p></p:txBody></p:sp>'
        '</p:spTree></p:cSld></p:notes>'
    ).encode("utf-8")
    files[n_part] = n_xml
    nm_rel = (
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="../notesMasters/notesMaster1.xml"/>'
        if "ppt/notesMasters/notesMaster1.xml" in files
        else ""
    )
    sld_rid = "rId2" if nm_rel else "rId1"
    files[n_rels_path] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{nm_rel}'
        f'<Relationship Id="{sld_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../slides/{Path(slide_part).name}"/>'
        "</Relationships>"
    ).encode("utf-8")
    rid = _next_rid(rels_root)
    ET.SubElement(
        rels_root,
        f"{{{rel_ns}}}Relationship",
        {"Id": rid, "Type": REL_TYPE_NOTES, "Target": f"../notesSlides/notesSlide{num}.xml"},
    )
    files[s_rels_path] = _default_ns_xml_bytes(rels_root, rel_ns)
    files["[Content_Types].xml"] = _ensure_content_type(
        files["[Content_Types].xml"],
        part_name=n_part,
        content_type="application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml",
    )
    touched.update({n_part, n_rels_path, s_rels_path, "[Content_Types].xml"})
    return n_part, n_xml


def _set_notes_text(notes_bytes: bytes, new_text: str) -> bytes:
    root = ET.fromstring(notes_bytes)
    target_tx = None
    for sp in root.findall(f".//{{{NS['p']}}}sp"):
        ph = sp.find(f"{{{NS['p']}}}nvSpPr/{{{NS['p']}}}nvPr/{{{NS['p']}}}ph")
        if ph is not None and ph.attrib.get("type") == "sldNum":
            continue
        tx = sp.find(f"{{{NS['p']}}}txBody")
        if tx is not None:
            target_tx = tx
            if ph is not None and ph.attrib.get("type") == "body":
                break
    if target_tx is None:
        raise ValueError("notesSlide XML 缺少可编辑文本框")
    for p in list(target_tx.findall(f"{{{NS['a']}}}p")):
        target_tx.remove(p)
    lines = new_text.splitlines() if new_text else [""]
    for ln in lines:
        p = ET.SubElement(target_tx, f"{{{NS['a']}}}p")
        r = ET.SubElement(p, f"{{{NS['a']}}}r")
        r_pr = ET.SubElement(r, f"{{{NS['a']}}}rPr", {"lang": "zh-CN", "sz": "1200"})
        _apply_run_fonts(r_pr)
        t = ET.SubElement(r, f"{{{NS['a']}}}t")
        t.text = ln
    return _xml_bytes(root)


def _get_notes_text(notes_bytes: bytes) -> str:
    root = ET.fromstring(notes_bytes)
    lines: list[str] = []
    for sp in root.findall(f".//{{{NS['p']}}}sp"):
        ph = sp.find(f"{{{NS['p']}}}nvSpPr/{{{NS['p']}}}nvPr/{{{NS['p']}}}ph")
        if ph is not None and ph.attrib.get("type") == "sldNum":
            continue
        tx = sp.find(f"{{{NS['p']}}}txBody")
        if tx is None:
            continue
        for p in tx.findall(f"{{{NS['a']}}}p"):
            txt = _paragraph_text(p)
            if txt.strip():
                lines.append(txt)
    return "\n".join(lines)


def _append_textbox_to_slide(slide_root: ET.Element, name: str, x: int, y: int, cx: int, cy: int, text: str, font_pt: int = 11, color: str = "4B5563") -> None:
    sp_tree = slide_root.find(f".//{{{NS['p']}}}spTree")
    if sp_tree is None:
        raise ValueError("幻灯片缺少 p:spTree")
    sid = _next_shape_id(sp_tree)
    sp = ET.SubElement(sp_tree, f"{{{NS['p']}}}sp")
    nv_sp = ET.SubElement(sp, f"{{{NS['p']}}}nvSpPr")
    ET.SubElement(nv_sp, f"{{{NS['p']}}}cNvPr", {"id": str(sid), "name": name})
    ET.SubElement(nv_sp, f"{{{NS['p']}}}cNvSpPr", {"txBox": "1"})
    ET.SubElement(nv_sp, f"{{{NS['p']}}}nvPr")
    sp_pr = ET.SubElement(sp, f"{{{NS['p']}}}spPr")
    xfrm = ET.SubElement(sp_pr, f"{{{NS['a']}}}xfrm")
    ET.SubElement(xfrm, f"{{{NS['a']}}}off", {"x": str(x), "y": str(y)})
    ET.SubElement(xfrm, f"{{{NS['a']}}}ext", {"cx": str(cx), "cy": str(cy)})
    pg = ET.SubElement(sp_pr, f"{{{NS['a']}}}prstGeom", {"prst": "rect"})
    ET.SubElement(pg, f"{{{NS['a']}}}avLst")
    ET.SubElement(sp_pr, f"{{{NS['a']}}}noFill")
    ln = ET.SubElement(sp_pr, f"{{{NS['a']}}}ln")
    ET.SubElement(ln, f"{{{NS['a']}}}noFill")
    tx = ET.SubElement(sp, f"{{{NS['p']}}}txBody")
    ET.SubElement(tx, f"{{{NS['a']}}}bodyPr", {"wrap": "square"})
    ET.SubElement(tx, f"{{{NS['a']}}}lstStyle")
    p = ET.SubElement(tx, f"{{{NS['a']}}}p")
    r = ET.SubElement(p, f"{{{NS['a']}}}r")
    r_pr = ET.SubElement(r, f"{{{NS['a']}}}rPr", {"lang": "zh-CN", "sz": str(font_pt * 100)})
    sf = ET.SubElement(r_pr, f"{{{NS['a']}}}solidFill")
    ET.SubElement(sf, f"{{{NS['a']}}}srgbClr", {"val": color})
    _apply_run_fonts(r_pr)
    t = ET.SubElement(r, f"{{{NS['a']}}}t")
    t.text = text


def _load_or_init_manifest(versions_dir: Path, input_pptx: Path, chart_manifest_path: Path | None) -> dict[str, Any]:
    manifest_path = versions_dir / "manifest.json"
    if manifest_path.exists():
        return safe_read_json(manifest_path)

    versions_dir.mkdir(parents=True, exist_ok=True)
    v0_dir = versions_dir / "v000"
    v0_dir.mkdir(parents=True, exist_ok=True)
    v0_pptx = v0_dir / "deck.pptx"
    shutil.copy2(input_pptx, v0_pptx)
    if chart_manifest_path and chart_manifest_path.exists():
        shutil.copy2(chart_manifest_path, v0_dir / "chart_manifest.json")

    parsed = parse_pptx(v0_pptx)
    manifest: dict[str, Any] = {
        "schema_version": "1.0",
        "current_version": "v000",
        "base_version": "v000",
        "versions": [
            {
                "version_id": "v000",
                "parent_version": None,
                "action": "baseline",
                "reason": "编辑前初始基准快照",
                "deck_file": "v000/deck.pptx",
                "deck_sha256": sha256_file(v0_pptx),
                "slide_count": parsed["slide_count"],
                "slide_ids": [s["slide_id"] for s in parsed["slides"]],
                "target_slide_ids": [],
                "target_slide_indices_before": [],
                "touched_parts": [],
                "ops": [],
                "protected_hashes": parsed["protected_hashes"],
                "created_at": utc_now_iso(),
            }
        ],
    }
    atomic_write_json(manifest_path, manifest)
    return manifest


def _next_version_id(manifest: dict[str, Any]) -> str:
    nums = []
    for v in manifest.get("versions", []):
        vid = str(v.get("version_id", ""))
        if vid.startswith("v") and vid[1:].isdigit():
            nums.append(int(vid[1:]))
    return f"v{max(nums, default=0) + 1:03d}"


def _apply_ops_to_zip(
    src_pptx: Path,
    dst_pptx: Path,
    ops: list[dict[str, Any]],
    chart_manifest: dict[str, Any] | None,
    ops_base_dir: Path | None,
) -> dict[str, Any]:
    """在内存 ZIP 映射上精确执行编辑操作，只重写触及的部件，原样保留其余全部字节。"""
    with zipfile.ZipFile(src_pptx, "r") as zf:
        orig_infos = {info.filename: info for info in zf.infolist()}
        files: dict[str, bytes] = {name: zf.read(name) for name in orig_infos}
    orig_snapshot = dict(files)

    touched_parts: set[str] = set()
    deleted_parts: set[str] = set()
    target_slide_ids: list[str] = []
    target_indices_before: list[int] = []
    op_summaries: list[dict[str, Any]] = []

    for op in ops:
        op_type = str(op.get("op", "")).strip()
        if not op_type:
            raise ValueError("编辑操作缺少 'op' 字段")

        # 防护：绝不允许臆造重绘 cite_original_only 图表
        if op_type in ("redraw_chart", "replace_chart_data") or op.get("target_policy") == "redraw_from_data":
            cid = op.get("chart_id")
            if chart_manifest:
                for ch in chart_manifest.get("charts", []):
                    if (cid and ch.get("chart_id") == cid) or (not cid and op.get("slide_index") == ch.get("slide_index")):
                        if ch.get("chart_policy") == "cite_original_only" and not op.get("source_data"):
                            raise ValueError(
                                f"安全阻断：图表 {ch.get('chart_id')} 策略为 cite_original_only，严禁无真实 source_data 臆造重绘！"
                            )
            if not op.get("source_data"):
                raise ValueError("安全阻断：重绘图表操作必须提供真实 source_data 文件路径，禁止臆造曲线！")

        entries = _get_slide_entries(files["ppt/presentation.xml"], files["ppt/_rels/presentation.xml.rels"])

        if op_type == "replace_text":
            entry = _resolve_target_slide(entries, op)
            target_slide_ids.append(entry["slide_id"])
            target_indices_before.append(entry["index"])
            find_s = str(op["find"])
            repl_s = str(op["replace"])
            shape_filter = op.get("shape_name")
            replace_all = bool(op.get("all", True))

            s_root = ET.fromstring(files[entry["part"]])
            count = 0
            tx_targets: list[ET.Element] = []
            for sp in s_root.findall(f".//{{{NS['p']}}}sp"):
                c_nv = sp.find(f"{{{NS['p']}}}nvSpPr/{{{NS['p']}}}cNvPr")
                sp_name = c_nv.attrib.get("name", "") if c_nv is not None else ""
                if shape_filter and sp_name != shape_filter:
                    continue
                tx = sp.find(f"{{{NS['p']}}}txBody")
                if tx is not None:
                    tx_targets.append(tx)
            # 同步覆盖表格单元格文本（<p:graphicFrame>/<a:tbl>）
            for gf in s_root.findall(f".//{{{NS['p']}}}graphicFrame"):
                c_nv = gf.find(f"{{{NS['p']}}}nvGraphicFramePr/{{{NS['p']}}}cNvPr")
                gf_name = c_nv.attrib.get("name", "") if c_nv is not None else ""
                if shape_filter and gf_name != shape_filter:
                    continue
                for tc_tx in gf.findall(f".//{{{NS['a']}}}tc/{{{NS['a']}}}txBody"):
                    tx_targets.append(tc_tx)
            for tx in tx_targets:
                for p_el in tx.findall(f"{{{NS['a']}}}p"):
                    ptxt = _paragraph_text(p_el)
                    if find_s in ptxt:
                        new_ptxt = ptxt.replace(find_s, repl_s) if replace_all else ptxt.replace(find_s, repl_s, 1)
                        _set_paragraph_text_preserve_style(p_el, new_ptxt)
                        count += 1
                        if not replace_all:
                            break
                if count and not replace_all:
                    break
            if count == 0:
                raise ValueError(f"第 {entry['index']} 页未找到待替换文本: {find_s!r}")
            files[entry["part"]] = _xml_bytes(s_root)
            touched_parts.add(entry["part"])
            op_summaries.append({"op": op_type, "slide_id": entry["slide_id"], "slide_index": entry["index"], "replacements": count})

        elif op_type == "compress_bullets":
            entry = _resolve_target_slide(entries, op)
            target_slide_ids.append(entry["slide_id"])
            target_indices_before.append(entry["index"])
            max_bullets = int(op.get("max_bullets", 4))
            max_chars = int(op.get("max_chars_per_bullet", 48))

            s_root = ET.fromstring(files[entry["part"]])
            body_sp = None
            for sp in s_root.findall(f".//{{{NS['p']}}}sp"):
                c_nv = sp.find(f"{{{NS['p']}}}nvSpPr/{{{NS['p']}}}cNvPr")
                ph = sp.find(f"{{{NS['p']}}}nvSpPr/{{{NS['p']}}}nvPr/{{{NS['p']}}}ph")
                if (ph is not None and ph.attrib.get("type") == "body") or (
                    c_nv is not None and c_nv.attrib.get("name", "").lower() == "body"
                ):
                    body_sp = sp
                    break
            if body_sp is None:
                raise ValueError(f"第 {entry['index']} 页未找到正文 Body 文本框")
            tx = body_sp.find(f"{{{NS['p']}}}txBody")
            assert tx is not None
            paras = tx.findall(f"{{{NS['a']}}}p")
            before_texts = [_paragraph_text(p) for p in paras if _paragraph_text(p).strip()]
            before_nums = extract_numeric_tokens("\n".join(before_texts))
            compressed = [_smart_compress_line(t, max_chars) for t in before_texts]

            # 合并超额条目时优先保留全部含数字/引用的要点信息
            if len(compressed) > max_bullets:
                kept = compressed[: max_bullets - 1]
                tail_items = compressed[max_bullets - 1 :]
                tail_anchors = []
                for ti in tail_items:
                    tail_anchors.extend(extract_numeric_tokens(ti) + extract_citations(ti))
                merged_tail = tail_items[0]
                merged_norm = re.sub(r"\s+", "", merged_tail).lower()
                extra_anchors = []
                seen_added: set[str] = set()
                for a in dict.fromkeys(tail_anchors):
                    an = re.sub(r"\s+", "", a).lower()
                    if not an or an in seen_added:
                        continue
                    already = (
                        bool(re.search(rf"(?<![0-9.]){re.escape(an)}(?![0-9.])", merged_norm))
                        if an[0].isdigit()
                        else (an in merged_norm)
                    )
                    if not already:
                        extra_anchors.append(a)
                        seen_added.add(an)
                        merged_norm += "\x00" + an
                if extra_anchors:
                    merged_tail += "；补充关键值: " + ", ".join(extra_anchors)
                kept.append(merged_tail)
                compressed = kept

            # 将压缩结果回写，保持首个段落 run 样式
            while len(paras) > len(compressed):
                tx.remove(paras.pop())
            for i, new_txt in enumerate(compressed):
                if i < len(paras):
                    _set_paragraph_text_preserve_style(paras[i], new_txt)
                else:
                    p_new = ET.SubElement(tx, f"{{{NS['a']}}}p")
                    r = ET.SubElement(p_new, f"{{{NS['a']}}}r")
                    r_pr = ET.SubElement(r, f"{{{NS['a']}}}rPr", {"lang": "zh-CN", "sz": "1600"})
                    _apply_run_fonts(r_pr)
                    t = ET.SubElement(r, f"{{{NS['a']}}}t")
                    t.text = new_txt

            after_nums = extract_numeric_tokens("\n".join(compressed))
            files[entry["part"]] = _xml_bytes(s_root)
            touched_parts.add(entry["part"])
            op_summaries.append({
                "op": op_type,
                "slide_id": entry["slide_id"],
                "slide_index": entry["index"],
                "before_count": len(before_texts),
                "after_count": len(compressed),
                "numeric_tokens_before": before_nums,
                "numeric_tokens_after": after_nums,
            })

        elif op_type in ("update_notes", "expand_notes"):
            entry = _resolve_target_slide(entries, op)
            target_slide_ids.append(entry["slide_id"])
            target_indices_before.append(entry["index"])
            n_part, n_bytes = _ensure_notes_part(files, entry, touched_parts)
            cur = _get_notes_text(n_bytes)
            if op_type == "update_notes":
                new_notes = str(op.get("text", ""))
            else:
                add_lines = [str(p) for p in op.get("points", [])]
                if op.get("text"):
                    add_lines.insert(0, str(op["text"]))
                addition = "\n".join(add_lines)
                new_notes = (cur + "\n" + addition).strip() if (cur and op.get("append", True)) else addition
            files[n_part] = _set_notes_text(n_bytes, new_notes)
            touched_parts.add(n_part)
            op_summaries.append({"op": op_type, "slide_id": entry["slide_id"], "slide_index": entry["index"], "notes_chars": len(new_notes)})

        elif op_type == "retarget_audience":
            entry = _resolve_target_slide(entries, op)
            target_slide_ids.append(entry["slide_id"])
            target_indices_before.append(entry["index"])
            raw_aud = str(op.get("audience", "reviewer")).strip().lower()
            aud_key = AUDIENCE_ALIAS.get(raw_aud)
            if not aud_key:
                raise ValueError(f"不支持的受众类型: {op.get('audience')!r}")
            prof = AUDIENCE_PROFILES[aud_key]
            n_part, n_bytes = _ensure_notes_part(files, entry, touched_parts)
            cur = _get_notes_text(n_bytes)
            custom = str(op.get("custom_framing") or "").strip()
            header = f"[受众定位：{prof['label']}] {prof['focus']}。"
            if custom:
                header += f" {custom}"
            # 若已有旧受众定位前缀则替换前缀，避免反复叠堆
            cleaned_lines = [ln for ln in cur.splitlines() if not ln.startswith("[受众定位：")]
            parts = [header]
            if cleaned_lines:
                parts.append("\n".join(cleaned_lines))
            parts.append(prof["prompt"])
            new_notes = "\n".join(parts)
            files[n_part] = _set_notes_text(n_bytes, new_notes)
            touched_parts.add(n_part)
            op_summaries.append({"op": op_type, "slide_id": entry["slide_id"], "slide_index": entry["index"], "audience": prof["label"]})

        elif op_type == "reorder_slides":
            order = [int(i) for i in op.get("order", [])]
            if sorted(order) != list(range(1, len(entries) + 1)):
                raise ValueError(f"reorder_slides order 必须是 1..{len(entries)} 的排列，收到: {order}")
            pres_root = ET.fromstring(files["ppt/presentation.xml"])
            sld_id_lst = pres_root.find(f"{{{NS['p']}}}sldIdLst")
            assert sld_id_lst is not None
            sld_els = list(sld_id_lst.findall(f"{{{NS['p']}}}sldId"))
            for el in sld_els:
                sld_id_lst.remove(el)
            for idx in order:
                sld_id_lst.append(sld_els[idx - 1])
            files["ppt/presentation.xml"] = _xml_bytes(pres_root)
            touched_parts.add("ppt/presentation.xml")
            op_summaries.append({"op": op_type, "new_order": order, "slide_xml_modified": False})

        elif op_type == "add_slide":
            insert_at = int(op.get("insert_at", len(entries) + 1))
            insert_at = max(1, min(insert_at, len(entries) + 1))
            s_num = _next_part_num(set(files.keys()), "ppt/slides/slide", ".xml")
            n_num = _next_part_num(set(files.keys()), "ppt/notesSlides/notesSlide", ".xml")
            s_part = f"ppt/slides/slide{s_num}.xml"
            s_rels_part = f"ppt/slides/_rels/slide{s_num}.xml.rels"
            n_part = f"ppt/notesSlides/notesSlide{n_num}.xml"
            n_rels_part = f"ppt/notesSlides/_rels/notesSlide{n_num}.xml.rels"

            pres_root = ET.fromstring(files["ppt/presentation.xml"])
            sld_id_lst = pres_root.find(f"{{{NS['p']}}}sldIdLst")
            assert sld_id_lst is not None
            used_ids = [int(el.attrib.get("id", "255")) for el in sld_id_lst.findall(f"{{{NS['p']}}}sldId")]
            new_sld_id = str(max(used_ids, default=255) + 1)

            rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
            pres_rels_root = ET.fromstring(files["ppt/_rels/presentation.xml.rels"])
            new_rid = _next_rid(pres_rels_root)
            ET.SubElement(
                pres_rels_root,
                f"{{{rel_ns}}}Relationship",
                {"Id": new_rid, "Type": REL_TYPE_SLIDE, "Target": f"slides/slide{s_num}.xml"},
            )
            new_sld_el = ET.Element(f"{{{NS['p']}}}sldId", {"id": new_sld_id, f"{{{NS['r']}}}id": new_rid})
            sld_id_lst.insert(insert_at - 1, new_sld_el)

            # 创建独立 slide XML（保留既有 layout1.xml）
            slide_root = ET.fromstring(
                f'<p:sld xmlns:a="{NS["a"]}" xmlns:r="{NS["r"]}" xmlns:p="{NS["p"]}">'
                '<p:cSld><p:spTree>'
                '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
                '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
                '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'
            )
            title = str(op.get("title", "新增页面"))
            _append_textbox_to_slide(slide_root, "Title", 548640, 320040, 11094720, 685800, title, font_pt=26, color="1B365D")
            bullets = [str(b) for b in op.get("bullets", [])]
            if bullets:
                body_text = "\n".join(b if b.startswith("•") else f"• {b}" for b in bullets)
                sp_tree = slide_root.find(f".//{{{NS['p']}}}spTree")
                assert sp_tree is not None
                _append_textbox_to_slide(slide_root, "Body", 548640, 1219200, 11094720, 4480560, "", font_pt=17, color="1F2937")
                last_tx = sp_tree.findall(f"{{{NS['p']}}}sp")[-1].find(f"{{{NS['p']}}}txBody")
                assert last_tx is not None
                for p in list(last_tx.findall(f"{{{NS['a']}}}p")):
                    last_tx.remove(p)
                for line in body_text.splitlines():
                    p = ET.SubElement(last_tx, f"{{{NS['a']}}}p")
                    r = ET.SubElement(p, f"{{{NS['a']}}}r")
                    r_pr = ET.SubElement(r, f"{{{NS['a']}}}rPr", {"lang": "zh-CN", "sz": "1700"})
                    sf = ET.SubElement(r_pr, f"{{{NS['a']}}}solidFill")
                    ET.SubElement(sf, f"{{{NS['a']}}}srgbClr", {"val": "1F2937"})
                    _apply_run_fonts(r_pr)
                    t = ET.SubElement(r, f"{{{NS['a']}}}t")
                    t.text = line
            if op.get("source_ref"):
                _append_textbox_to_slide(slide_root, "SourceRef", 548640, 5852160, 11094720, 365760, f"证据定位: {op['source_ref']}", font_pt=10, color="6B7280")

            files[s_part] = _xml_bytes(slide_root)
            layout_target = "../slideLayouts/slideLayout1.xml"
            if "ppt/slideLayouts/slideLayout1.xml" not in files:
                layouts = sorted(n for n in files if n.startswith("ppt/slideLayouts/") and n.endswith(".xml"))
                if layouts:
                    layout_target = "../slideLayouts/" + Path(layouts[0]).name
            files[s_rels_part] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="{layout_target}"/>'
                f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide{n_num}.xml"/>'
                "</Relationships>"
            ).encode("utf-8")
            notes_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<p:notes xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
                'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
                '<p:cSld><p:spTree>'
                '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
                '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
                '<p:sp><p:nvSpPr><p:cNvPr id="2" name="NotesPlaceholder"/><p:cNvSpPr/><p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
                '<p:spPr><a:xfrm><a:off x="457200" y="457200"/><a:ext cx="5943600" cy="8229600"/></a:xfrm></p:spPr>'
                '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:r><a:rPr lang="zh-CN" sz="1200"/><a:t></a:t></a:r></a:p></p:txBody></p:sp>'
                '</p:spTree></p:cSld></p:notes>'
            ).encode("utf-8")
            files[n_part] = _set_notes_text(notes_xml, str(op.get("notes", "")))
            nm_rel = (
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="../notesMasters/notesMaster1.xml"/>'
                if "ppt/notesMasters/notesMaster1.xml" in files
                else ""
            )
            sld_rid = "rId2" if nm_rel else "rId1"
            files[n_rels_part] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'{nm_rel}'
                f'<Relationship Id="{sld_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../slides/slide{s_num}.xml"/>'
                "</Relationships>"
            ).encode("utf-8")
            files["ppt/presentation.xml"] = _xml_bytes(pres_root)
            files["ppt/_rels/presentation.xml.rels"] = _default_ns_xml_bytes(pres_rels_root, rel_ns)
            ct = _ensure_content_type(files["[Content_Types].xml"], s_part, "application/vnd.openxmlformats-officedocument.presentationml.slide+xml")
            ct = _ensure_content_type(ct, n_part, "application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml")
            files["[Content_Types].xml"] = ct
            touched_parts.update({s_part, s_rels_part, n_part, n_rels_part, "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels", "[Content_Types].xml"})
            target_slide_ids.append(new_sld_id)
            op_summaries.append({"op": op_type, "new_slide_id": new_sld_id, "insert_at": insert_at, "part": s_part})

        elif op_type == "delete_slide":
            entry = _resolve_target_slide(entries, op)
            target_slide_ids.append(entry["slide_id"])
            target_indices_before.append(entry["index"])
            pres_root = ET.fromstring(files["ppt/presentation.xml"])
            sld_id_lst = pres_root.find(f"{{{NS['p']}}}sldIdLst")
            assert sld_id_lst is not None
            for el in list(sld_id_lst.findall(f"{{{NS['p']}}}sldId")):
                if el.attrib.get("id") == entry["slide_id"]:
                    sld_id_lst.remove(el)
            rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
            pres_rels_root = ET.fromstring(files["ppt/_rels/presentation.xml.rels"])
            for rel in list(pres_rels_root):
                if rel.attrib.get("Id") == entry["rid"]:
                    pres_rels_root.remove(rel)
            files["ppt/presentation.xml"] = _xml_bytes(pres_root)
            files["ppt/_rels/presentation.xml.rels"] = _default_ns_xml_bytes(pres_rels_root, rel_ns)

            # 删除孤立 slide 及其专属 notes / 未被引用的 chart 部件，并同步清理 chart_manifest
            deleted_chart_parts: list[str] = []
            s_rels_part = entry["part"].replace("ppt/slides/", "ppt/slides/_rels/") + ".rels"
            if s_rels_part in files:
                sr_root = ET.fromstring(files[s_rels_part])
                for rel in sr_root:
                    rtype = rel.attrib.get("Type", "")
                    if rtype == REL_TYPE_NOTES:
                        np = resolve_part_target(s_rels_part, rel.attrib.get("Target", ""))
                        np_rels = np.replace("ppt/notesSlides/", "ppt/notesSlides/_rels/") + ".rels"
                        if np in files:
                            del files[np]
                            deleted_parts.add(np)
                            files["[Content_Types].xml"] = _remove_content_type_override(files["[Content_Types].xml"], np)
                        if np_rels in files:
                            del files[np_rels]
                            deleted_parts.add(np_rels)
                    elif rtype.endswith("/chart"):
                        deleted_chart_parts.append(resolve_part_target(s_rels_part, rel.attrib.get("Target", "")))
                del files[s_rels_part]
                deleted_parts.add(s_rels_part)
            if entry["part"] in files:
                del files[entry["part"]]
                deleted_parts.add(entry["part"])
                files["[Content_Types].xml"] = _remove_content_type_override(files["[Content_Types].xml"], entry["part"])
            # 仅清理不再被任何剩余 slide .rels 引用的孤立图表 XML
            still_used_charts: set[str] = set()
            for fn, raw_b in files.items():
                if fn.startswith("ppt/slides/_rels/") and fn.endswith(".rels"):
                    for r_el in ET.fromstring(raw_b):
                        if r_el.attrib.get("Type", "").endswith("/chart"):
                            still_used_charts.add(resolve_part_target(fn, r_el.attrib.get("Target", "")))
            for cp in deleted_chart_parts:
                if cp not in still_used_charts:
                    if cp in files:
                        del files[cp]
                        deleted_parts.add(cp)
                        files["[Content_Types].xml"] = _remove_content_type_override(files["[Content_Types].xml"], cp)
                    cp_rels = cp.replace("ppt/charts/", "ppt/charts/_rels/") + ".rels"
                    if cp_rels in files:
                        del files[cp_rels]
                        deleted_parts.add(cp_rels)
            if chart_manifest is not None and isinstance(chart_manifest.get("charts"), list):
                del_sid = str(entry["slide_id"])
                chart_manifest["charts"] = [
                    c for c in chart_manifest["charts"]
                    if str(c.get("slide_id", "")) != del_sid and c.get("chart_part") not in (set(deleted_chart_parts) - still_used_charts)
                ]
            touched_parts.update({"ppt/presentation.xml", "ppt/_rels/presentation.xml.rels", "[Content_Types].xml"})
            op_summaries.append({"op": op_type, "deleted_slide_id": entry["slide_id"], "slide_index_before": entry["index"]})

        elif op_type == "update_chart_caption":
            entry = _resolve_target_slide(entries, op)
            target_slide_ids.append(entry["slide_id"])
            target_indices_before.append(entry["index"])
            new_caption = str(op["caption"])
            chart_id = op.get("chart_id")
            shape_filter = op.get("shape_name")
            s_root = ET.fromstring(files[entry["part"]])
            updated = False
            for sp in s_root.findall(f".//{{{NS['p']}}}sp"):
                c_nv = sp.find(f"{{{NS['p']}}}nvSpPr/{{{NS['p']}}}cNvPr")
                sp_name = c_nv.attrib.get("name", "") if c_nv is not None else ""
                match_cap = (
                    (shape_filter and sp_name == shape_filter)
                    or (chart_id and sp_name == f"ChartCaption_{chart_id}")
                    or (not shape_filter and not chart_id and sp_name.startswith("ChartCaption_"))
                )
                if match_cap:
                    tx = sp.find(f"{{{NS['p']}}}txBody")
                    if tx is not None:
                        p_els = tx.findall(f"{{{NS['a']}}}p")
                        if p_els:
                            _set_paragraph_text_preserve_style(p_els[0], new_caption)
                            for extra in p_els[1:]:
                                tx.remove(extra)
                            updated = True
                            break
            if not updated:
                _append_textbox_to_slide(
                    s_root,
                    f"ChartCaption_{chart_id or 'default'}",
                    6797040,
                    5151120,
                    4846320,
                    594360,
                    new_caption,
                    font_pt=11,
                    color="4B5563",
                )
            files[entry["part"]] = _xml_bytes(s_root)
            touched_parts.add(entry["part"])
            if chart_manifest:
                for ch in chart_manifest.get("charts", []):
                    if (chart_id and ch.get("chart_id") == chart_id) or (
                        not chart_id and str(ch.get("slide_id")) == entry["slide_id"]
                    ):
                        ch["caption"] = new_caption
                chart_manifest["updated_at"] = utc_now_iso()
            op_summaries.append({"op": op_type, "slide_id": entry["slide_id"], "chart_id": chart_id, "updated_existing": updated})

        elif op_type == "swap_image_keep_aspect":
            entry = _resolve_target_slide(entries, op)
            target_slide_ids.append(entry["slide_id"])
            target_indices_before.append(entry["index"])
            img_p = Path(str(op["image_path"]))
            if not img_p.is_absolute() and ops_base_dir is not None:
                img_p = ops_base_dir / img_p
            if not img_p.exists():
                raise FileNotFoundError(f"替换图片不存在: {img_p}")
            img_bytes = img_p.read_bytes()
            dims = read_image_dimensions(img_bytes)
            if not dims:
                raise ValueError(f"无法读取替换图片尺寸（请提供 PNG/JPEG/GIF/BMP）: {img_p}")
            px_w, px_h = dims
            ext = img_p.suffix.lower().lstrip(".") or "png"
            mime = MIME_BY_EXT.get(ext, "image/png")

            s_root = ET.fromstring(files[entry["part"]])
            pics = s_root.findall(f".//{{{NS['p']}}}pic")
            if not pics:
                raise ValueError(f"第 {entry['index']} 页未包含可替换的 <p:pic> 图片对象")
            shape_filter = op.get("shape_name")
            img_idx = int(op.get("image_index", 0))
            target_pic = None
            if shape_filter:
                for pic in pics:
                    cnv = pic.find(f"{{{NS['p']}}}nvPicPr/{{{NS['p']}}}cNvPr")
                    if cnv is not None and cnv.attrib.get("name") == shape_filter:
                        target_pic = pic
                        break
            elif 0 <= img_idx < len(pics):
                target_pic = pics[img_idx]
            if target_pic is None:
                raise ValueError(f"第 {entry['index']} 页未定位到目标图片框")

            sp_pr = target_pic.find(f"{{{NS['p']}}}spPr")
            xfrm = sp_pr.find(f"{{{NS['a']}}}xfrm") if sp_pr is not None else None
            off = xfrm.find(f"{{{NS['a']}}}off") if xfrm is not None else None
            ext_el = xfrm.find(f"{{{NS['a']}}}ext") if xfrm is not None else None
            if off is None or ext_el is None:
                raise ValueError("目标图片框缺少位置/尺寸 xfrm")
            ox, oy = int(off.attrib["x"]), int(off.attrib["y"])
            ocx, ocy = int(ext_el.attrib["cx"]), int(ext_el.attrib["cy"])
            scale = min(ocx / px_w, ocy / px_h)
            ncx = int(round(px_w * scale))
            ncy = int(round(px_h * scale))
            nx = ox + (ocx - ncx) // 2
            ny = oy + (ocy - ncy) // 2
            off.attrib["x"], off.attrib["y"] = str(nx), str(ny)
            ext_el.attrib["cx"], ext_el.attrib["cy"] = str(ncx), str(ncy)

            m_num = _next_part_num(set(files.keys()), "ppt/media/image", f".{ext}")
            m_part = f"ppt/media/image{m_num}.{ext}"
            files[m_part] = img_bytes

            s_rels_part = entry["part"].replace("ppt/slides/", "ppt/slides/_rels/") + ".rels"
            rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
            s_rels_root = ET.fromstring(files[s_rels_part])
            new_rid = _next_rid(s_rels_root)
            ET.SubElement(
                s_rels_root,
                f"{{{rel_ns}}}Relationship",
                {"Id": new_rid, "Type": "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image", "Target": f"../media/image{m_num}.{ext}"},
            )
            blip = target_pic.find(f".//{{{NS['a']}}}blip")
            if blip is None:
                raise ValueError("目标图片缺少 a:blip 引用")
            blip.attrib[f"{{{NS['r']}}}embed"] = new_rid

            files[entry["part"]] = _xml_bytes(s_root)
            files[s_rels_part] = _default_ns_xml_bytes(s_rels_root, rel_ns)
            files["[Content_Types].xml"] = _ensure_content_type(files["[Content_Types].xml"], default_ext=ext, default_mime=mime)
            touched_parts.update({entry["part"], s_rels_part, m_part, "[Content_Types].xml"})
            op_summaries.append({
                "op": op_type,
                "slide_id": entry["slide_id"],
                "new_media": m_part,
                "pixel_size": [px_w, px_h],
                "old_box": [ox, oy, ocx, ocy],
                "new_box": [nx, ny, ncx, ncy],
                "aspect_preserved": round(ncx / max(ncy, 1), 4) == round(px_w / max(px_h, 1), 4),
            })

        else:
            raise ValueError(f"不支持的编辑操作类型: {op_type!r}")

    # 硬保护门禁：母版/版式/主题/备注母版字节绝不允许变化！
    for name in sorted(orig_snapshot):
        if any(name.startswith(pref) for pref in PROTECTED_PREFIXES):
            if name not in files or sha256_bytes(files[name]) != sha256_bytes(orig_snapshot[name]):
                raise RuntimeError(f"硬保护拦截：禁止修改受保护母版/版式/主题部件 {name}")

    # 写回 ZIP：未触及部件原样拷贝原始 bytes 与压缩属性
    dst_pptx.parent.mkdir(parents=True, exist_ok=True)
    tmp_pptx = dst_pptx.with_suffix(".pptx.tmp")
    with zipfile.ZipFile(tmp_pptx, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name in sorted(files):
            if name in orig_snapshot and name not in touched_parts and files[name] == orig_snapshot[name]:
                info = orig_infos[name]
                zi = zipfile.ZipInfo(filename=info.filename, date_time=info.date_time)
                zi.compress_type = info.compress_type
                zi.external_attr = info.external_attr
                zout.writestr(zi, orig_snapshot[name])
            else:
                zout.writestr(name, files[name])
    os.replace(tmp_pptx, dst_pptx)

    return {
        "target_slide_ids": sorted(set(target_slide_ids)),
        "target_slide_indices_before": sorted(set(target_indices_before)),
        "touched_parts": sorted(touched_parts),
        "deleted_parts": sorted(deleted_parts),
        "op_summaries": op_summaries,
    }


def apply_edits(
    input_pptx: Path,
    ops_path: Path,
    out_pptx: Path,
    versions_dir: Path | None = None,
    chart_manifest_path: Path | None = None,
    reason_override: str | None = None,
) -> dict[str, Any]:
    """执行声明式编辑并自动保存前后快照与 manifest。"""
    ops_doc = safe_read_json(ops_path)
    ops = ops_doc.get("operations") or ops_doc.get("ops") or []
    if not isinstance(ops, list) or not ops:
        raise ValueError(f"编辑指令文件缺少非空 operations 列表: {ops_path}")
    reason = str(reason_override or ops_doc.get("reason") or "按声明式编辑指令局部修改")

    vdir = versions_dir or (out_pptx.parent / "versions")
    cm_path = chart_manifest_path or (out_pptx.parent / "chart_manifest.json")
    manifest = _load_or_init_manifest(vdir, input_pptx, cm_path if cm_path.exists() else None)
    parent_ver = str(manifest["current_version"])
    parent_pptx = vdir / parent_ver / "deck.pptx"
    # 如果用户直接传入的 input_pptx 已与当前工作稿一致，仍从 input_pptx 读取以尊重调用方
    src_pptx = input_pptx if input_pptx.exists() else parent_pptx

    chart_manifest = safe_read_json(cm_path) if cm_path.exists() else None
    new_ver = _next_version_id(manifest)
    v_new_dir = vdir / new_ver
    v_new_dir.mkdir(parents=True, exist_ok=True)
    snap_pptx = v_new_dir / "deck.pptx"

    edit_meta = _apply_ops_to_zip(src_pptx, out_pptx, ops, chart_manifest, ops_path.parent)
    integrity_errors = validate_pptx_integrity(out_pptx)
    if integrity_errors:
        raise RuntimeError(f"编辑后 .pptx 完整性校验失败: {integrity_errors}")

    shutil.copy2(out_pptx, snap_pptx)
    if chart_manifest is not None:
        atomic_write_json(cm_path, chart_manifest)
        shutil.copy2(cm_path, v_new_dir / "chart_manifest.json")

    parsed_after = parse_pptx(out_pptx)
    ver_record = {
        "version_id": new_ver,
        "parent_version": parent_ver,
        "action": "edit",
        "reason": reason,
        "ops_file": ops_path.name,
        "deck_file": f"{new_ver}/deck.pptx",
        "deck_sha256": sha256_file(out_pptx),
        "slide_count": parsed_after["slide_count"],
        "slide_ids": [s["slide_id"] for s in parsed_after["slides"]],
        "target_slide_ids": edit_meta["target_slide_ids"],
        "target_slide_indices_before": edit_meta["target_slide_indices_before"],
        "touched_parts": edit_meta["touched_parts"],
        "deleted_parts": edit_meta["deleted_parts"],
        "ops": ops,
        "op_summaries": edit_meta["op_summaries"],
        "protected_hashes": parsed_after["protected_hashes"],
        "created_at": utc_now_iso(),
    }
    manifest["versions"].append(ver_record)
    manifest["current_version"] = new_ver
    atomic_write_json(vdir / "manifest.json", manifest)
    return ver_record


def rollback_version(
    target_version: str,
    out_pptx: Path,
    versions_dir: Path | None = None,
    chart_manifest_path: Path | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """一键回退到指定历史版本，确保输出 .pptx SHA-256 与目标快照字节级一致。"""
    vdir = versions_dir or (out_pptx.parent / "versions")
    manifest_path = vdir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"未找到版本清单: {manifest_path}")
    manifest = safe_read_json(manifest_path)
    target_rec = next((v for v in manifest["versions"] if v["version_id"] == target_version), None)
    if not target_rec:
        raise ValueError(f"未找到目标版本: {target_version}")
    target_pptx = vdir / target_rec["deck_file"]
    if not target_pptx.exists():
        raise FileNotFoundError(f"目标版本快照文件缺失: {target_pptx}")
    expected_sha = target_rec["deck_sha256"]
    actual_snap_sha = sha256_file(target_pptx)
    if actual_snap_sha != expected_sha:
        raise RuntimeError(f"目标快照自身 SHA-256 异常: 期望 {expected_sha}, 实际 {actual_snap_sha}")

    out_pptx.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_pptx.with_suffix(".pptx.tmp")
    shutil.copy2(target_pptx, tmp)
    os.replace(tmp, out_pptx)

    cm_path = chart_manifest_path or (out_pptx.parent / "chart_manifest.json")
    target_cm = vdir / target_version / "chart_manifest.json"
    if target_cm.exists():
        shutil.copy2(target_cm, cm_path)

    restored_sha = sha256_file(out_pptx)
    assert restored_sha == expected_sha, "回退后 SHA-256 不一致"

    event_ver = _next_version_id(manifest)
    ev_dir = vdir / event_ver
    ev_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(out_pptx, ev_dir / "deck.pptx")
    if cm_path.exists():
        shutil.copy2(cm_path, ev_dir / "chart_manifest.json")

    parsed = parse_pptx(out_pptx)
    rec = {
        "version_id": event_ver,
        "parent_version": manifest["current_version"],
        "action": "rollback",
        "rollback_to": target_version,
        "reason": reason or f"一键回退到 {target_version}",
        "deck_file": f"{event_ver}/deck.pptx",
        "deck_sha256": restored_sha,
        "slide_count": parsed["slide_count"],
        "slide_ids": [s["slide_id"] for s in parsed["slides"]],
        "target_slide_ids": [],
        "target_slide_indices_before": [],
        "touched_parts": [],
        "ops": [],
        "protected_hashes": parsed["protected_hashes"],
        "created_at": utc_now_iso(),
    }
    manifest["versions"].append(rec)
    manifest["current_version"] = event_ver
    atomic_write_json(manifest_path, manifest)
    return rec


def main() -> int:
    ap = argparse.ArgumentParser(description="精准局部编辑学术 .pptx（自动快照 + 字节级保留未编辑页/母版 + 回退）")
    ap.add_argument("--input", help="待编辑 .pptx 路径")
    ap.add_argument("--ops", help="声明式 edit_ops.json 路径")
    ap.add_argument("--out", required=True, help="输出 .pptx 路径")
    ap.add_argument("--versions-dir", default=None, help="版本快照目录（默认与 --out 同级的 versions/）")
    ap.add_argument("--chart-manifest", default=None, help="chart_manifest.json 路径")
    ap.add_argument("--reason", default=None, help="本轮编辑理由")
    ap.add_argument("--rollback", default=None, help="回退到指定版本 ID（例如 v000）")
    args = ap.parse_args()

    vdir = Path(args.versions_dir) if args.versions_dir else None
    cm = Path(args.chart_manifest) if args.chart_manifest else None
    if args.rollback:
        res = rollback_version(args.rollback, Path(args.out), vdir, cm, args.reason)
    else:
        if not args.input or not args.ops:
            ap.error("编辑模式必须提供 --input 与 --ops（或使用 --rollback <version_id>）")
        res = apply_edits(Path(args.input), Path(args.ops), Path(args.out), vdir, cm, args.reason)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
