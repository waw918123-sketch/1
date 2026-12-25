#!/usr/bin/env python3
"""论文与模板材料提取脚本（双通道：原生 PDF 工具优先，纯标准库结构解析兜底）。

输入：--input-dir（只读），可选 --case-json / --task-md
输出：paper_digest.json（含页码文本、章节骨架、图表/公式清单与 schematic/experimental 分类、
定量数值与单位锚点、局限段落、模板 .pptx 元数据、图片清单、输入 SHA-256 指纹与异常警告）。
"""

from __future__ import annotations

import argparse
import os
import posixpath
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ppt_common import (
    REF_ID_RE,
    SECTION_ROLE_KEYWORDS,
    classify_visual_type,
    detect_language,
    detect_tools,
    extract_case_constraints,
    extract_quant_numbers,
    extract_ref_ids,
    get_image_size,
    init_result_json,
    normalize_number_token,
    normalize_pdf_text,
    normalize_ref_id,
    parse_markdown_tables,
    read_json_safe,
    read_text_safe,
    snapshot_input_hashes,
    split_sentences_academic,
    utc_now_iso,
    write_json,
)

# 独立图表题注行识别（行首或冒号/句点引导的 Fig./Table/Eq./图/表/公式）
CAPTION_LINE_RE = re.compile(
    r"^\s*(?:\*{0,2})(?P<label>"
    r"(?:Figures?|Figs?|Tables?|Tbls?|Equations?|Eqs?|Algorithms?|Alg)\s*\.?\s*\(?(?:[IVX]+|\d+[a-zA-Z]?)\)?"
    r"|"
    r"(?:附图|附表|图|表|公式|算法)\s*\(?\d+[a-zA-Z]?\)?"
    r")(?:\*{0,2})\s*(?:[:：.\-—–]|\s{2,})\s*(?P<caption>.+)$",
    re.IGNORECASE,
)

# Markdown 或编号章节标题识别
MD_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*#*\s*$")
NUM_HEADING_RE = re.compile(r"^\s*(\d+(?:\.\d+){0,2})\s*[.、:：]?\s+([^\n]{2,90})\s*$")
TEX_SECTION_RE = re.compile(r"\\(?:sub)*section\*?\{([^}]+)\}")
LATEX_TITLE_RE = re.compile(r"\\title\{([^}]+)\}")
LATEX_AUTHOR_RE = re.compile(r"\\author\{([^}]+)\}")
YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")

OOXML_NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}


def classify_section_role(title: str) -> str:
    low = (title or "").strip().lower()
    # 先匹配更具体的角色
    for role in ("limitation", "conclusion", "comparison", "experiment", "result", "method", "abstract", "problem", "references"):
        for kw in SECTION_ROLE_KEYWORDS[role]:
            if kw in low:
                return role
    return "other"


def inspect_pptx_template(pptx_path: Path) -> dict[str, Any]:
    """使用纯标准库 OpenXML 解析 .pptx 模板的尺寸、母版、版式、占位符、主题色与字体。"""
    info: dict[str, Any] = {
        "path": str(pptx_path),
        "name": pptx_path.name,
        "valid_zip": False,
        "slide_size_emu": {"cx": 12192000, "cy": 6858000},
        "aspect_ratio": "16:9",
        "slide_count": 0,
        "layouts": [],
        "theme_colors": {},
        "theme_fonts": {},
        "has_footer_placeholder": False,
        "warnings": [],
    }
    try:
        with zipfile.ZipFile(pptx_path, "r") as zf:
            names = set(zf.namelist())
            info["valid_zip"] = zf.testzip() is None
            if not info["valid_zip"]:
                info["warnings"].append("模板 ZIP CRC 校验异常")

            if "ppt/presentation.xml" in names:
                root = ET.fromstring(zf.read("ppt/presentation.xml"))
                sld_sz = root.find("p:sldSz", OOXML_NS)
                if sld_sz is not None:
                    cx = int(sld_sz.attrib.get("cx", "12192000"))
                    cy = int(sld_sz.attrib.get("cy", "6858000"))
                    info["slide_size_emu"] = {"cx": cx, "cy": cy}
                    ratio = cx / cy if cy else 16 / 9
                    if abs(ratio - 16 / 9) < 0.08:
                        info["aspect_ratio"] = "16:9"
                    elif abs(ratio - 4 / 3) < 0.08:
                        info["aspect_ratio"] = "4:3"
                    else:
                        info["aspect_ratio"] = f"{ratio:.2f}:1"
                sld_ids = root.findall("p:sldIdLst/p:sldId", OOXML_NS)
                info["slide_count"] = len(sld_ids)

            # 解析主题色与字体
            theme_files = sorted(n for n in names if n.startswith("ppt/theme/theme") and n.endswith(".xml"))
            if theme_files:
                troot = ET.fromstring(zf.read(theme_files[0]))
                clr_scheme = troot.find(".//a:clrScheme", OOXML_NS)
                if clr_scheme is not None:
                    for tag in ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4"):
                        node = clr_scheme.find(f"a:{tag}", OOXML_NS)
                        if node is not None:
                            srgb = node.find("a:srgbClr", OOXML_NS)
                            sys_clr = node.find("a:sysClr", OOXML_NS)
                            if srgb is not None and "val" in srgb.attrib:
                                info["theme_colors"][tag] = "#" + srgb.attrib["val"].upper()
                            elif sys_clr is not None and "lastClr" in sys_clr.attrib:
                                info["theme_colors"][tag] = "#" + sys_clr.attrib["lastClr"].upper()
                font_scheme = troot.find(".//a:fontScheme", OOXML_NS)
                if font_scheme is not None:
                    for role in ("majorFont", "minorFont"):
                        rnode = font_scheme.find(f"a:{role}", OOXML_NS)
                        if rnode is not None:
                            latin = rnode.find("a:latin", OOXML_NS)
                            ea = rnode.find("a:ea", OOXML_NS)
                            info["theme_fonts"][role] = {
                                "latin": latin.attrib.get("typeface", "") if latin is not None else "",
                                "ea": ea.attrib.get("typeface", "") if ea is not None else "",
                            }

            # 解析全部 slideLayout 与占位符
            layout_files = sorted(
                n for n in names
                if re.match(r"^ppt/slideLayouts/slideLayout\d+\.xml$", n)
            )
            for lf in layout_files:
                lroot = ET.fromstring(zf.read(lf))
                ltype = lroot.attrib.get("type", "")
                c_sld = lroot.find("p:cSld", OOXML_NS)
                lname = c_sld.attrib.get("name", "") if c_sld is not None else ""
                phs: list[dict[str, str]] = []
                for ph in lroot.findall(".//p:ph", OOXML_NS):
                    ptype = ph.attrib.get("type", "body")
                    pidx = ph.attrib.get("idx", "")
                    phs.append({"type": ptype, "idx": pidx})
                    if ptype in ("ftr", "sldNum", "dt"):
                        info["has_footer_placeholder"] = True
                info["layouts"].append({
                    "part": lf,
                    "name": lname,
                    "type": ltype,
                    "placeholders": phs,
                })
    except Exception as exc:
        info["warnings"].append(f"模板解析失败: {exc}")
    return info


def _ocr_pdf_pages(pdf_path: Path, page_indices: list[int], tools: dict[str, Any]) -> dict[int, str]:
    """当 PDF 为扫描图且具备 tesseract 时执行 OCR（仅处理缺失文本页）。"""
    ocr_texts: dict[int, str] = {}
    tess = tools["cli_commands"].get("tesseract")
    pdftoppm = tools["cli_commands"].get("pdftoppm")
    if not tess:
        return ocr_texts
    with tempfile.TemporaryDirectory(prefix="ppt_ocr_") as td:
        tmp = Path(td)
        for pno in page_indices:
            img_path = tmp / f"page_{pno}.png"
            rendered = False
            if pdftoppm:
                res = subprocess.run(
                    [pdftoppm, "-png", "-r", "200", "-f", str(pno), "-l", str(pno), "-singlefile", str(pdf_path), str(tmp / f"page_{pno}")],
                    capture_output=True, text=True, timeout=60,
                )
                rendered = res.returncode == 0 and img_path.exists()
            elif tools["python_modules"].get("fitz"):
                try:
                    import fitz  # type: ignore
                    doc = fitz.open(str(pdf_path))
                    page = doc[pno - 1]
                    pix = page.get_pixmap(dpi=200)
                    pix.save(str(img_path))
                    doc.close()
                    rendered = img_path.exists()
                except Exception:
                    rendered = False
            if not rendered:
                continue
            for lang_arg in ("chi_sim+eng", "eng"):
                proc = subprocess.run(
                    [tess, str(img_path), "stdout", "-l", lang_arg],
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    ocr_texts[pno] = proc.stdout.strip()
                    break
    return ocr_texts


def extract_pdf_pages(pdf_path: Path, tools: dict[str, Any]) -> tuple[list[dict[str, Any]], str, list[str]]:
    """按原生工具优先级提取 PDF 分页文本，识别加密 PDF 与扫描图。"""
    warnings: list[str] = []
    pages: list[dict[str, Any]] = []
    mode = "none"

    # 1) pdftotext（保留布局与换页符）
    pdftotext = tools["cli_commands"].get("pdftotext")
    if pdftotext:
        try:
            proc = subprocess.run(
                [pdftotext, "-layout", "-enc", "UTF-8", str(pdf_path), "-"],
                capture_output=True, timeout=90,
            )
            stderr = proc.stderr.decode("utf-8", errors="replace")
            if "password" in stderr.lower() or "encrypted" in stderr.lower():
                warnings.append(f"ENCRYPTED_PDF: {pdf_path.name} 受密码保护，pdftotext 无法解密读取。")
                return [], "encrypted", warnings
            if proc.returncode == 0:
                raw_txt = normalize_pdf_text(proc.stdout.decode("utf-8", errors="replace"))
                chunks = raw_txt.split("\f")
                # 丢弃末尾因换页产生的空串
                while chunks and not chunks[-1].strip():
                    chunks.pop()
                for idx, chunk in enumerate(chunks, 1):
                    pages.append({"page": idx, "text": chunk.strip(), "source_mode": "pdftotext"})
                mode = "pdftotext"
        except Exception as exc:
            warnings.append(f"pdftotext 调用失败，尝试回退: {exc}")

    # 2) PyMuPDF (fitz)
    if not pages and tools["python_modules"].get("fitz"):
        try:
            import fitz  # type: ignore
            doc = fitz.open(str(pdf_path))
            if doc.is_encrypted and not doc.authenticate(""):
                doc.close()
                warnings.append(f"ENCRYPTED_PDF: {pdf_path.name} 受密码保护，PyMuPDF 无法空密码解密。")
                return [], "encrypted", warnings
            for idx in range(len(doc)):
                try:
                    txt = normalize_pdf_text(doc[idx].get_text("text") or "")
                except Exception as pexc:
                    txt = ""
                    warnings.append(f"fitz 第 {idx + 1} 页读取失败: {pexc}")
                pages.append({"page": idx + 1, "text": txt.strip(), "source_mode": "fitz"})
            doc.close()
            mode = "fitz"
        except Exception as exc:
            warnings.append(f"fitz 提取失败，尝试回退: {exc}")

    # 3) pypdf / PyPDF2
    for mod_name in ("pypdf", "PyPDF2"):
        if not pages and tools["python_modules"].get(mod_name):
            try:
                mod = __import__(mod_name)
                reader = mod.PdfReader(str(pdf_path))
                if getattr(reader, "is_encrypted", False):
                    try:
                        dec = reader.decrypt("")
                    except Exception:
                        dec = 0
                    if not dec:
                        warnings.append(f"ENCRYPTED_PDF: {pdf_path.name} 受密码保护，{mod_name} 无法解密。")
                        return [], "encrypted", warnings
                # 逐页容错提取（避免单个损坏页拖垮整篇 PDF）
                page_list = list(reader.pages)
                for idx, p in enumerate(page_list, 1):
                    try:
                        txt = normalize_pdf_text(p.extract_text() or "")
                    except Exception as pexc:
                        txt = ""
                        warnings.append(f"{mod_name} 第 {idx} 页提取异常: {pexc}")
                    pages.append({"page": idx, "text": txt.strip(), "source_mode": mod_name})
                mode = mod_name
                break
            except Exception as exc:
                low_exc = str(exc).lower()
                if "decrypt" in low_exc or "password" in low_exc or "encrypt" in low_exc:
                    warnings.append(f"ENCRYPTED_PDF: {pdf_path.name} 受密码保护，{mod_name} 无法解密: {exc}")
                    return [], "encrypted", warnings
                warnings.append(f"{mod_name} 提取失败: {exc}")

    # 4) pdfplumber
    if not pages and tools["python_modules"].get("pdfplumber"):
        try:
            import pdfplumber  # type: ignore
            with pdfplumber.open(str(pdf_path)) as pdf:
                for idx, p in enumerate(pdf.pages, 1):
                    try:
                        txt = normalize_pdf_text(p.extract_text() or "")
                    except Exception as pexc:
                        txt = ""
                        warnings.append(f"pdfplumber 第 {idx} 页提取异常: {pexc}")
                    pages.append({"page": idx, "text": txt.strip(), "source_mode": "pdfplumber"})
            mode = "pdfplumber"
        except Exception as exc:
            low_exc = str(exc).lower()
            if "password" in low_exc or "encrypt" in low_exc:
                warnings.append(f"ENCRYPTED_PDF: {pdf_path.name} 受密码保护，pdfplumber 无法解密。")
                return [], "encrypted", warnings
            warnings.append(f"pdfplumber 提取失败: {exc}")

    if not pages:
        if not tools["has_pdf_text_tool"]:
            warnings.append(
                f"PDF_TOOL_MISSING: 当前环境无 pdftotext/fitz/pypdf/PyPDF2/pdfplumber，无法解析 {pdf_path.name} 正文。"
            )
        else:
            warnings.append(f"PDF_EMPTY: 未从 {pdf_path.name} 提取到有效页面。")
        return [], "unavailable", warnings

    # 检测空文本页与扫描版/低文本页，必要时尝试 OCR
    empty_pages = [p["page"] for p in pages if not re.sub(r"\s+", "", p["text"])]
    sparse_pages = [
        p["page"] for p in pages
        if len(re.sub(r"\s+", "", p["text"])) < 40
    ]
    if empty_pages:
        warnings.append(f"EMPTY_PDF_PAGES: 第 {empty_pages} 页未提取到任何文本字符。")
    if sparse_pages:
        if tools["has_ocr_tool"] and tools["has_pdf_render_tool"]:
            ocr_map = _ocr_pdf_pages(pdf_path, sparse_pages[:12], tools)
            for p in pages:
                if p["page"] in ocr_map:
                    p["text"] = ocr_map[p["page"]]
                    p["source_mode"] = "ocr_tesseract"
            remaining = [pno for pno in sparse_pages if pno not in ocr_map]
            if ocr_map:
                warnings.append(
                    f"OCR_USED: 第 {sorted(ocr_map.keys())} 页为低文本/扫描页，已使用 Tesseract OCR 提取，关键数字需重点复核。"
                )
            if remaining:
                warnings.append(f"OCR_INCOMPLETE: 第 {remaining} 页仍几乎无文本（可能为纯图页或公式图像）。")
            mode = f"{mode}+ocr" if ocr_map else mode
        else:
            warnings.append(
                f"OCR_REQUIRED: 第 {sparse_pages} 页有效字符不足 40（疑似扫描 PDF 或纯图页），且当前环境缺少 OCR 或 PDF 渲染工具。"
            )

    return pages, mode, warnings


def extract_text_file_pages(path: Path) -> tuple[list[dict[str, Any]], str]:
    """读取 .md/.txt/.tex/.rst 文件并按换页标记或逻辑分节拆页。"""
    text, enc = read_text_safe(path)
    # 若含显式分页标记则按分页标记拆分
    if "\f" in text:
        chunks = [c.strip() for c in text.split("\f") if c.strip()]
    elif re.search(r"^(?:---\s*page\s+\d+\s*---|\\newpage|\\clearpage)\s*$", text, re.I | re.M):
        chunks = [
            c.strip()
            for c in re.split(r"^(?:---\s*page\s+\d+\s*---|\\newpage|\\clearpage)\s*$", text, flags=re.I | re.M)
            if c.strip()
        ]
    else:
        chunks = [text.strip()] if text.strip() else []
    pages = [{"page": idx, "text": c, "source_mode": f"text({enc})"} for idx, c in enumerate(chunks, 1)]
    return pages, f"text({enc})"


def _split_sentences(text: str) -> list[str]:
    """委托公共模块的中英文学术保护切句（兼容旧调用）。"""
    return split_sentences_academic(text)


def parse_paper_structure(
    doc_records: list[dict[str, Any]],
) -> dict[str, Any]:
    """从全部文档页面中提取标题、作者、年份、章节骨架、图表/公式清单、数值锚点与局限段落。"""
    title = ""
    authors = ""
    year = ""
    sections: list[dict[str, Any]] = []
    figures_tables: dict[str, dict[str, Any]] = {}
    number_anchors: list[dict[str, Any]] = []
    limitation_sentences: list[dict[str, Any]] = []
    all_ref_mentions: set[str] = set()
    corpus_texts: list[str] = []

    current_section: dict[str, Any] = {
        "title": "Overview",
        "role": "problem",
        "source_file": "",
        "start_page": 1,
        "end_page": 1,
        "lines": [],
        "page_map": [],  # list of (page, line)
    }

    def flush_section() -> None:
        if current_section["lines"]:
            text_block = "\n".join(current_section["lines"]).strip()
            if text_block:
                sections.append({
                    "title": current_section["title"],
                    "role": current_section["role"],
                    "source_file": current_section["source_file"],
                    "start_page": current_section["start_page"],
                    "end_page": current_section["end_page"],
                    "text": text_block,
                    "sentences": _split_sentences(text_block),
                    "page_map": current_section["page_map"][:200],
                })

    for doc in doc_records:
        src = doc["source_file"]
        for pinfo in doc["pages"]:
            pno = pinfo["page"]
            ptext = pinfo["text"]
            if not ptext:
                continue
            corpus_texts.append(ptext)
            if not current_section["source_file"]:
                current_section["source_file"] = src
                current_section["start_page"] = pno

            lines = ptext.splitlines()
            for raw_ln in lines:
                ln = raw_ln.strip()
                if not ln:
                    continue

                # LaTeX 标题/作者探测
                if not title:
                    m_lt = LATEX_TITLE_RE.search(ln)
                    if m_lt:
                        title = m_lt.group(1).strip()
                        continue
                if not authors:
                    m_la = LATEX_AUTHOR_RE.search(ln)
                    if m_la:
                        authors = re.sub(r"\\and", ", ", m_la.group(1)).strip()
                        continue

                # 识别标题行（Markdown / LaTeX / 常见编号节）
                heading_text = ""
                md_m = MD_HEADING_RE.match(ln)
                tex_m = TEX_SECTION_RE.search(ln)
                if md_m:
                    level = len(md_m.group(1))
                    ht = md_m.group(2).strip()
                    if level == 1 and not title:
                        title = ht
                        continue
                    heading_text = ht
                elif tex_m:
                    heading_text = tex_m.group(1).strip()
                else:
                    num_m = NUM_HEADING_RE.match(ln)
                    if num_m and len(ln) <= 72 and not ln.endswith((".", "。", ",", "，", "%")):
                        cand = num_m.group(2).strip()
                        if classify_section_role(cand) != "other" or re.match(r"^\d+\s", ln):
                            heading_text = f"{num_m.group(1)} {cand}"
                    elif (
                        len(ln) <= 45
                        and not ln.startswith(("|", "-", "*", "•", ">", "`"))
                        and ln.count("|") < 2
                        and classify_section_role(ln) != "other"
                        and not re.search(r"\d+%|\.\d", ln)
                        and not ln.endswith((".", "。", ",", "，", ";", "；"))
                        and not CAPTION_LINE_RE.match(ln)
                    ):
                        heading_text = ln

                # 首行非标记标题兜底（PDF 首页）
                if not title and pno == 1 and not heading_text and 8 <= len(ln) <= 140 and not ln.startswith(("-", "*", "|", "Abstract", "摘要")):
                    if len(ln.split()) >= 3 or len(re.findall(r"[\u4e00-\u9fff]", ln)) >= 6:
                        title = ln
                        continue

                if not authors and pno == 1 and title and ln != title and not heading_text:
                    if re.search(r"(?:authors?|作者|university|institute|department|@|实验室|大学|学院)", ln, re.I) or ("," in ln and len(ln) <= 120 and not re.search(r"\.\s", ln)):
                        authors = re.sub(r"^(?:authors?|作者)\s*[:：]\s*", "", ln, flags=re.I).strip()

                if not year:
                    ym = YEAR_RE.search(ln)
                    if ym and (pno == 1 or "date" in ln.lower() or "year" in ln.lower() or "发表" in ln):
                        year = ym.group(1)

                if heading_text:
                    flush_section()
                    current_section = {
                        "title": heading_text,
                        "role": classify_section_role(heading_text),
                        "source_file": src,
                        "start_page": pno,
                        "end_page": pno,
                        "lines": [],
                        "page_map": [],
                    }
                    continue

                # 图表/公式题注行识别
                cap_m = CAPTION_LINE_RE.match(ln)
                if cap_m:
                    lbl = cap_m.group("label").strip()
                    cap_body = cap_m.group("caption").strip()
                    cid = normalize_ref_id(lbl)
                    kind = cid.split(":", 1)[0] if ":" in cid else "fig"
                    vtype = classify_visual_type(kind, cap_body)
                    entry = figures_tables.setdefault(
                        cid,
                        {
                            "id": cid,
                            "display_label": lbl,
                            "kind": kind,
                            "visual_type": vtype,
                            "caption": cap_body,
                            "source_file": src,
                            "page": pno,
                            "section": current_section["title"],
                            "numbers": extract_quant_numbers(cap_body),
                            "mention_count": 0,
                        },
                    )
                    # 若先前只有占位记录，用完整题注覆盖
                    if len(cap_body) > len(entry.get("caption", "")):
                        entry["caption"] = cap_body
                        entry["visual_type"] = vtype
                        entry["page"] = pno
                        entry["section"] = current_section["title"]
                        entry["numbers"] = extract_quant_numbers(cap_body)
                    all_ref_mentions.add(cid)

                current_section["end_page"] = max(current_section["end_page"], pno)
                current_section["lines"].append(ln)
                current_section["page_map"].append((pno, ln))

                # 统计正文引用图表 ID 并收集上下文句子（供跨模态图文匹配）
                for rid in extract_ref_ids(ln):
                    all_ref_mentions.add(rid)
                    if rid in figures_tables:
                        figures_tables[rid]["mention_count"] += 1
                        ctxs = figures_tables[rid].setdefault("context_snippets", [])
                        if len(ctxs) < 5 and ln != figures_tables[rid].get("caption", "") and not cap_m:
                            ctxs.append(re.sub(r"\*{1,2}|`", "", ln).strip()[:180])

    flush_section()

    # 若未检测到显式年份，全局兜底首页或文档首个 20xx
    if not year:
        joined = "\n".join(corpus_texts)[:3000]
        ym = re.search(r"\b(20[12]\d)\b", joined)
        if ym:
            year = ym.group(1)

    # 汇总定量数值锚点表、Markdown 结构化表格与局限句子
    seen_anchor_keys: set[tuple[str, str]] = set()
    extracted_tables: list[dict[str, Any]] = []
    for sec in sections:
        extracted_tables.extend(
            parse_markdown_tables(
                sec["text"],
                source_file=sec["source_file"],
                page=sec["start_page"],
                section=sec["title"],
            )
        )
        for pno, ln in sec["page_map"]:
            if ln.startswith("|") and re.match(r"^[|\s:\-]+$", ln):
                continue
            nums = extract_quant_numbers(ln)
            refs = extract_ref_ids(ln)
            if nums:
                # 清理 Markdown 粗体/表格符作为原句锚点
                anchor_txt = re.sub(r"\*{1,2}|`", "", ln).strip()
                if len(anchor_txt) > 180:
                    anchor_txt = anchor_txt[:177] + "…"
                for nval in nums:
                    norm_n = normalize_number_token(nval)
                    key = (norm_n, sec["title"])
                    if key in seen_anchor_keys:
                        continue
                    seen_anchor_keys.add(key)
                    number_anchors.append({
                        "raw": nval,
                        "normalized": norm_n,
                        "source_file": sec["source_file"],
                        "page": pno,
                        "section": sec["title"],
                        "section_role": sec["role"],
                        "ref_ids": refs,
                        "quote_anchor": anchor_txt,
                    })
            if sec["role"] == "limitation" or re.search(
                r"(?:limitation|caveat|fail(?:s|ed|ure)?|cannot|not generalize|only tested|small sample|bias|assumption|局限|不足|仅在|尚未|无法泛化|样本量|假设|风险|边界)",
                ln,
                re.I,
            ):
                if len(ln) >= 12 and not ln.startswith("#"):
                    lim_txt = re.sub(r"^[-*•]\s*", "", ln).strip()
                    limitation_sentences.append({
                        "text": lim_txt,
                        "source_file": sec["source_file"],
                        "page": pno,
                        "section": sec["title"],
                        "numbers": nums,
                        "ref_ids": refs,
                    })

    # 按正文引用上下文二次精判 visual_type，并为每句绑定精确页码（供 MMR 论断锚点溯源）
    for ft in figures_tables.values():
        ctxs = ft.get("context_snippets") or []
        if ctxs and ft.get("visual_type") == "figure_unspecified":
            ft["visual_type"] = classify_visual_type(ft["kind"], ft.get("caption", ""), " ".join(ctxs))

    # 若正文引用了某些图表 ID 但没有显式题注行，也诚实登记为 uncaptioned_mention
    for rid in sorted(all_ref_mentions):
        if rid not in figures_tables:
            kind = rid.split(":", 1)[0]
            figures_tables[rid] = {
                "id": rid,
                "display_label": rid,
                "kind": kind,
                "visual_type": "table" if kind == "table" else ("equation" if kind == "eq" else "figure_unspecified"),
                "caption": "",
                "source_file": doc_records[0]["source_file"] if doc_records else "",
                "page": None,
                "section": "",
                "numbers": [],
                "mention_count": 1,
                "uncaptioned": True,
            }

    full_text = "\n".join(corpus_texts)
    lang = detect_language(full_text)
    if not title:
        title = Path(doc_records[0]["source_file"]).stem if doc_records else "Untitled Research Paper"

    # 去重局限句
    uniq_lims: list[dict[str, Any]] = []
    seen_lim: set[str] = set()
    for item in limitation_sentences:
        k = re.sub(r"\s+", "", item["text"].lower())[:60]
        if k not in seen_lim:
            seen_lim.add(k)
            uniq_lims.append(item)

    return {
        "title": title,
        "authors": authors or "未在首页显式识别 / Not explicitly identified",
        "year": year or "",
        "language": lang,
        "sections": [
            {
                "title": s["title"],
                "role": s["role"],
                "source_file": s["source_file"],
                "start_page": s["start_page"],
                "end_page": s["end_page"],
                "text": s["text"],
                "sentences": s["sentences"],
                "sentence_meta": [
                    {
                        "text": st,
                        "page": next((pno for pno, pln in s["page_map"] if st[:16] in pln or pln[:16] in st), s["start_page"]),
                        "section": s["title"],
                        "role": s["role"],
                        "source_file": s["source_file"],
                    }
                    for st in s["sentences"]
                ],
            }
            for s in sections
        ],
        "figures_tables": list(figures_tables.values()),
        "tables": extracted_tables[:10],
        "known_ref_ids": sorted(figures_tables.keys()),
        "number_anchors": number_anchors,
        "limitations": uniq_lims[:20],
        "full_text_excerpt": full_text[:120000],
        "total_chars": len(full_text),
    }


def match_image_to_ref(img_name: str) -> str:
    """根据图像文件名猜测关联图号（如 fig1.png -> fig:1）。"""
    stem = Path(img_name).stem
    m = re.search(r"(?:fig(?:ure)?|图)[_\-\s]*(\d+[a-zA-Z]?)", stem, re.I)
    if m:
        return f"fig:{m.group(1).lower()}"
    m2 = re.search(r"(?:table|tbl|表)[_\-\s]*(\d+[a-zA-Z]?)", stem, re.I)
    if m2:
        return f"table:{m2.group(1).lower()}"
    return ""


def extract_all(
    input_dir: Path,
    case_json_path: Path | None = None,
    task_md_path: Path | None = None,
    init_result_path: Path | None = None,
) -> dict[str, Any]:
    tools = detect_tools()
    input_hashes = snapshot_input_hashes(input_dir)
    warnings: list[str] = []

    cj_path = case_json_path or (input_dir / "case.json")
    tmd_path = task_md_path or (input_dir / "task.md")
    case_json = read_json_safe(cj_path) if cj_path.exists() else {}
    task_md = read_text_safe(tmd_path)[0] if tmd_path.exists() else ""
    constraints = extract_case_constraints(case_json, task_md)

    doc_records: list[dict[str, Any]] = []
    templates: list[dict[str, Any]] = []
    images: list[dict[str, Any]] = []
    source_files: list[str] = []

    if not input_dir.exists():
        warnings.append(f"输入目录不存在: {input_dir}")
    else:
        meta_names = {"case.json", "task.md"}
        all_files = sorted(p for p in input_dir.rglob("*") if p.is_file() and not p.is_symlink())
        for fp in all_files:
            rel = fp.relative_to(input_dir).as_posix()
            ext = fp.suffix.lower()
            if ext == ".pptx":
                tinfo = inspect_pptx_template(fp)
                tinfo["rel_path"] = rel
                templates.append(tinfo)
                source_files.append(rel)
                warnings.extend(tinfo["warnings"])
                continue
            if ext in (".png", ".jpg", ".jpeg"):
                sz = get_image_size(fp)
                images.append({
                    "rel_path": rel,
                    "path": str(fp),
                    "width": sz[0] if sz else None,
                    "height": sz[1] if sz else None,
                    "matched_ref_id": match_image_to_ref(fp.name),
                })
                source_files.append(rel)
                continue
            if fp.name.lower() in meta_names and fp.parent == input_dir:
                continue
            if ext == ".pdf":
                pages, mode, pdf_warns = extract_pdf_pages(fp, tools)
                warnings.extend(pdf_warns)
                source_files.append(rel)
                doc_records.append({
                    "source_file": rel,
                    "file_type": "pdf",
                    "extraction_mode": mode,
                    "page_count": len(pages),
                    "pages": pages,
                })
            elif ext in (".md", ".txt", ".tex", ".rst"):
                pages, mode = extract_text_file_pages(fp)
                source_files.append(rel)
                doc_records.append({
                    "source_file": rel,
                    "file_type": ext.lstrip("."),
                    "extraction_mode": mode,
                    "page_count": len(pages),
                    "pages": pages,
                })
            elif ext == ".json":
                try:
                    jdata = read_json_safe(fp)
                    txt = json_to_readable_text(jdata)
                    if txt.strip():
                        source_files.append(rel)
                        doc_records.append({
                            "source_file": rel,
                            "file_type": "json",
                            "extraction_mode": "json_flatten",
                            "page_count": 1,
                            "pages": [{"page": 1, "text": txt, "source_mode": "json"}],
                        })
                except Exception as exc:
                    warnings.append(f"JSON 读取失败 {rel}: {exc}")

    # 如果没找到单独论文文件但 task.md 足够长，记录告警并允许作为兜底上下文
    if not doc_records and task_md.strip():
        warnings.append("NO_PAPER_FILE: 未在输入目录找到 PDF/MD/TXT/TeX 论文正文，仅基于 task.md 建档，请核实材料是否缺失。")
        doc_records.append({
            "source_file": "task.md",
            "file_type": "md",
            "extraction_mode": "fallback_task_md",
            "page_count": 1,
            "pages": [{"page": 1, "text": task_md, "source_mode": "task_md"}],
        })

    # 若 case.json 指定 template_hint，优先将该模板排在第一位
    if constraints.get("template_hint") and len(templates) > 1:
        hint = Path(constraints["template_hint"]).name.lower()
        templates.sort(key=lambda t: (0 if hint in t.get("name", "").lower() or hint in t.get("rel_path", "").lower() else 1))

    paper = parse_paper_structure(doc_records)
    if constraints["language"] in ("zh", "en"):
        paper["language"] = constraints["language"]

    digest: dict[str, Any] = {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "input_dir": str(input_dir),
        "case_id": constraints["case_id"],
        "constraints": constraints,
        "tools": tools,
        "input_hashes": input_hashes,
        "source_files": source_files,
        "templates": templates,
        "images": images,
        "documents": [
            {
                "source_file": d["source_file"],
                "file_type": d["file_type"],
                "extraction_mode": d["extraction_mode"],
                "page_count": d["page_count"],
            }
            for d in doc_records
        ],
        "paper": paper,
        "warnings": warnings,
    }

    if init_result_path is not None:
        init_result_json(
            out_path=init_result_path,
            case_json=case_json,
            status="partial",
            sources=source_files,
            uncertainty=warnings,
            change_log=[{
                "timestamp": utc_now_iso(),
                "stage": "extract_paper",
                "summary": f"完成输入探查（{len(doc_records)} 份文档、{len(templates)} 份模板、{len(images)} 张图片）",
            }],
            extra={
                "paper_title": paper["title"],
                "warnings": warnings,
            },
        )
    return digest


def json_to_readable_text(data: Any, prefix: str = "") -> str:
    lines: list[str] = []
    if isinstance(data, dict):
        for k, v in data.items():
            key_lbl = f"{prefix}{k}" if not prefix else f"{prefix}.{k}"
            if isinstance(v, (dict, list)):
                lines.append(json_to_readable_text(v, key_lbl))
            elif v is not None:
                lines.append(f"{key_lbl}: {v}")
    elif isinstance(data, list):
        for idx, item in enumerate(data):
            lines.append(json_to_readable_text(item, f"{prefix}[{idx}]"))
    else:
        lines.append(f"{prefix}: {data}")
    return "\n".join(x for x in lines if x.strip())


def main() -> int:
    parser = argparse.ArgumentParser(description="提取论文结构、图表编号、数值锚点与模板元数据")
    parser.add_argument("--input-dir", required=True, help="输入目录（只读）")
    parser.add_argument("--out", required=True, help="输出 paper_digest.json 路径")
    parser.add_argument("--case-json", default="", help="可选 case.json 路径")
    parser.add_argument("--task-md", default="", help="可选 task.md 路径")
    parser.add_argument("--init-result", default="", help="可选初始化 result.json 路径")
    args = parser.parse_args()

    digest = extract_all(
        input_dir=Path(args.input_dir),
        case_json_path=Path(args.case_json) if args.case_json else None,
        task_md_path=Path(args.task_md) if args.task_md else None,
        init_result_path=Path(args.init_result) if args.init_result else None,
    )
    out_path = Path(args.out)
    write_json(out_path, digest)
    paper = digest["paper"]
    print(
        f"[extract_paper] 完成: title={paper['title'][:40]!r}, "
        f"sections={len(paper['sections'])}, refs={len(paper['figures_tables'])}, "
        f"numbers={len(paper['number_anchors'])}, templates={len(digest['templates'])}, "
        f"warnings={len(digest['warnings'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
