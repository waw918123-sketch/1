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
import math
import os
import re
import shutil
import sys
import zipfile
from collections import Counter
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
    extract_qualifiers,
    has_cjk,
    normalize_token_key,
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

AUDIENCE_PROFILES: dict[str, dict[str, Any]] = {
    "advisor": {
        "label": "导师",
        "focus": "聚焦研究进展、关键卡点、阶段结论与下一步实验计划",
        "prompt": "汇报重点：说明相比上一阶段推进了哪些可核验结论、瓶颈/风险与待导师拍板选项及下一步计划。",
        "target_sent_len": (10.0, 38.0),
        "cues": ("进度", "推进", "阶段", "卡点", "瓶颈", "风险", "选项", "拍板", "决定", "下一步", "计划", "progress", "blocker", "decision", "next step", "milestone"),
    },
    "reviewer": {
        "label": "评审专家",
        "focus": "聚焦证据链完备性、对照基线公平性、统计显著性、消融与适用边界",
        "prompt": "答辩重点：回应样本量、对照条件、消融实验、统计检验、外推限制与潜在质疑，确保定量结论均可回查原文。",
        "target_sent_len": (12.0, 48.0),
        "cues": ("基线", "对照", "消融", "样本", "统计", "显著", "置信", "误差", "局限", "边界", "假设", "来源", "质疑", "baseline", "control", "ablation", "sample", "statistic", "limit", "assumption"),
    },
    "peer": {
        "label": "同行",
        "focus": "聚焦方法创新细节、复杂度、超参设置与可复现条件",
        "prompt": "交流重点：突出关键方法机制、时间/显存复杂度、超参配置与可复现实验条件，明确与已有工作的边界。",
        "target_sent_len": (12.0, 46.0),
        "cues": ("方法", "机制", "架构", "算法", "复杂度", "超参", "参数", "轮次", "切分", "复现", "种子", "显存", "延迟", "消融", "complexity", "hyperparam", "reproduc", "latency", "memory", "epoch"),
    },
    "public": {
        "label": "公众/跨学科",
        "focus": "聚焦核心问题直觉、通俗类比与现实意义，严禁夸大或扭曲科学结论",
        "prompt": "讲解重点：先用直觉比喻解释关键概念，再交代真实数量级结果与现实价值，不丢限定词也不夸大结论。",
        "target_sent_len": (8.0, 32.0),
        "cues": ("相当于", "类比", "比喻", "直觉", "好比", "意味着", "通俗", "现实", "日常", "应用", "价值", "意义", "analogy", "like", "means", "intuition", "real-world", "impact"),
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


def _apply_run_fonts(r_pr: ET.Element, override: bool = False) -> None:
    fi = detect_cjk_and_latin_fonts()
    ensure_run_fonts(r_pr, latin_font=fi["latin_font"], cjk_font=fi["cjk_font"], override=override)


def _blank_notes_xml(latin_font: str, cjk_font: str) -> bytes:
    lat_esc = latin_font.replace('"', "&quot;")
    cjk_esc = cjk_font.replace('"', "&quot;")
    return (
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
        if has_cjk(new_text) or r_pr.find(f"{{{NS['a']}}}ea") is None:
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


_FILLER_PATTERNS = (
    r"值得注意的是[，,]?\s*",
    r"我们可以(?:清楚地)?看到[，,]?\s*",
    r"实验(?:结果)?进一步表明[，,]?\s*",
    r"结果表明[，,]?\s*",
    r"实验表明[，,]?\s*",
    r"需要指出的是[，,]?\s*",
    r"由此可见[，,]?\s*",
    r"综上所述[，,]?\s*",
    r"在本文提出的(?:方法|框架|设定|模型)下[，,]?\s*",
    r"进一步说明[，,]?\s*",
    r"非常明显地",
    r"明显地",
    r"大幅度地?",
    r"有效地",
    r"(?i)\bit\s+is\s+worth\s+noting\s+that\s+",
    r"(?i)\bas\s+can\s+be\s+seen(?:\s+from\s+the\s+figure)?,?\s*",
    r"(?i)\b(?:our\s+experimental\s+results\s+further\s+demonstrate|these\s+results\s+indicate)\s+that\s+",
    r"(?i)\b(?:furthermore|moreover|interestingly|remarkably|notably),?\s*",
)
_TERM_RE = re.compile(r"[A-Za-z0-9_.\-%μ°]+|[\u4e00-\u9fff]{2}")
_STOPWORDS = frozenset({"the", "and", "for", "with", "that", "this", "from", "are", "was", "were", "have", "has", "been", "into", "under", "我们", "可以", "同时", "进行", "情况", "条件", "结果", "相关"})
_PREDICATE_HINT_RE = re.compile(r"达到|下降|提升|高于|低于|优于|消除|控制|保持|验证|支持|对比|降低|增加|实现|获得|减少|提升至|outperform|reduc|improv|achiev|control|eliminat|validat|compar|exceed|decreas|increas", re.IGNORECASE)
_META_CLAUSE_RE = re.compile(r"后续第\s*\d+\s*页|见下文|详见|本页用于|please\s+note", re.IGNORECASE)


def _extract_protected_entities(text: str) -> list[tuple[str, str, str]]:
    """提取 ∞ 权重硬保护实体列表：[(category, norm_key, exact_surface), ...]。"""
    out: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    for cat, items in (
        ("numeric", extract_numeric_tokens(text)),
        ("citation", extract_citations(text)),
        ("qualifier", extract_qualifiers(text)),
    ):
        for raw in items:
            key = normalize_token_key(raw)
            if not key or (cat, key) in seen:
                continue
            seen.add((cat, key))
            pat = r"\s*".join(re.escape(ch) for ch in re.sub(r"\s+", "", raw))
            m = re.search(pat, text, re.IGNORECASE)
            out.append((cat, key, m.group(0) if m else raw))
    return out


def _split_clauses_safe(text: str) -> list[str]:
    """括号安全、数字小数逗号安全的子句切分器，避免拆碎 `p < 0.01` 或 `（87.3%）`。"""
    clauses: list[str] = []
    buf: list[str] = []
    depth = 0
    for idx, ch in enumerate(text):
        if ch in "(（[【":
            depth += 1
        elif ch in ")）]】" and depth > 0:
            depth -= 1
        if depth == 0 and ch in "；;，,。":
            if ch == "," and 0 < idx < len(text) - 1 and text[idx - 1].isdigit() and text[idx + 1].isdigit():
                buf.append(ch)
                continue
            seg = "".join(buf).strip()
            if seg:
                clauses.append(seg)
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        clauses.append(tail)
    return clauses


def _tokenize_entropy(text: str) -> list[str]:
    return [t.lower() for t in _TERM_RE.findall(text) if t.lower() not in _STOPWORDS and len(t) >= 2]


def _compute_idf_weights(corpus: list[str]) -> dict[str, float]:
    n = max(len(corpus), 1)
    df: Counter[str] = Counter()
    for doc in corpus:
        df.update(set(_tokenize_entropy(doc)))
    return {tok: math.log((n + 1.0) / (cnt + 1.0)) + 1.0 for tok, cnt in df.items()}


def compress_bullet_knapsack(
    line: str,
    max_chars: int,
    doc_corpus: list[str] | None = None,
) -> dict[str, Any]:
    """信息熵 + 科学实体 ∞ 保护的 0-1 背包要点压缩算法（保留原词序与主谓宾连贯性）。"""
    marker = ""
    raw_body = line.strip()
    mm = re.match(r"^([•\-*]\s+)(.*)$", raw_body)
    if mm:
        marker, raw_body = mm.group(1), mm.group(2).strip()
    inner_budget = max(8, max_chars - len(marker))

    entities = _extract_protected_entities(raw_body)
    corpus = doc_corpus if doc_corpus else [raw_body]
    idf = _compute_idf_weights(corpus)

    # 先清理纯冗余修辞套话（不删任何科学限定词）
    cleaned = raw_body
    for pat in _FILLER_PATTERNS:
        cleaned = re.sub(pat, "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" ；;，,")
    # 防止套话误删到任何实体（极端回退）
    cleaned_norm = normalize_token_key(cleaned)
    if any(key not in cleaned_norm for _, key, _ in entities):
        cleaned = raw_body

    clauses = _split_clauses_safe(cleaned)
    if not clauses:
        return {
            "text": line, "budget_met": len(line) <= max_chars, "budget_relaxed_for_entities": False,
            "entity_retention_rate": 1.0, "numeric_retention_rate": 1.0,
            "citation_retention_rate": 1.0, "qualifier_retention_rate": 1.0,
            "compression_ratio": 1.0, "info_entropy_retained": 1.0,
        }

    # 若单子句已达预算以内直接返回
    sep = "；" if has_cjk(cleaned) else "; "
    if len(cleaned) <= inner_budget:
        res_text = marker + cleaned
        return {
            "text": res_text, "budget_met": len(res_text) <= max_chars, "budget_relaxed_for_entities": False,
            "entity_retention_rate": 1.0, "numeric_retention_rate": 1.0,
            "citation_retention_rate": 1.0, "qualifier_retention_rate": 1.0,
            "compression_ratio": round(len(res_text) / max(len(line), 1), 4),
            "info_entropy_retained": 1.0,
        }

    # 计算每个子句的实体覆盖集、长度成本与 TF-IDF 信息熵价值
    clause_infos: list[dict[str, Any]] = []
    total_entropy = 0.0
    for ci, cl in enumerate(clauses):
        cl_norm = normalize_token_key(cl)
        cov = {ei for ei, (_, key, _) in enumerate(entities) if key in cl_norm}
        toks = _tokenize_entropy(cl)
        val = sum(idf.get(t, 1.0) for t in set(toks))
        if _PREDICATE_HINT_RE.search(cl):
            val += 2.2
        if _META_CLAUSE_RE.search(cl):
            val *= 0.25
        if ci == 0 and _PREDICATE_HINT_RE.search(cl):
            val += 0.8
        total_entropy += max(val, 0.0)
        clause_infos.append({"idx": ci, "text": cl, "cost": len(cl) + (len(sep) if ci > 0 else 0), "raw_cost": len(cl), "cov": cov, "value": max(val, 0.1)})

    # 第 1 步：必选集覆盖（保证所有 ∞ 实体 100% 留存，同实体优先选短且信息密度高的子句）
    uncovered = set(range(len(entities)))
    must_indices: set[int] = set()
    while uncovered:
        best_ci = max(
            range(len(clauses)),
            key=lambda ci: (
                len(clause_infos[ci]["cov"] & uncovered) / max(clause_infos[ci]["raw_cost"], 1) if ci not in must_indices else -1.0,
                clause_infos[ci]["value"] / max(clause_infos[ci]["raw_cost"], 1),
            ),
        )
        gain = clause_infos[best_ci]["cov"] & uncovered
        if not gain:
            break
        must_indices.add(best_ci)
        uncovered -= gain

    # 若没有任何子句被必选且存在核心谓词子句，则保留信息密度最高的 1 条作为语义骨架
    if not must_indices:
        best_core = max(range(len(clauses)), key=lambda ci: clause_infos[ci]["value"] / max(clause_infos[ci]["raw_cost"], 1))
        must_indices.add(best_core)

    used_cost = sum(clause_infos[i]["raw_cost"] for i in must_indices) + len(sep) * max(len(must_indices) - 1, 0)
    rem_budget = max(0, inner_budget - used_cost)

    # 第 2 步：对可选子句求解精确 0-1 背包 DP（最大化剩余预算内的 TF-IDF 信息熵）
    opt_items = [ci for ci in range(len(clauses)) if ci not in must_indices]
    dp_cap = min(rem_budget, 300)
    dp = [0] * (dp_cap + 1)
    keep_mat: list[list[bool]] = [[False] * (dp_cap + 1) for _ in range(len(opt_items))]
    for k, ci in enumerate(opt_items):
        w = clause_infos[ci]["raw_cost"] + len(sep)
        v = int(round(clause_infos[ci]["value"] * 100))
        if w > dp_cap:
            continue
        for b in range(dp_cap, w - 1, -1):
            if dp[b - w] + v > dp[b]:
                dp[b] = dp[b - w] + v
                keep_mat[k][b] = True

    selected = set(must_indices)
    cur_b = dp_cap
    for k in range(len(opt_items) - 1, -1, -1):
        ci = opt_items[k]
        w = clause_infos[ci]["raw_cost"] + len(sep)
        if cur_b >= w and keep_mat[k][cur_b]:
            selected.add(ci)
            cur_b -= w

    # 按原文顺序拼接以维持主谓宾语义连贯
    ordered_clauses = [clause_infos[i]["text"] for i in sorted(selected)]
    result_body = sep.join(ordered_clauses)

    # 极端兜底：仅当实有实体未被任何子句命中时补齐原片段（正常路径永不触发）
    res_norm = normalize_token_key(result_body)
    missing_raw = [raw for _, key, raw in entities if key not in res_norm]
    if missing_raw:
        result_body += " (" + ", ".join(missing_raw) + ")"

    res_text = marker + result_body
    # 实测各类实体保留率
    final_norm = normalize_token_key(result_body)
    def _rate(cat: str) -> float:
        sub = [k for c, k, _ in entities if c == cat]
        return 1.0 if not sub else round(sum(1 for k in sub if k in final_norm) / len(sub), 4)

    all_ent_keys = [k for _, k, _ in entities]
    ent_rate = 1.0 if not all_ent_keys else round(sum(1 for k in all_ent_keys if k in final_norm) / len(all_ent_keys), 4)
    kept_ent = sum(clause_infos[i]["value"] for i in selected)
    return {
        "text": res_text,
        "budget_met": len(res_text) <= max_chars,
        "budget_relaxed_for_entities": len(res_text) > max_chars and bool(must_indices),
        "entity_retention_rate": ent_rate,
        "numeric_retention_rate": _rate("numeric"),
        "citation_retention_rate": _rate("citation"),
        "qualifier_retention_rate": _rate("qualifier"),
        "compression_ratio": round(len(res_text) / max(len(line), 1), 4),
        "info_entropy_retained": round(kept_ent / max(total_entropy, 1e-6), 4),
    }


def _smart_compress_line(line: str, max_chars: int, doc_corpus: list[str] | None = None) -> str:
    """压缩单条要点文本（兼容旧签名，内部调用 0-1 背包实体保真压缩）。"""
    return compress_bullet_knapsack(line, max_chars, doc_corpus=doc_corpus)["text"]


def score_audience_adaptation(text: str, audience: str, baseline_text: str | None = None) -> dict[str, Any]:
    """量化评估备注/讲稿对目标受众的适配度（句长、信息密度、受众线索、数字与限定词保真=100%）。"""
    aud_key = AUDIENCE_ALIAS.get(audience.strip().lower(), "reviewer")
    prof = AUDIENCE_PROFILES[aud_key]
    sents = [s.strip() for s in re.split(r"[。！？；;\n]+", text or "") if s.strip()]
    avg_len = round(sum(len(s) for s in sents) / max(len(sents), 1), 2)
    low_t, high_t = prof["target_sent_len"]
    len_score = 1.0 if low_t <= avg_len <= high_t else max(0.3, 1.0 - min(abs(avg_len - low_t), abs(avg_len - high_t)) / 40.0)

    low_txt = (text or "").lower()
    cue_hits = [c for c in prof["cues"] if c.lower() in low_txt]
    cue_score = min(1.0, len(cue_hits) / 3.0)

    toks = _tokenize_entropy(text or "")
    info_density = round(len(set(toks)) / max(len(toks), 1), 3) if toks else 0.0

    # 数字与限定词保真率（相较于原备注 baseline_text）
    num_fid = 1.0
    qual_fid = 1.0
    if baseline_text:
        b_nums = [normalize_token_key(t) for t in extract_numeric_tokens(baseline_text)]
        a_norm = normalize_token_key(text or "")
        if b_nums:
            num_fid = round(sum(1 for t in b_nums if t in a_norm) / len(b_nums), 4)
        b_quals = [normalize_token_key(q) for q in extract_qualifiers(baseline_text)]
        if b_quals:
            qual_fid = round(sum(1 for q in b_quals if q in a_norm) / len(b_quals), 4)

    total_score = round((0.25 * len_score + 0.30 * cue_score + 0.15 * min(1.0, info_density * 1.2) + 0.15 * num_fid + 0.15 * qual_fid) * 100, 1)
    return {
        "audience": aud_key,
        "label": prof["label"],
        "total_score": total_score,
        "avg_sentence_len": avg_len,
        "info_density": info_density,
        "cue_hits": cue_hits,
        "numeric_fidelity": num_fid,
        "qualifier_fidelity": qual_fid,
        "constraints_met": bool(num_fid == 1.0 and qual_fid == 1.0 and cue_score >= 0.66),
    }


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
    num = _next_part_num(set(files.keys()), "ppt/notesSlides/notesSlide", ".xml")
    n_part = f"ppt/notesSlides/notesSlide{num}.xml"
    n_rels_path = f"ppt/notesSlides/_rels/notesSlide{num}.xml.rels"
    n_xml = _blank_notes_xml(fi["latin_font"], fi["cjk_font"])
    files[n_part] = n_xml
    files[n_rels_path] = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="../notesMasters/notesMaster1.xml"/>'
        f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../slides/{Path(slide_part).name}"/>'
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
            comp_results = [compress_bullet_knapsack(t, max_chars, doc_corpus=before_texts) for t in before_texts]
            compressed = [r["text"] for r in comp_results]

            # 合并超额条目时优先按「实体数 + 信息熵」挑选高价值要点，其余实体完整并入末条
            if len(compressed) > max_bullets:
                idf_all = _compute_idf_weights(before_texts)
                scores = []
                for idx_b, bt in enumerate(before_texts):
                    ent_n = len(_extract_protected_entities(bt))
                    ent_w = sum(idf_all.get(t, 1.0) for t in set(_tokenize_entropy(bt)))
                    meta_pen = 0.2 if _META_CLAUSE_RE.search(bt) else 1.0
                    scores.append((ent_n * 100.0 + ent_w * meta_pen, idx_b))
                top_keep = sorted(i for _, i in sorted(scores, reverse=True)[: max_bullets - 1])
                drop_idxs = [i for i in range(len(compressed)) if i not in set(top_keep)]
                kept = [compressed[i] for i in top_keep]
                tail_primary = compressed[drop_idxs[0]]
                tail_norm = normalize_token_key(tail_primary)
                extra_raw: list[str] = []
                for di in drop_idxs[1:]:
                    for _, key, raw in _extract_protected_entities(before_texts[di]):
                        if key not in tail_norm and key not in {normalize_token_key(x) for x in extra_raw}:
                            extra_raw.append(raw)
                if extra_raw:
                    tail_primary += "；补充关键值: " + ", ".join(extra_raw)
                kept.append(tail_primary)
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
            avg_ent_ret = round(sum(r["entity_retention_rate"] for r in comp_results) / max(len(comp_results), 1), 4)
            files[entry["part"]] = _xml_bytes(s_root)
            touched_parts.add(entry["part"])
            op_summaries.append({
                "op": op_type,
                "slide_id": entry["slide_id"],
                "slide_index": entry["index"],
                "before_count": len(before_texts),
                "after_count": len(compressed),
                "entity_retention_rate": avg_ent_ret,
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
            aud_score = score_audience_adaptation(new_notes, aud_key, baseline_text="\n".join(cleaned_lines))
            op_summaries.append({"op": op_type, "slide_id": entry["slide_id"], "slide_index": entry["index"], "audience": prof["label"], "audience_score": aud_score})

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
            fi = detect_cjk_and_latin_fonts()
            files[n_part] = _set_notes_text(_blank_notes_xml(fi["latin_font"], fi["cjk_font"]), str(op.get("notes", "")))
            files[n_rels_part] = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster" Target="../notesMasters/notesMaster1.xml"/>'
                f'<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../slides/slide{s_num}.xml"/>'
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

            # 删除孤立 slide 及其专属 notes 部件
            s_rels_part = entry["part"].replace("ppt/slides/", "ppt/slides/_rels/") + ".rels"
            if s_rels_part in files:
                sr_root = ET.fromstring(files[s_rels_part])
                for rel in sr_root:
                    if rel.attrib.get("Type") == REL_TYPE_NOTES:
                        np = resolve_part_target(s_rels_part, rel.attrib.get("Target", ""))
                        np_rels = np.replace("ppt/notesSlides/", "ppt/notesSlides/_rels/") + ".rels"
                        if np in files:
                            del files[np]
                            deleted_parts.add(np)
                            files["[Content_Types].xml"] = _remove_content_type_override(files["[Content_Types].xml"], np)
                        if np_rels in files:
                            del files[np_rels]
                            deleted_parts.add(np_rels)
                del files[s_rels_part]
                deleted_parts.add(s_rels_part)
            if entry["part"] in files:
                del files[entry["part"]]
                deleted_parts.add(entry["part"])
                files["[Content_Types].xml"] = _remove_content_type_override(files["[Content_Types].xml"], entry["part"])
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
