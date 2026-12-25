#!/usr/bin/env python3
"""学术 PPT 产物独立核验脚本（失败返回非 0 退出码）。

核验项：
1. 输入 SHA-256 不可变性
2. .pptx ZIP CRC、全部 XML/rels 合法性、关系目标零断链、Content_Types 闭环、notesSlide 齐备
3. 页数上限合规
4. 演讲备注与页内文字去重检查（防复制粘贴）
5. evidence_map 全页覆盖 + 图表编号存在性 + 定量数值保真对账（防捏造图号与数字改写）
6. 文本框溢出与最小字号估算
7. result.json 契约键/case_id 完整性与 render_status 诚实性核查
"""

from __future__ import annotations

import argparse
import posixpath
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ppt_common import (
    compute_overlap_metrics,
    estimate_text_wrap_lines,
    extract_case_constraints,
    extract_quant_numbers,
    extract_ref_ids,
    normalize_number_token,
    normalize_ref_id,
    read_json_safe,
    sha256_file,
    utc_now_iso,
    write_json,
)

EMU_PER_PT = 12700.0
NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}

SKIP_CONTENT_SHAPE_NAMES = {
    "SlideNumber", "EvidenceFooter", "CoverFooter", "CoverMeta",
    "RoleBadge", "VisualHeader", "DeckHeaderTag", "CoverBadge",
    "PipelineStepNum", "PipelineArrow",
}


def _resolve_rel_target(rels_file: str, target: str) -> str:
    """将 .rels 文件中的相对 Target 解析为 ZIP 内规范路径。"""
    if target.startswith("/"):
        return target.lstrip("/")
    # ppt/slides/_rels/slide1.xml.rels -> base dir = ppt/slides
    parts = rels_file.split("/")
    if "_rels" in parts:
        idx = parts.index("_rels")
        base_dir = "/".join(parts[:idx])
    else:
        base_dir = posixpath.dirname(rels_file)
    joined = posixpath.join(base_dir, target) if base_dir else target
    return posixpath.normpath(joined).lstrip("/")


def _extract_slide_texts_and_boxes(sroot: ET.Element) -> tuple[str, str, list[dict[str, Any]]]:
    """从 slide XML 提取 (主内容文本, 全部文本, 文本框几何信息列表)。"""
    main_parts: list[str] = []
    all_parts: list[str] = []
    boxes: list[dict[str, Any]] = []
    sp_tree = sroot.find(".//p:spTree", NS)
    if sp_tree is None:
        return "", "", []
    for sp in sp_tree.findall("p:sp", NS):
        c_nv = sp.find("p:nvSpPr/p:cNvPr", NS)
        sname = c_nv.attrib.get("name", "") if c_nv is not None else ""
        tx = sp.find("p:txBody", NS)
        if tx is None:
            continue
        sp_lines: list[str] = []
        font_pts: list[float] = []
        for p in tx.findall("a:p", NS):
            p_txt = "".join((t.text or "") for t in p.findall(".//a:t", NS)).strip()
            if p_txt:
                sp_lines.append(p_txt)
            for rpr in p.findall(".//a:rPr", NS):
                if rpr.attrib.get("sz"):
                    try:
                        font_pts.append(int(rpr.attrib["sz"]) / 100.0)
                    except ValueError:
                        pass
        joined = "\n".join(sp_lines).strip()
        if not joined:
            continue
        all_parts.append(joined)
        if sname not in SKIP_CONTENT_SHAPE_NAMES and not sname.startswith("VisualPlaceholder"):
            main_parts.append(joined)
        xfrm = sp.find("p:spPr/a:xfrm", NS)
        if xfrm is not None:
            ext = xfrm.find("a:ext", NS)
            if ext is not None:
                w_pt = int(ext.attrib.get("cx", "0")) / EMU_PER_PT
                h_pt = int(ext.attrib.get("cy", "0")) / EMU_PER_PT
                fpt = min(font_pts) if font_pts else 12.0
                boxes.append({
                    "name": sname,
                    "w_pt": round(w_pt, 1),
                    "h_pt": round(h_pt, 1),
                    "min_font_pt": fpt,
                    "text": joined,
                })
    # 提取原生表格 (<p:graphicFrame>//a:tbl) 文本用于数值与图号保真对账
    for gf in sp_tree.findall("p:graphicFrame", NS):
        for tr in gf.findall(".//a:tbl/a:tr", NS):
            cell_texts: list[str] = []
            for tc in tr.findall("a:tc", NS):
                ct = "".join((t.text or "") for t in tc.findall(".//a:t", NS)).strip()
                if ct:
                    cell_texts.append(ct)
            if cell_texts:
                row_line = " | ".join(cell_texts)
                all_parts.append(row_line)
                main_parts.append(row_line)
    return "\n".join(main_parts), "\n".join(all_parts), boxes


def _extract_notes_text(nroot: ET.Element) -> str:
    """只抽取备注正文占位符（排除页码占位符）。"""
    parts: list[str] = []
    for sp in nroot.findall(".//p:sp", NS):
        ph = sp.find("p:nvSpPr/p:nvPr/p:ph", NS)
        if ph is not None and ph.attrib.get("type") == "sldNum":
            continue
        tx = sp.find("p:txBody", NS)
        if tx is None:
            continue
        for p in tx.findall("a:p", NS):
            t = "".join((x.text or "") for x in p.findall(".//a:t", NS)).strip()
            if t:
                parts.append(t)
    return "\n".join(parts)


def verify_all(
    out_dir: Path,
    digest_path: Path | None = None,
    case_json_path: Path | None = None,
    input_dir: Path | None = None,
    max_slides_override: int | None = None,
    out_report: Path | None = None,
) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    def add_check(name: str, passed: bool, detail: str, severity: str = "error") -> None:
        checks.append({"check": name, "passed": passed, "severity": severity, "detail": detail})
        if not passed:
            if severity == "error":
                errors.append(f"[{name}] {detail}")
            else:
                warnings.append(f"[{name}] {detail}")

    pptx_path = out_dir / "presentation.pptx"
    ev_json_path = out_dir / "evidence_map.json"
    result_path = out_dir / "result.json"
    render_rep_path = out_dir / "render_report.json"
    manifest_path = out_dir / "build_manifest.json"
    applied_spec_path = out_dir / "deck_spec_applied.json"

    manifest = read_json_safe(manifest_path) if manifest_path.exists() else {}
    digest = read_json_safe(digest_path) if digest_path and digest_path.exists() else {}
    case_json = read_json_safe(case_json_path) if case_json_path and case_json_path.exists() else {}
    applied_spec = read_json_safe(applied_spec_path) if applied_spec_path.exists() else {}

    # 1. 输入不可变性检查
    recorded_hashes = manifest.get("input_hashes") or digest.get("input_hashes") or {}
    in_dir = input_dir or (Path(digest["input_dir"]) if digest.get("input_dir") else None)
    if recorded_hashes and in_dir and in_dir.exists():
        drifted: list[str] = []
        for rel, old_h in recorded_hashes.items():
            fp = in_dir / rel
            if not fp.exists() or sha256_file(fp) != old_h:
                drifted.append(rel)
        add_check("input_immutability", len(drifted) == 0, "输入文件 SHA-256 全部未变更。" if not drifted else f"输入文件被修改或缺失: {drifted}")
    else:
        add_check("input_immutability", True, "未提供基线哈希或输入目录，跳过哈希比对。", severity="warn")

    # 2. PPTX 包、XML、rels、Content_Types 完整性
    if not pptx_path.exists():
        add_check("pptx_exists", False, f"缺失产物: {pptx_path}")
        report = {
            "schema_version": "1.0",
            "generated_at": utc_now_iso(),
            "overall_passed": False,
            "errors": errors,
            "warnings": warnings,
            "checks": checks,
        }
        if out_report:
            write_json(out_report, report)
        return report

    slide_count = 0
    slide_records: list[dict[str, Any]] = []
    xml_parse_errors: list[str] = []
    broken_rels: list[str] = []
    missing_ct_parts: list[str] = []
    missing_notes: list[int] = []
    short_notes: list[int] = []
    layout_overflows: list[str] = []
    font_too_small: list[str] = []
    missing_ea_font_runs: list[str] = []
    bad_rpr_order_runs: list[str] = []

    try:
        with zipfile.ZipFile(pptx_path, "r") as zf:
            bad_crc = zf.testzip()
            add_check("pptx_zip_crc", bad_crc is None, "ZIP CRC 校验通过。" if bad_crc is None else f"ZIP 损坏条目: {bad_crc}")
            names = set(zf.namelist())
            required = {"[Content_Types].xml", "_rels/.rels", "ppt/presentation.xml", "ppt/_rels/presentation.xml.rels"}
            miss_req = sorted(required - names)
            add_check("pptx_required_parts", not miss_req, "必需 OOXML 核心部件齐备。" if not miss_req else f"缺失部件: {miss_req}")

            # 逐个解析全部 XML / rels 文件
            parsed_xml: dict[str, ET.Element] = {}
            for nm in sorted(names):
                if nm.endswith((".xml", ".rels")):
                    try:
                        parsed_xml[nm] = ET.fromstring(zf.read(nm))
                    except Exception as exc:
                        xml_parse_errors.append(f"{nm}: {exc}")
            add_check(
                "pptx_xml_well_formed",
                not xml_parse_errors,
                f"全部 {len(parsed_xml)} 个 XML/rels 解析通过。" if not xml_parse_errors else f"XML 解析失败: {xml_parse_errors[:5]}",
            )

            # 全部 .rels 关系目标零断链检查
            for nm, root in parsed_xml.items():
                if not nm.endswith(".rels"):
                    continue
                for rel in root:
                    if rel.attrib.get("TargetMode", "") == "External":
                        continue
                    tgt = rel.attrib.get("Target", "")
                    if not tgt:
                        continue
                    resolved = _resolve_rel_target(nm, tgt)
                    if resolved not in names:
                        broken_rels.append(f"{nm} -> {tgt} (resolved: {resolved})")
            add_check(
                "pptx_rels_integrity",
                not broken_rels,
                "全部 .rels 关系目标均存在于包内。" if not broken_rels else f"断链关系: {broken_rels[:5]}",
            )

            # Content_Types Override 闭环检查
            ct_declared: set[str] = set()
            if "[Content_Types].xml" in parsed_xml:
                for child in parsed_xml["[Content_Types].xml"]:
                    if child.tag.split("}")[-1] == "Override":
                        pn = child.attrib.get("PartName", "").lstrip("/")
                        ct_declared.add(pn)
                        if pn not in names:
                            missing_ct_parts.append(pn)
            add_check(
                "pptx_content_types",
                not missing_ct_parts,
                "Content_Types 声明与包内文件一致。" if not missing_ct_parts else f"Content_Types 指向缺失部件: {missing_ct_parts[:5]}",
            )

            # 根据 presentation.xml 顺序遍历全部 slide 与对应 notesSlide
            pres_root = parsed_xml.get("ppt/presentation.xml")
            pres_rels_root = parsed_xml.get("ppt/_rels/presentation.xml.rels")
            rid_to_target: dict[str, str] = {}
            if pres_rels_root is not None:
                for rel in pres_rels_root:
                    rid_to_target[rel.attrib.get("Id", "")] = rel.attrib.get("Target", "")

            ordered_slides: list[str] = []
            if pres_root is not None:
                for sid in pres_root.findall("p:sldIdLst/p:sldId", NS):
                    rid = sid.attrib.get(f"{{{NS['r']}}}id", "")
                    tgt = rid_to_target.get(rid, "")
                    if tgt:
                        part = _resolve_rel_target("ppt/_rels/presentation.xml.rels", tgt)
                        ordered_slides.append(part)
                        if part not in ct_declared:
                            missing_ct_parts.append(f"undeclared:{part}")
            slide_count = len(ordered_slides)
            add_check("pptx_has_slides", slide_count > 0, f"检测到 {slide_count} 张幻灯片。" if slide_count > 0 else "幻灯片数量为 0。")

            for idx, sp_part in enumerate(ordered_slides, 1):
                sroot = parsed_xml.get(sp_part)
                if sroot is None:
                    continue
                main_txt, all_txt, boxes = _extract_slide_texts_and_boxes(sroot)

                # 查找关联 notesSlide
                s_rels_name = posixpath.join(posixpath.dirname(sp_part), "_rels", posixpath.basename(sp_part) + ".rels")
                notes_txt = ""
                if s_rels_name in parsed_xml:
                    for rel in parsed_xml[s_rels_name]:
                        if rel.attrib.get("Type", "").endswith("/notesSlide"):
                            n_part = _resolve_rel_target(s_rels_name, rel.attrib.get("Target", ""))
                            nroot = parsed_xml.get(n_part)
                            if nroot is not None:
                                notes_txt = _extract_notes_text(nroot)
                            break
                if not notes_txt.strip():
                    missing_notes.append(idx)
                elif len(notes_txt.strip()) < 15:
                    short_notes.append(idx)

                # 文本框溢出、最小字号与 CJK 字体/XML 顺序检查
                for rpr in sroot.findall(".//a:rPr", NS):
                    tags = [el.tag.split("}")[-1] for el in list(rpr)]
                    if "solidFill" in tags and "latin" in tags and tags.index("solidFill") > tags.index("latin"):
                        bad_rpr_order_runs.append(f"slide {idx}")
                        break
                    if "latin" in tags and "ea" in tags and tags.index("latin") > tags.index("ea"):
                        bad_rpr_order_runs.append(f"slide {idx}")
                        break
                for r_el in sroot.findall(".//a:r", NS):
                    rt_el = r_el.find("a:t", NS)
                    rtxt = rt_el.text if rt_el is not None and rt_el.text else ""
                    if re.search(r"[\u4e00-\u9fff]", rtxt):
                        rpr = r_el.find("a:rPr", NS)
                        ea_el = rpr.find("a:ea", NS) if rpr is not None else None
                        if ea_el is None or not (ea_el.attrib.get("typeface") or "").strip():
                            missing_ea_font_runs.append(f"slide {idx}: {rtxt[:12]}")
                            break
                for b in boxes:
                    bname = b["name"]
                    if bname in SKIP_CONTENT_SHAPE_NAMES:
                        continue
                    floor_pt = 10.8 if bname == "BodyBullets" else 8.5
                    if b["min_font_pt"] < floor_pt and len(b["text"]) > 10:
                        font_too_small.append(f"slide {idx} {bname}: {b['min_font_pt']}pt")
                    est_lines = estimate_text_wrap_lines(b["text"], max(b["w_pt"] - 8, 12), b["min_font_pt"])
                    needed_h = est_lines * b["min_font_pt"] * 1.18
                    if b["h_pt"] > 12 and needed_h > b["h_pt"] * 1.32 and len(b["text"]) > 20:
                        layout_overflows.append(
                            f"slide {idx} {bname}: est_h={needed_h:.0f}pt > box_h={b['h_pt']:.0f}pt"
                        )

                slide_records.append({
                    "slide_number": idx,
                    "part": sp_part,
                    "main_text": main_txt,
                    "all_text": all_txt,
                    "notes_text": notes_txt,
                    "overlap": compute_overlap_metrics(main_txt, notes_txt),
                })

            add_check(
                "notes_slides_present",
                not missing_notes,
                "全部幻灯片均包含非空演讲备注。" if not missing_notes else f"以下页面缺失演讲备注: {missing_notes}",
            )
            add_check(
                "notes_length_hint",
                not short_notes,
                "全部演讲备注长度正常。" if not short_notes else f"以下页面演讲备注较短(<15字符，建议补充过渡与要点): {short_notes}",
                severity="warn",
            )
    except zipfile.BadZipFile as exc:
        add_check("pptx_zip_crc", False, f"无效 ZIP/PPTX 文件: {exc}")

    # 3. 页数上限检查
    max_slides = max_slides_override
    if max_slides is None and case_json:
        c = extract_case_constraints(case_json)
        if cj_has_explicit_max(case_json):
            max_slides = c["max_slides"]
    if max_slides is None:
        max_slides = applied_spec.get("max_slides") or manifest.get("max_slides") or 12
    add_check(
        "slide_count_limit",
        slide_count <= int(max_slides),
        f"页数合规: {slide_count} <= {max_slides}。" if slide_count <= int(max_slides) else f"超出页数上限: 实际 {slide_count} 页 > 上限 {max_slides} 页。",
    )

    # 4. 演讲备注与页内文字去重检查（几乎照抄阻断 ERROR；轻度术语重合仅提示 WARNING）
    high_overlap_slides: list[str] = []
    warn_overlap_slides: list[str] = []
    for rec in slide_records:
        # 封面文字少，放宽检查；其余页严格执行
        if rec["slide_number"] == 1 and len(rec["main_text"]) < 80:
            continue
        ov = rec["overlap"]
        desc = f"slide {rec['slide_number']}(j={ov['jaccard']}, c={ov['containment']}, exact={ov['exact_line_ratio']})"
        if ov["jaccard"] >= 0.70 or ov["containment"] >= 0.90 or ov["exact_line_ratio"] >= 0.65:
            high_overlap_slides.append(desc)
        elif ov["jaccard"] >= 0.58 or ov["containment"] >= 0.72:
            warn_overlap_slides.append(desc)
    add_check(
        "notes_deduplication",
        not high_overlap_slides,
        "全部演讲备注均未照抄页内文字。" if not high_overlap_slides else f"演讲备注几乎照抄页内文字: {high_overlap_slides}",
    )
    add_check(
        "notes_overlap_hint",
        not warn_overlap_slides,
        "无轻度备注重合告警。" if not warn_overlap_slides else f"备注与页内文字有轻度术语重合（不阻断）: {warn_overlap_slides}",
        severity="warn",
    )

    # 5. evidence_map 覆盖 + 图表编号存在性 + 定量数值保真对账
    ev_rows: list[dict[str, Any]] = []
    if not ev_json_path.exists():
        add_check("evidence_map_exists", False, f"缺失 {ev_json_path}")
    else:
        ev_data = read_json_safe(ev_json_path)
        ev_rows = ev_data.get("rows", []) if isinstance(ev_data, dict) else []
        mapped_pages = {int(r["slide_number"]) for r in ev_rows if str(r.get("slide_number", "")).isdigit()}
        expected_pages = set(range(1, slide_count + 1))
        unmapped = sorted(expected_pages - mapped_pages)
        add_check(
            "evidence_map_coverage",
            not unmapped,
            f"evidence_map 完整覆盖全部 {slide_count} 页。" if not unmapped else f"缺失证据映射的页面: {unmapped}",
        )

    if digest:
        paper = digest.get("paper", {})
        corpus = "\n".join([
            paper.get("full_text_excerpt", ""),
            "\n".join(s.get("text", "") for s in paper.get("sections", [])),
            "\n".join(f.get("caption", "") for f in paper.get("figures_tables", [])),
            "\n".join(a.get("raw", "") for a in paper.get("number_anchors", [])),
        ])
        valid_refs: set[str] = set(paper.get("known_ref_ids", []))
        valid_refs.update(extract_ref_ids(corpus))
        # 也把 base 图号加入（fig:1a 允许匹配 fig:1）
        valid_base_refs = {re.sub(r"[a-z]$", "", r) for r in valid_refs}

        corpus_nums_norm = {normalize_number_token(n) for n in extract_quant_numbers(corpus)}
        for a in paper.get("number_anchors", []):
            corpus_nums_norm.add(a.get("normalized", ""))
        corpus_compact = re.sub(r"[\s,]+", "", corpus.lower().replace("−", "-").replace("℃", "°c").replace("μ", "u"))

        bad_refs: list[str] = []
        for r in ev_rows:
            fid = (r.get("fig_or_table_id") or "").strip()
            if fid:
                nfid = normalize_ref_id(fid)
                if nfid not in valid_refs and re.sub(r"[a-z]$", "", nfid) not in valid_base_refs:
                    bad_refs.append(f"evidence_map slide {r.get('slide_number')}: {fid} ({nfid})")
        for rec in slide_records:
            combined = rec["main_text"] + "\n" + rec["notes_text"]
            for rid in extract_ref_ids(combined):
                if rid not in valid_refs and re.sub(r"[a-z]$", "", rid) not in valid_base_refs:
                    bad_refs.append(f"slide {rec['slide_number']}: {rid}")
        bad_refs = sorted(set(bad_refs))
        add_check(
            "evidence_ref_ids_exist",
            not bad_refs,
            "全部引用的图/表/公式编号均真实存在于论文材料。" if not bad_refs else f"发现论文不存在的图/表/公式引用: {bad_refs}",
        )

        # 定量数值保真核查（排除明显汇报时长如 "10 min" 与幻灯片序号）
        duration_min = (digest.get("constraints") or {}).get("duration_min")
        hallucinated_nums: list[str] = []

        def is_grounded_num(raw_n: str) -> bool:
            norm = normalize_number_token(raw_n)
            if not norm:
                return True
            if norm in corpus_nums_norm:
                return True
            if norm in corpus_compact:
                return True
            # 忽略汇报时长（如 "10 min"）
            if duration_min and norm == f"{duration_min}min":
                return True
            # 忽略 "1.0" 等纯版本号或常见 "p.3"
            if re.match(r"^\d+/\d+$", norm):
                return True
            return False

        for r in ev_rows:
            raw_nums_field = str(r.get("numbers") or "")
            for tok in re.split(r"[;；]", raw_nums_field):
                tok = tok.strip()
                if tok and not is_grounded_num(tok):
                    hallucinated_nums.append(f"evidence_map slide {r.get('slide_number')}: {tok}")
        for rec in slide_records:
            # 剥离明确的章节/页码/版本引用前缀，避免如 "Section 3.2" / "v1.0" 误报为定量数字篡改
            scrubbed = re.sub(
                r"(?i)\b(?:section|sec\.?|chapter|ch\.?|v|ver\.?|version|p\.?)\s*\d+(?:\.\d+)*\b|§\s*\d+(?:\.\d+)*",
                " ",
                rec["main_text"],
            )
            for qn in extract_quant_numbers(scrubbed):
                if not is_grounded_num(qn):
                    hallucinated_nums.append(f"slide {rec['slide_number']}: {qn}")
        hallucinated_nums = sorted(set(hallucinated_nums))
        add_check(
            "numeric_fidelity",
            not hallucinated_nums,
            "全部页面及证据表定量数值均与原文一致。" if not hallucinated_nums else f"检测到未在原文出现的数值（疑似改写或幻觉）: {hallucinated_nums[:12]}",
        )
    else:
        add_check("evidence_ref_ids_exist", True, "未提供 paper_digest.json，跳过原文图号对账。", severity="warn")
        add_check("numeric_fidelity", True, "未提供 paper_digest.json，跳过原文数值对账。", severity="warn")

    # 6. 布局溢出与字号告警（非致命 warn）
    add_check(
        "layout_overflow_check",
        not layout_overflows,
        "未发现显著文本框溢出。" if not layout_overflows else f"检测到可能溢出: {layout_overflows[:6]}",
        severity="warn",
    )
    add_check(
        "font_size_floor",
        not font_too_small,
        "正文字号均不低于 11pt（辅助文字 >= 8.5pt）。" if not font_too_small else f"字号偏小: {font_too_small[:6]}",
        severity="warn",
    )
    add_check(
        "cjk_dual_fonts_and_xml_order",
        not missing_ea_font_runs and not bad_rpr_order_runs,
        "中文文本 Run 均含 a:ea 东亚字体且 a:solidFill 先于 a:latin/a:ea。"
        if (not missing_ea_font_runs and not bad_rpr_order_runs)
        else f"缺失 a:ea={missing_ea_font_runs[:4]}，rPr 顺序异常={sorted(set(bad_rpr_order_runs))[:4]}",
        severity="warn",
    )

    # 7. result.json 契约与 render_status 诚实性核查
    if result_path.exists():
        try:
            res = read_json_safe(result_path)
            missing_keys: list[str] = []
            if case_json:
                expected_cid = case_json.get("case_id") or case_json.get("id")
                if expected_cid and res.get("case_id") != expected_cid:
                    missing_keys.append(f"case_id mismatch ({res.get('case_id')} != {expected_cid})")
                contract = case_json.get("output_contract")
                if isinstance(contract, dict):
                    for k in contract.keys():
                        if k not in res:
                            missing_keys.append(k)
            if "case_id" not in res:
                missing_keys.append("case_id")
            add_check(
                "result_json_contract",
                not missing_keys,
                "result.json 包含完整 case_id 与 output_contract 键。" if not missing_keys else f"result.json 缺失契约键: {missing_keys}",
            )
        except Exception as exc:
            add_check("result_json_contract", False, f"result.json 解析失败: {exc}")
    else:
        add_check("result_json_contract", False, f"缺失 {result_path}")

    if render_rep_path.exists():
        def _path_exists(p_str: str) -> bool:
            if not p_str:
                return False
            pp = Path(p_str)
            return pp.exists() or (not pp.is_absolute() and (out_dir / pp).exists())

        rrep = read_json_safe(render_rep_path)
        rs = rrep.get("render_status", "")
        honest = True
        detail = f"render_status={rs}"
        if rs == "rendered_pdf_and_png":
            pdf_ok = _path_exists(str(rrep.get("pdf_path") or ""))
            pngs = rrep.get("png_paths") or []
            pngs_ok = bool(pngs) and all(_path_exists(str(p)) for p in pngs)
            if not (pdf_ok and pngs_ok):
                honest = False
                detail = "声明 rendered_pdf_and_png 但实际 PDF 或 PNG 文件缺失！"
        elif rs == "rendered_pdf_only":
            if not _path_exists(str(rrep.get("pdf_path") or "")):
                honest = False
                detail = "声明 rendered_pdf_only 但实际 PDF 文件缺失！"
        elif rs == "unavailable_fallback_svg":
            svgs = rrep.get("fallback_svg_paths") or []
            svgs_ok = bool(svgs) and all(_path_exists(str(p)) for p in svgs)
            if not svgs_ok:
                honest = False
                detail = "声明 unavailable_fallback_svg 但 SVG 线框文件缺失！"
        add_check("render_status_honesty", honest, detail)
        ov_p = str(rrep.get("overview_png_path") or "")
        add_check(
            "overview_png_present",
            (not ov_p) or _path_exists(ov_p),
            "总览图可用或未启用。" if ((not ov_p) or _path_exists(ov_p)) else f"总览图缺失（非必需，不阻断）: {ov_p}",
            severity="warn",
        )
        miss_fonts = rrep.get("missing_fonts") or []
        add_check(
            "render_missing_fonts",
            not miss_fonts,
            "无缺失字体告警。" if not miss_fonts else f"存在字体缺失/替代风险（不阻断）: {miss_fonts}",
            severity="warn",
        )
    else:
        add_check("render_status_honesty", True, "未提供 render_report.json，跳过渲染诚实性检查。", severity="warn")

    overall_passed = len(errors) == 0
    report = {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "pptx_path": str(pptx_path),
        "slide_count": slide_count,
        "overall_passed": overall_passed,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "checks": checks,
    }
    if out_report:
        write_json(out_report, report)
    return report


def cj_has_explicit_max(case_json: dict[str, Any]) -> bool:
    dicts = [case_json] + [v for v in case_json.values() if isinstance(v, dict)]
    keys = ("max_slides", "slide_limit", "slide_count_max", "page_limit", "max_pages", "slide_count")
    return any(k in d and d[k] is not None for d in dicts for k in keys)


def main() -> int:
    parser = argparse.ArgumentParser(description="独立核验学术 PPT 产物结构、证据锚点、备注去重与契约完整性")
    parser.add_argument("--out-dir", required=True, help="待核验输出目录")
    parser.add_argument("--digest", default="", help="paper_digest.json 路径")
    parser.add_argument("--case-json", default="", help="case.json 路径")
    parser.add_argument("--input-dir", default="", help="原始输入目录（用于 SHA-256 不可变性检查）")
    parser.add_argument("--max-slides", type=int, default=None, help="显式页数上限覆盖")
    parser.add_argument("--out", default="", help="输出 verification_report.json 路径")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    out_rep = Path(args.out) if args.out else (out_dir / "verification_report.json")
    rep = verify_all(
        out_dir=out_dir,
        digest_path=Path(args.digest) if args.digest else None,
        case_json_path=Path(args.case_json) if args.case_json else None,
        input_dir=Path(args.input_dir) if args.input_dir else None,
        max_slides_override=args.max_slides,
        out_report=out_rep,
    )
    print(f"[verify_deck] overall_passed={rep['overall_passed']}, errors={rep['error_count']}, warnings={rep['warning_count']}")
    for e in rep["errors"]:
        print(f"  ERROR: {e}")
    for w in rep["warnings"][:5]:
        print(f"  WARNING (non-blocking): {w}")
    return 0 if rep["overall_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
