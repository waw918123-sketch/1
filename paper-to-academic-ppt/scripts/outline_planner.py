#!/usr/bin/env python3
"""论文转学术 PPT 叙事主线与页级规格规划脚本。

输入：paper_digest.json（及可选 case.json 覆盖）
输出：deck_spec.json（符合页数上限、一页一主张 Action Title、显式 evidence_refs、
示意图/实验图角色隔离、分离式且去重的演讲备注 [过渡]/[讲解重点]/[预判 Q&A]）。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ppt_common import (
    compute_overlap_metrics,
    extract_case_constraints,
    extract_quant_numbers,
    format_ref_display,
    read_json_safe,
    truncate_smart,
    utc_now_iso,
    write_json,
)

# 叙事角色中文/英文标签
ROLE_LABELS = {
    "cover": ("学术汇报", "ACADEMIC TALK"),
    "problem": ("研究问题", "PROBLEM"),
    "method": ("核心方法", "METHOD"),
    "experiment": ("实验设置", "EXPERIMENT"),
    "result": ("关键结果", "KEY RESULT"),
    "comparison": ("对比与消融", "COMPARISON"),
    "limitation": ("局限与边界", "LIMITATIONS"),
    "conclusion": ("核心结论", "CONCLUSION"),
    "qa": ("Q&A 附录", "Q&A APPENDIX"),
}


def _clean_sentence(s: str) -> str:
    txt = re.sub(r"^[-*•]\s*", "", (s or "").strip())
    txt = re.sub(r"\*{1,2}|`", "", txt)
    txt = re.sub(r"^\|+|\|+$", "", txt)
    txt = re.sub(r"\s*\|\s*", " | ", txt)
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt


def _score_sentence_evidence(sent: str, prefer_numbers: bool = True) -> int:
    s = _clean_sentence(sent)
    if len(s) < 10 or s.startswith("| ---"):
        return -10
    score = 0
    if prefer_numbers:
        nums = extract_quant_numbers(s)
        score += min(len(nums), 4) * 5
    if any(k in s.lower() for k in ("outperform", "improve", "reduce", "achieve", "propose", "show", "提升", "降低", "优于", "达到", "提出", "发现", "显著")):
        score += 4
    if 20 <= len(s) <= 130:
        score += 2
    if s.endswith((":", "：")):
        score -= 3
    return score


def _make_action_title(role: str, headline_src: str, fallback: str, lang: str) -> tuple[str, bool]:
    """将标签式主题转化为结论/动作型 Action Title，并控制长度。"""
    max_len = 28 if lang == "zh" else 76
    clean = _clean_sentence(headline_src)
    # 若原句本身简短且含动词/结论，直接使用；否则提取首分句
    if clean:
        first_clause = re.split(r"[;；。!?！？]|(?:\.\s)", clean)[0].strip()
        if len(first_clause) >= (6 if lang == "zh" else 14):
            clean = first_clause
    candidate = clean or fallback
    prefix_map = {
        "problem": ("问题：", "Gap: "),
        "method": ("方法：", "Method: "),
        "experiment": ("设置：", "Setup: "),
        "result": ("结果：", "Result: "),
        "comparison": ("对比：", "Comparison: "),
        "limitation": ("边界：", "Limits: "),
        "conclusion": ("结论：", "Takeaway: "),
        "qa": ("补充：", "Appendix: "),
    }
    if role in prefix_map and len(candidate) < (18 if lang == "zh" else 42):
        pref = prefix_map[role][0 if lang == "zh" else 1]
        if not candidate.startswith((pref.strip(), "问题", "方法", "结果", "局限", "边界", "结论", "Gap", "Method", "Result", "Limit", "Takeaway")):
            candidate = pref + candidate
    return truncate_smart(candidate, max_len)


def _find_sections_by_role(sections: list[dict[str, Any]], roles: tuple[str, ...]) -> list[dict[str, Any]]:
    return [s for s in sections if s.get("role") in roles]


# 从锚点语境识别简洁指标标签（绝不捏造未知标签）
_METRIC_LABEL_RULES: tuple[tuple[str, str, str], ...] = (
    (r"p\s*[<>≤≥=]", "显著性", "Significance"),
    (r"r[²2]\s*=", "拟合度 R²", "R² Fit"),
    (r"accuracy|准确率|精度", "准确率", "Accuracy"),
    (r"f1[\-\s]*score|\bf1\b", "F1 分数", "F1 Score"),
    (r"auc|roc", "AUC", "AUC"),
    (r"rmse", "RMSE", "RMSE"),
    (r"mae", "MAE", "MAE"),
    (r"latency|推理延迟|延迟|耗时", "延迟", "Latency"),
    (r"throughput|吞吐", "吞吐量", "Throughput"),
    (r"speedup|加速", "加速比", "Speedup"),
    (r"precision|精确率", "精确率", "Precision"),
    (r"recall|召回率", "召回率", "Recall"),
    (r"error|误差", "误差", "Error"),
    (r"loss|损失", "损失", "Loss"),
)


def _infer_kpi_label(num_raw: str, quote_anchor: str, lang: str) -> str:
    combined = f"{num_raw} {quote_anchor}".lower()
    # 先对自身是 p<... / R²=... 的表达式直接定名
    if re.search(r"p\s*[<>≤≥=]", num_raw, re.I):
        return "显著性" if lang == "zh" else "Significance"
    if re.search(r"r[²2]\s*=", num_raw, re.I):
        return "拟合度" if lang == "zh" else "Goodness of Fit"
    # 其余在数值附近窗口 ±36 字符内匹配指标名，避免误配同句其它指标
    pos = quote_anchor.lower().find(num_raw.lower())
    window = quote_anchor[max(0, pos - 36):pos + len(num_raw) + 20] if pos >= 0 else quote_anchor
    w_low = window.lower()
    for pat, zh_lbl, en_lbl in _METRIC_LABEL_RULES:
        if re.search(pat, w_low, re.I):
            return zh_lbl if lang == "zh" else en_lbl
    return ""


def _build_kpi_cards(
    matched_nums: list[str],
    all_anchors: list[dict[str, Any]],
    lang: str,
    max_cards: int = 4,
) -> list[dict[str, str]]:
    """从经核验的数值锚点中提炼最多 4 张 KPI 数值卡片（值严格逐字保真）。"""
    anchor_map = {a["raw"]: a for a in all_anchors}
    cards: list[dict[str, str]] = []
    seen_labels: set[str] = set()
    for raw_n in matched_nums:
        # 跳过纯 ± 误差或纯温度等非主指标
        if re.search(r"°c|℃|^[-+−]?\d+k$", raw_n, re.I):
            continue
        anc = anchor_map.get(raw_n) or {}
        lbl = _infer_kpi_label(raw_n, anc.get("quote_anchor", ""), lang)
        if not lbl or lbl in seen_labels:
            continue
        seen_labels.add(lbl)
        cards.append({"value": raw_n, "label": lbl})
        if len(cards) >= max_cards:
            break
    return cards if len(cards) >= 2 else []


def _build_pipeline_steps(sents: list[str], lang: str, max_steps: int = 4) -> list[dict[str, str]]:
    """从方法段落提炼 2–4 个方法阶段流程卡片（不虚构步骤）。"""
    steps: list[dict[str, str]] = []
    for raw in sents:
        c = _clean_sentence(raw)
        if len(c) < 16:
            continue
        if re.match(r"^(?:fig(?:ure)?|table|eq(?:uation)?|图|表|公式)\s*\.?\s*\(?[\divx]+\)?", c, re.I):
            continue
        parts = re.split(r"[:：]", c, maxsplit=1)
        if len(parts) == 2 and 3 <= len(parts[0]) <= 26:
            st_title, st_desc = parts[0].strip(), parts[1].strip()
        else:
            words = c.split()
            if lang == "en" and len(words) >= 4:
                st_title = " ".join(words[:3]).rstrip(",;.")
                st_desc = c
            else:
                st_title = c[:10].rstrip("，；、 ")
                st_desc = c
        st_title, _ = truncate_smart(st_title, 14 if lang == "zh" else 24)
        st_desc, _ = truncate_smart(st_desc, 26 if lang == "zh" else 56)
        steps.append({"step": f"{len(steps) + 1:02d}", "title": st_title, "desc": st_desc})
        if len(steps) >= max_steps:
            break
    return steps if len(steps) >= 2 else []


def _format_table_for_slide(raw_table: dict[str, Any] | None) -> dict[str, Any] | None:
    """将提取的真实管道表格裁剪为适合 PPT 三线表呈现的紧凑尺寸。"""
    if not raw_table:
        return None
    headers = [re.sub(r"\*{1,2}|`", "", str(h)).strip() for h in raw_table.get("headers", [])]
    rows = [
        [re.sub(r"\*{1,2}|`", "", str(cell)).strip() for cell in r]
        for r in raw_table.get("rows", [])
    ]
    if len(headers) < 2 or not rows:
        return None
    # 控制可读性：最多 5 列、6 行数据；超 6 行时保留前 5 行与末行（常见 Ours/本文方法 行）
    headers = headers[:5]
    raw_cap = (rows[:5] + rows[-1:]) if len(rows) > 6 else rows
    rows = [r[:5] for r in raw_cap]
    return {
        "headers": headers,
        "rows": rows,
        "caption": re.sub(r"\*{1,2}|`", "", str(raw_table.get("caption", ""))).strip(),
    }


def _pick_bullets(
    sentences: list[str],
    max_items: int,
    lang: str,
    prefer_numbers: bool = True,
    skip_pipe_rows: bool = False,
) -> tuple[list[str], list[str]]:
    """挑选最多 max_items 条高信息密度要点，并返回 (精炼要点列表, 剩余备用句列表供演讲备注使用)。"""
    max_len = 46 if lang == "zh" else 108
    scored: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for idx, raw in enumerate(sentences):
        c = _clean_sentence(raw)
        if len(c) < 10 or re.match(r"^[|\s:\-]+$", c):
            continue
        if skip_pipe_rows and c.count(" | ") >= 2:
            continue
        # 跳过纯图注重复行（保留在 visual 区域）
        if re.match(r"^(?:fig(?:ure)?|table|图|表)\s*\.?\s*\d+\s*[:：.]", c, re.I) and len(c) > 40:
            continue
        key = re.sub(r"\W+", "", c.lower())[:36]
        if key in seen:
            continue
        seen.add(key)
        sc = _score_sentence_evidence(c, prefer_numbers=prefer_numbers)
        scored.append((sc, idx, c))

    scored.sort(key=lambda x: (-x[0], x[1]))
    chosen = scored[:max_items]
    chosen_idxs = {idx for _, idx, _ in chosen}
    chosen.sort(key=lambda x: x[1])

    bullets: list[str] = []
    for _, _, txt in chosen:
        short, _ = truncate_smart(txt, max_len)
        bullets.append(short)

    extras = [txt for _, idx, txt in scored if idx not in chosen_idxs]
    return bullets, extras


def _match_anchors_for_text(
    text_blob: str,
    all_anchors: list[dict[str, Any]],
    limit: int = 8,
) -> list[str]:
    """仅从真实存在于 paper_digest 的数值锚点中匹配当前页引用的数值（防改写与捏造）。"""
    found: list[str] = []
    page_nums = extract_quant_numbers(text_blob)
    anchor_raw_set = {a["raw"] for a in all_anchors}
    anchor_norm_map = {a["normalized"]: a["raw"] for a in all_anchors}
    from ppt_common import normalize_number_token
    for pn in page_nums:
        if pn in anchor_raw_set:
            if pn not in found:
                found.append(pn)
        else:
            norm = normalize_number_token(pn)
            if norm in anchor_norm_map and anchor_norm_map[norm] not in found:
                found.append(anchor_norm_map[norm])
        if len(found) >= limit:
            break
    return found


def _build_speaker_notes(
    role: str,
    lang: str,
    page_num: int,
    total_pages: int,
    prev_role: str,
    next_role: str,
    slide_text: str,
    ref_display: str,
    section_name: str,
    source_page: int | None,
    extra_context: list[str],
    visual_type: str,
    is_cover: bool = False,
) -> tuple[str, dict[str, float]]:
    """生成与页内文字分离的三段式演讲备注，并检测/压低与页内文字的重叠度。"""
    src_loc_zh = f"原文《{section_name}》" + (f"第 {source_page} 页" if source_page else "")
    src_loc_en = f"source section '{section_name}'" + (f" (p. {source_page})" if source_page else "")
    ref_zh = f"结合 {ref_display}" if ref_display else "依据本节正文论述"
    ref_en = f"paired with {ref_display}" if ref_display else "grounded in the section text"

    if lang == "zh":
        prev_lbl = ROLE_LABELS.get(prev_role, ("前页", ""))[0]
        next_lbl = ROLE_LABELS.get(next_role, ("后续内容", ""))[0]
        if is_cover:
            trans = "开场先向听众点明本次学术汇报的核心问题脉络、汇报时长以及证据溯源规则。"
            focus = f"本页不急于展开细节；用一句话交代研究主题与材料范围（来源：{src_loc_zh}），提示后续每页右下角均保留论文定位。"
            qa = "听众若开场关注背景或数据边界，说明稍后会在实验设置与局限页统一展开具体指标和适用范围。"
        else:
            trans = f"承接上一页的「{prev_lbl}」，本页（第 {page_num}/{total_pages} 页）转向解释当前环节在整条论证链中的作用。"
            if visual_type == "schematic":
                focus = f"务必口头澄清：{ref_zh}属于结构/流程示意图，仅用于帮助理解设计思路，切勿被误读为实测统计结果；讲完可顺势过渡至「{next_lbl}」。"
            elif role == "limitation":
                focus = f"诚实说明研究的假设、样本或泛化限制，避免夸大适用范围；这能增强听众对前文主结论的信任，并为「{next_lbl}」做好收束。"
            elif role == "conclusion":
                focus = f"回扣开篇提出的核心科学问题，用简洁口径总结主要贡献与证据边界，提醒听众页内每个关键判断均可在 {src_loc_zh} 复核。"
            else:
                focus = f"建议讲解时先引导视线看 {ref_zh} 的关键趋势或对照条件，再解读背后的机制与工程含义，而不要逐字朗读屏幕条目；随后引出「{next_lbl}」。"
            if role == "result" or role == "comparison":
                qa = f"预判追问：可能被问及指标波动、基线公平性或统计显著性。答复时请回到 {src_loc_zh} 核对样本量、误差范围和实验协议，若材料未报告额外测试须明确说明。"
            elif role == "method":
                qa = f"预判追问：可能被问及关键超参数、计算开销或替代架构取舍。请引用 {src_loc_zh} 解释设计动机，避免脱离原文作无依据外推。"
            elif role == "limitation":
                qa = f"预判追问：听众常追问改进方向与外部验证计划。可依据 {src_loc_zh} 陈述已知缺口与优先验证路径，区分已证实结果与未来设想。"
            else:
                qa = f"预判追问：若需核实背景定义或数据出处，请引导审阅者查阅 {src_loc_zh} 及配套证据映射表中的原句定位。"
        notes = f"[过渡] {trans}\n[讲解重点] {focus}\n[预判 Q&A] {qa}"
    else:
        prev_lbl = ROLE_LABELS.get(prev_role, ("prior slide", "prior slide"))[1]
        next_lbl = ROLE_LABELS.get(next_role, ("next section", "next section"))[1]
        if is_cover:
            trans = "Open by framing the talk agenda, allocated time, and how slide claims trace back to paper sections."
            focus = f"Keep the intro brief: introduce the study scope ({src_loc_en}) and note that citations appear in each slide footer."
            qa = "If asked early about assumptions or benchmark scope, mention that evaluation details and caveats follow in dedicated slides."
        else:
            trans = f"Building on {prev_lbl}, slide {page_num} of {total_pages} clarifies why this piece matters in the narrative arc."
            if visual_type == "schematic":
                focus = f"State explicitly that {ref_en} is a conceptual schematic rather than empirical measurements, then guide listeners toward {next_lbl}."
            elif role == "limitation":
                focus = f"Highlight scope boundaries and modeling assumptions candidly to calibrate expectations before moving to {next_lbl}."
            elif role == "conclusion":
                focus = f"Tie the core takeaway back to the opening research question and remind reviewers every claim maps to {src_loc_en}."
            else:
                focus = f"Walk listeners through {ref_en} by interpreting the underlying mechanism and context rather than reading bullets verbatim; bridge smoothly into {next_lbl}."
            if role in ("result", "comparison"):
                qa = f"Anticipated Q&A: Expect questions on variance, baseline fairness, or significance; cite {src_loc_en} for protocol conditions and flag unreported tests honestly."
            else:
                qa = f"Anticipated Q&A: Be ready to clarify design trade-offs or definitions using {src_loc_en} and the companion evidence mapping table."
        notes = f"[Transition] {trans}\n[Speaker Focus] {focus}\n[Anticipated Q&A] {qa}"

    # 如有未上屏的补充句且不会推高重叠率，则追加一句原论文补充线索
    metrics = compute_overlap_metrics(slide_text, notes)
    for cand in extra_context[:2]:
        short_cand, _ = truncate_smart(cand, 90 if lang == "zh" else 140)
        tag = "[补充背景] " if lang == "zh" else "[Extra Context] "
        trial = notes + "\n" + tag + short_cand
        m_trial = compute_overlap_metrics(slide_text, trial)
        if m_trial["jaccard"] < 0.42 and m_trial["containment"] < 0.55 and m_trial["exact_line_ratio"] < 0.45:
            notes = trial
            metrics = m_trial
            break

    return notes, metrics


def _find_matching_image(ref_id: str, images: list[dict[str, Any]]) -> str:
    if not ref_id:
        return ""
    for img in images:
        if img.get("matched_ref_id") == ref_id:
            return img.get("path", "")
    # 子图容错匹配：fig:1a -> fig:1
    base = re.sub(r"[a-z]$", "", ref_id)
    for img in images:
        if img.get("matched_ref_id") == base:
            return img.get("path", "")
    return ""


def plan_deck(
    digest: dict[str, Any],
    max_slides_override: int | None = None,
    audience_override: str = "",
    duration_override: int | None = None,
    lang_override: str = "",
) -> dict[str, Any]:
    paper = digest.get("paper", {})
    constraints = dict(digest.get("constraints", {}))
    if max_slides_override is not None:
        constraints["max_slides"] = max(3, min(max_slides_override, 40))
    if audience_override:
        constraints["audience"] = audience_override
    if duration_override is not None:
        constraints["duration_min"] = duration_override

    max_slides = int(constraints.get("max_slides") or 12)
    lang = lang_override if lang_override in ("zh", "en") else (paper.get("language") or "zh")
    sections: list[dict[str, Any]] = paper.get("sections", [])
    fig_tabs: list[dict[str, Any]] = paper.get("figures_tables", [])
    raw_tables: list[dict[str, Any]] = paper.get("tables", [])
    anchors: list[dict[str, Any]] = paper.get("number_anchors", [])
    limitations: list[dict[str, Any]] = paper.get("limitations", [])
    images: list[dict[str, Any]] = digest.get("images", [])
    used_table_indices: set[int] = set()
    primary_source = digest.get("source_files", ["paper"])[0] if digest.get("source_files") else "paper"
    for sf in digest.get("source_files", []):
        if sf.lower().endswith((".pdf", ".md", ".txt", ".tex")):
            primary_source = sf
            break

    # 按类型分类图表：严格隔离 schematic 与 experimental/table
    schematics = [f for f in fig_tabs if f.get("visual_type") == "schematic" and not f.get("uncaptioned")]
    exp_visuals = [
        f for f in fig_tabs
        if f.get("visual_type") in ("experimental", "table", "figure_unspecified") and not f.get("uncaptioned")
    ]
    # 若某些图表仅被正文引用而无题注，仍记录供核验但不强行当作主图
    equations = [f for f in fig_tabs if f.get("kind") == "eq" and not f.get("uncaptioned")]

    # 汇总各角色对应原文节
    prob_secs = _find_sections_by_role(sections, ("problem", "abstract"))
    meth_secs = _find_sections_by_role(sections, ("method",))
    exp_secs = _find_sections_by_role(sections, ("experiment",))
    res_secs = _find_sections_by_role(sections, ("result",))
    cmp_secs = _find_sections_by_role(sections, ("comparison",))
    lim_secs = _find_sections_by_role(sections, ("limitation",))
    con_secs = _find_sections_by_role(sections, ("conclusion",))

    draft_slides: list[dict[str, Any]] = []

    def add_slide(
        role: str,
        title_src: str,
        fallback_title: str,
        sents: list[str],
        src_sec: dict[str, Any] | None,
        visual: dict[str, Any] | None = None,
        prefer_numbers: bool = True,
        max_bullets: int = 4,
    ) -> None:
        title, title_trunc = _make_action_title(role, title_src, fallback_title, lang)

        # 为结果/对比页优先匹配真实 Markdown 三线对比表（仅用原文已有表格）
        slide_table = None
        if role in ("result", "comparison") and raw_tables:
            for tidx, rt in enumerate(raw_tables):
                if tidx in used_table_indices:
                    continue
                if visual and visual.get("visual_type") == "table":
                    slide_table = _format_table_for_slide(rt)
                    used_table_indices.add(tidx)
                    break
                if not visual:
                    slide_table = _format_table_for_slide(rt)
                    used_table_indices.add(tidx)
                    break

        bullets, extra_ctx = _pick_bullets(
            sents,
            max_items=(3 if slide_table else max_bullets),
            lang=lang,
            prefer_numbers=prefer_numbers,
            skip_pipe_rows=bool(slide_table),
        )
        if not bullets:
            bullets = [
                ("待补充：请结合原文该节核对要点（当前自动提取文本不足）。" if lang == "zh" else "Review source section to refine key points (limited extracted text).")
            ]

        sec_name = src_sec["title"] if src_sec else ("Overview" if lang == "en" else "全文")
        src_file = (src_sec.get("source_file") if src_sec else "") or primary_source
        src_page = src_sec.get("start_page") if src_sec else 1
        ref_id = visual["id"] if visual else ""
        ref_disp = format_ref_display(ref_id, lang) if ref_id else ""
        vtype = visual.get("visual_type", "") if visual else ""
        if visual and visual.get("page"):
            src_page = visual["page"]
        if visual and visual.get("section"):
            sec_name = visual["section"]
        if visual and visual.get("source_file"):
            src_file = visual["source_file"]

        table_blob = ""
        if slide_table:
            table_blob = " ".join(slide_table["headers"]) + " " + " ".join(
                c for row in slide_table["rows"] for c in row
            )
        slide_blob = title + "\n" + "\n".join(bullets) + ("\n" + table_blob if table_blob else "")
        matched_nums = _match_anchors_for_text(
            slide_blob + ("\n" + visual.get("caption", "") if visual else ""),
            anchors,
            limit=12,
        )
        # KPI 卡片（仅在关键结果/实验/结论页且存在明确指标标签与原文数值时生成）
        kpi_cards: list[dict[str, str]] = []
        if role in ("result", "comparison", "conclusion") and not slide_table:
            kpi_cards = _build_kpi_cards(matched_nums, anchors, lang, max_cards=(3 if visual else 4))
        # 方法阶段流程卡片（仅在核心方法页生成）
        pipeline_steps: list[dict[str, str]] = []
        if role == "method" and not visual:
            pipeline_steps = _build_pipeline_steps(sents, lang, max_steps=4)
        quote_anchor = ""
        if visual and visual.get("caption"):
            quote_anchor = visual["caption"][:160]
        elif sents:
            quote_anchor = _clean_sentence(sents[0])[:160]

        visual_spec = None
        if visual:
            img_path = _find_matching_image(ref_id, images)
            visual_role = (
                "schematic_not_experimental_data"
                if vtype == "schematic"
                else ("quantitative_table" if vtype == "table" else "experimental_evidence")
            )
            visual_spec = {
                "ref_id": ref_id,
                "display_label": ref_disp or visual.get("display_label", ref_id),
                "visual_type": vtype,
                "visual_role": visual_role,
                "caption": (visual.get("caption") or "")[:180],
                "page": visual.get("page"),
                "section": visual.get("section", sec_name),
                "image_path": img_path,
                "warning": (
                    ("示意图：仅展示方法/结构逻辑，非实验测量数据" if lang == "zh" else "Schematic: conceptual illustration only, NOT experimental data")
                    if vtype == "schematic"
                    else ""
                ),
            }

        slide_obj: dict[str, Any] = {
            "role": role,
            "role_label": ROLE_LABELS[role][0 if lang == "zh" else 1],
            "title": title,
            "title_truncated": title_trunc,
            "bullets": bullets,
            "visual": visual_spec,
            "evidence_refs": [{
                "source_file": src_file,
                "page": src_page,
                "section": sec_name,
                "fig_or_table_id": ref_id,
                "fig_display": ref_disp,
                "visual_type": vtype or "text_section",
                "quote_anchor": quote_anchor,
                "numbers": matched_nums,
            }],
            "_extra_context": extra_ctx,
        }
        if kpi_cards:
            slide_obj["kpi_cards"] = kpi_cards
        if pipeline_steps:
            slide_obj["pipeline_steps"] = pipeline_steps
        if slide_table:
            slide_obj["table_data"] = slide_table
        draft_slides.append(slide_obj)

    # 1. Cover 封面页
    cover_title, cover_trunc = truncate_smart(paper.get("title") or "Academic Presentation", 56 if lang == "zh" else 88)
    audience = constraints.get("audience") or ("领域同行与评审" if lang == "zh" else "Academic Reviewers & Peers")
    duration = constraints.get("duration_min")
    meta_parts = []
    if paper.get("year"):
        meta_parts.append(str(paper["year"]))
    meta_parts.append(f"{'受众' if lang == 'zh' else 'Audience'}: {audience}")
    if duration:
        meta_parts.append(f"{duration} min")
    draft_slides.append({
        "role": "cover",
        "role_label": ROLE_LABELS["cover"][0 if lang == "zh" else 1],
        "title": cover_title,
        "title_truncated": cover_trunc,
        "subtitle": str(paper.get("authors") or ""),
        "meta_line": "  |  ".join(meta_parts),
        "bullets": [],
        "visual": None,
        "evidence_refs": [{
            "source_file": primary_source,
            "page": 1,
            "section": "Title / Cover",
            "fig_or_table_id": "",
            "fig_display": "",
            "visual_type": "metadata",
            "quote_anchor": (paper.get("title") or "")[:140],
            "numbers": [],
        }],
        "_extra_context": [],
    })

    # 计算剩余可用内容页预算（保留封面 + 问题 + 方法 + >=1 结果 + 局限 + 结论）
    body_budget = max_slides - 1

    # 极紧预算 (max_slides <= 4)
    if body_budget <= 3:
        prob_sents = [s for sec in prob_secs for s in sec["sentences"]]
        meth_sents = [s for sec in meth_secs for s in sec["sentences"]]
        res_sents = [s for sec in (res_secs + cmp_secs) for s in sec["sentences"]]
        lim_sents = [x["text"] for x in limitations] or [s for sec in lim_secs for s in sec["sentences"]]
        con_sents = [s for sec in con_secs for s in sec["sentences"]]

        add_slide(
            "problem",
            (prob_sents[0] if prob_sents else ""),
            "研究问题与核心方案" if lang == "zh" else "Research Problem & Approach",
            prob_sents[:2] + meth_sents[:2],
            (prob_secs or meth_secs or sections or [None])[0],
            visual=schematics[0] if schematics else None,
            prefer_numbers=False,
        )
        add_slide(
            "result",
            (res_sents[0] if res_sents else ""),
            "关键实验证据" if lang == "zh" else "Key Quantitative Evidence",
            res_sents[:4],
            (res_secs or cmp_secs or sections or [None])[0],
            visual=exp_visuals[0] if exp_visuals else None,
            prefer_numbers=True,
        )
        if body_budget >= 3:
            add_slide(
                "conclusion",
                (con_sents[0] if con_sents else ""),
                "结论与适用边界" if lang == "zh" else "Conclusions & Limitations",
                con_sents[:2] + lim_sents[:2],
                (con_secs or lim_secs or sections or [None])[0],
                prefer_numbers=True,
            )
    else:
        # 常规预算：至少保证 problem, method, result, limitation, conclusion（共 5 页核心骨架）
        core_slots = 5
        extra_slots = max(0, body_budget - core_slots)

        # Problem 页
        prob_sents = [s for sec in prob_secs for s in sec["sentences"]]
        if not prob_sents and sections:
            prob_sents = sections[0]["sentences"]
        add_slide(
            "problem",
            prob_sents[0] if prob_sents else "",
            "研究动机与核心缺口" if lang == "zh" else "Problem & Research Gap",
            prob_sents,
            (prob_secs or sections or [None])[0],
            visual=None,
            prefer_numbers=False,
        )

        # Method 页（挂接示意图 schematic 并显式标注非实验数据！）
        meth_sents = [s for sec in meth_secs for s in sec["sentences"]]
        meth_visual = schematics[0] if schematics else (equations[0] if equations else None)
        add_slide(
            "method",
            meth_sents[0] if meth_sents else "",
            "核心方法与整体架构" if lang == "zh" else "Proposed Method & Architecture",
            meth_sents,
            (meth_secs or sections or [None])[0],
            visual=meth_visual,
            prefer_numbers=False,
        )

        # 如有多余预算且有实验设置节 → 单独设 experiment 页
        if extra_slots > 0 and exp_secs:
            exp_sents = [s for sec in exp_secs for s in sec["sentences"]]
            add_slide(
                "experiment",
                exp_sents[0] if exp_sents else "",
                "实验协议与评价基准" if lang == "zh" else "Experimental Setup & Metrics",
                exp_sents,
                exp_secs[0],
                visual=None,
                prefer_numbers=True,
            )
            extra_slots -= 1

        # Result / Comparison 页：优先把 exp_visuals 一页一图展开
        all_res_sents = [s for sec in res_secs for s in sec["sentences"]]
        all_cmp_sents = [s for sec in cmp_secs for s in sec["sentences"]]
        combined_res_sents = all_res_sents + all_cmp_sents
        if not combined_res_sents:
            # 兜底：从包含数值锚点最多的章节抽句子
            ranked = sorted(sections, key=lambda s: len(extract_quant_numbers(s["text"])), reverse=True)
            if ranked:
                combined_res_sents = ranked[0]["sentences"]

        max_result_pages = 1 + min(extra_slots, max(0, len(exp_visuals) - 1))
        if extra_slots > 0 and len(exp_visuals) == 0 and all_cmp_sents:
            max_result_pages = 2
        max_result_pages = min(max_result_pages, 1 + extra_slots)
        used_extra_for_res = max_result_pages - 1
        extra_slots -= used_extra_for_res

        if exp_visuals:
            for i in range(max_result_pages):
                vis = exp_visuals[i] if i < len(exp_visuals) else None
                role_here = "result" if i == 0 else "comparison"
                # 筛选与当前图号或页码最相关的句子
                rel_sents: list[str] = []
                if vis:
                    vid = vis["id"]
                    vnum = vid.split(":", 1)[1] if ":" in vid else vid
                    for s in combined_res_sents:
                        if re.search(rf"(?:fig|table|图|表)\s*\.?\s*{re.escape(vnum)}\b", s, re.I):
                            rel_sents.append(s)
                    if vis.get("caption"):
                        rel_sents.insert(0, vis["caption"])
                if len(rel_sents) < 3:
                    # 避免不同结果页完全重复同一批句子
                    slice_start = i * 2
                    for s in combined_res_sents[slice_start:]:
                        if s not in rel_sents:
                            rel_sents.append(s)
                        if len(rel_sents) >= 6:
                            break
                if not rel_sents:
                    rel_sents = combined_res_sents
                headline = rel_sents[0] if rel_sents else ""
                src_sec = (res_secs if role_here == "result" and res_secs else (cmp_secs or res_secs or sections or [None]))[0]
                add_slide(
                    role_here,
                    headline,
                    ("核心实验结果" if i == 0 else "对比与消融分析") if lang == "zh" else ("Main Quantitative Result" if i == 0 else "Comparison & Ablation"),
                    rel_sents,
                    src_sec,
                    visual=vis,
                    prefer_numbers=True,
                )
        else:
            add_slide(
                "result",
                combined_res_sents[0] if combined_res_sents else "",
                "关键结果与证据" if lang == "zh" else "Key Results & Evidence",
                combined_res_sents,
                (res_secs or sections or [None])[0],
                visual=None,
                prefer_numbers=True,
            )
            if max_result_pages >= 2 and all_cmp_sents:
                add_slide(
                    "comparison",
                    all_cmp_sents[0],
                    "对比与消融分析" if lang == "zh" else "Comparison & Ablation",
                    all_cmp_sents,
                    cmp_secs[0],
                    visual=None,
                    prefer_numbers=True,
                )

        # 若还有预算且存在第二张示意图，用于补充技术细节
        if extra_slots > 0 and len(schematics) > 1:
            sc2 = schematics[1]
            add_slide(
                "method",
                sc2.get("caption", ""),
                "核心组件与流程细化" if lang == "zh" else "Architecture Detail",
                [sc2.get("caption", "")] + meth_sents[2:6],
                (meth_secs or sections or [None])[0],
                visual=sc2,
                prefer_numbers=False,
            )
            extra_slots -= 1

        # Limitation 页（学术诚实必需页）
        lim_sents = [x["text"] for x in limitations]
        if not lim_sents and lim_secs:
            lim_sents = [s for sec in lim_secs for s in sec["sentences"]]
        if not lim_sents:
            lim_sents = [
                ("原文未显式列出独立局限小节；汇报时需提醒当前结论仅受限于已报告实验设置与数据集范围。" if lang == "zh" else "No standalone limitations section was detected; note that conclusions remain bounded by the reported protocol and datasets.")
            ]
        lim_sec_obj = lim_secs[0] if lim_secs else (
            {"title": limitations[0]["section"], "source_file": limitations[0]["source_file"], "start_page": limitations[0]["page"]}
            if limitations else (sections[-1] if sections else None)
        )
        add_slide(
            "limitation",
            lim_sents[0] if lim_sents else "",
            "研究局限与适用边界" if lang == "zh" else "Limitations & Scope Boundaries",
            lim_sents,
            lim_sec_obj,
            visual=None,
            prefer_numbers=False,
        )

        # Conclusion 页
        con_sents = [s for sec in con_secs for s in sec["sentences"]]
        if not con_sents:
            con_sents = (all_res_sents[:2] if all_res_sents else []) + (lim_sents[:1] if lim_sents else [])
        add_slide(
            "conclusion",
            con_sents[0] if con_sents else "",
            "核心结论与研究贡献" if lang == "zh" else "Key Takeaways & Contributions",
            con_sents,
            (con_secs or sections or [None])[-1],
            visual=None,
            prefer_numbers=True,
        )

        # 若还有预算且存在关键公式或补充表 → 增加 Q&A 支撑附录页
        if extra_slots > 0 and (equations or len(fig_tabs) > 1):
            qa_lines: list[str] = []
            for eq in equations[:2]:
                qa_lines.append(f"{format_ref_display(eq['id'], lang)}: {eq.get('caption') or eq.get('section', '')}")
            for ft in exp_visuals[max_result_pages:max_result_pages + 2]:
                qa_lines.append(f"{format_ref_display(ft['id'], lang)} (p.{ft.get('page') or '?'}): {ft.get('caption', '')}")
            if not qa_lines:
                qa_lines = [
                    ("复核入口：全部页面主张均通过 evidence_map.csv/.json 映射至论文原句与页码。" if lang == "zh" else "Traceability: all slide claims map to paper quotes and pages via evidence_map.")
                ]
            add_slide(
                "qa",
                "备选 Q&A 证据与索引" if lang == "zh" else "Backup Evidence & Index for Q&A",
                "备选 Q&A 证据与索引" if lang == "zh" else "Backup Evidence & Index for Q&A",
                qa_lines,
                sections[-1] if sections else None,
                visual=equations[0] if equations else None,
                prefer_numbers=True,
            )

    # 严格截断至 max_slides（绝不越界，保留封面与末页结论）
    if len(draft_slides) > max_slides:
        head = draft_slides[:max_slides - 2]
        tail = draft_slides[-2:]
        draft_slides = head + tail

    # 为每页分配页号并生成分离式、去重的演讲备注
    total = len(draft_slides)
    final_slides: list[dict[str, Any]] = []
    for idx, sl in enumerate(draft_slides, 1):
        prev_role = draft_slides[idx - 2]["role"] if idx > 1 else ""
        next_role = draft_slides[idx]["role"] if idx < total else "qa"
        slide_text = sl["title"] + "\n" + "\n".join(sl.get("bullets", []))
        ev0 = sl["evidence_refs"][0]
        vspec = sl.get("visual") or {}
        notes, overlap = _build_speaker_notes(
            role=sl["role"],
            lang=lang,
            page_num=idx,
            total_pages=total,
            prev_role=prev_role,
            next_role=next_role,
            slide_text=slide_text,
            ref_display=vspec.get("display_label", ""),
            section_name=ev0.get("section", ""),
            source_page=ev0.get("page"),
            extra_context=sl.pop("_extra_context", []),
            visual_type=vspec.get("visual_type", ""),
            is_cover=(sl["role"] == "cover"),
        )
        sl["slide_number"] = idx
        sl["speaker_notes"] = notes
        sl["notes_overlap_check"] = overlap
        final_slides.append(sl)

    # 汇总图表使用核查（是否误把示意图作为结果页主图）
    schematic_misuse = [
        s["slide_number"]
        for s in final_slides
        if s["role"] in ("result", "comparison") and (s.get("visual") or {}).get("visual_type") == "schematic"
    ]

    return {
        "schema_version": "1.0",
        "generated_at": utc_now_iso(),
        "case_id": digest.get("case_id", "unknown_case"),
        "paper_title": paper.get("title", ""),
        "language": lang,
        "audience": constraints.get("audience") or ("领域同行与评审" if lang == "zh" else "Academic Reviewers & Peers"),
        "duration_min": constraints.get("duration_min"),
        "max_slides": max_slides,
        "planned_slide_count": len(final_slides),
        "template_path": digest["templates"][0]["path"] if digest.get("templates") else "",
        "narrative_arc": [s["role"] for s in final_slides],
        "schematic_misuse_slides": schematic_misuse,
        "slides": final_slides,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="将 paper_digest.json 规划为符合约束的 deck_spec.json")
    parser.add_argument("--digest", required=True, help="paper_digest.json 路径")
    parser.add_argument("--out", required=True, help="输出 deck_spec.json 路径")
    parser.add_argument("--case-json", default="", help="可选 case.json 覆盖约束")
    parser.add_argument("--max-slides", type=int, default=None, help="显式覆盖页数上限")
    parser.add_argument("--audience", default="", help="显式覆盖目标受众")
    parser.add_argument("--duration-min", type=int, default=None, help="显式覆盖汇报时长（分钟）")
    parser.add_argument("--lang", default="", choices=["", "zh", "en"], help="强制输出语言")
    args = parser.parse_args()

    digest = read_json_safe(Path(args.digest))
    if args.case_json and Path(args.case_json).exists():
        cj = read_json_safe(Path(args.case_json))
        c = extract_case_constraints(cj)
        digest.setdefault("constraints", {}).update({k: v for k, v in c.items() if v})

    spec = plan_deck(
        digest=digest,
        max_slides_override=args.max_slides,
        audience_override=args.audience,
        duration_override=args.duration_min,
        lang_override=args.lang,
    )
    write_json(Path(args.out), spec)
    print(
        f"[outline_planner] 完成: slides={spec['planned_slide_count']}/{spec['max_slides']}, "
        f"arc={' -> '.join(spec['narrative_arc'])}, schematic_misuse={spec['schematic_misuse_slides']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
