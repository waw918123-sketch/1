#!/usr/bin/env python3
"""论文转学术 PPT 叙事规划与核心智能算法脚本（v3）。

核心算法（纯 Python 3 标准库）：
1. BM25 + TextRank + 章节先验 + 定量密度联合打分，配合 MMR (λ=0.7) 去冗余选句与 Action Title；
2. 跨模态图文精确最大权二分匹配（匈牙利算法），强制隔离 schematic（概念页）与 experimental/table（数据页）；
3. DP 均匀页容量分页（避免前页塞爆、末页孤零零 1 条）；
4. 演讲备注 TF-IDF 差异化互补算法（筛除复述句，补入实验条件、消融细节与预判 Q&A 原文证据）。
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from ppt_common import (
    BM25Index,
    build_idf_map,
    compute_overlap_metrics,
    compute_textrank_scores,
    dp_paginate_items,
    extract_case_constraints,
    extract_quant_numbers,
    format_ref_display,
    max_weight_bipartite_matching,
    normalize_number_token,
    read_json_safe,
    split_sentences_academic,
    tfidf_cosine_similarity,
    tokenize_academic,
    truncate_smart,
    utc_now_iso,
    write_json,
)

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

# 各叙事槽位双语 BM25 查询词（与论文标题词组合提升主线召回）
_SLOT_QUERIES: dict[str, list[str]] = {
    "problem": ["problem", "challenge", "existing", "limitation", "gap", "struggle", "degrade", "missing", "问题", "挑战", "现有", "传统", "瓶颈", "不足", "难以", "缺乏"],
    "method": ["propose", "framework", "architecture", "module", "gating", "tokenizer", "controller", "loss", "algorithm", "提出", "框架", "架构", "编码", "门控", "损失", "机制", "方法"],
    "experiment": ["benchmark", "dataset", "baseline", "evaluate", "protocol", "split", "warmup", "batch", "latency", "数据集", "基准", "基线", "协议", "交叉", "温度", "设置", "实验"],
    "result": ["achieve", "outperform", "accuracy", "rmse", "mae", "f1", "auc", "latency", "improve", "reduce", "significant", "准确率", "延迟", "误差", "优于", "提升", "降低", "达到", "显著"],
    "comparison": ["compare", "baseline", "ablation", "removing", "without", "drop", "versus", "vs", "sensitivity", "对比", "消融", "基线", "去除", "相比", "下降", "敏感"],
    "limitation": ["limitation", "only", "tested", "not", "fail", "violate", "assumption", "sample", "future", "boundary", "局限", "不足", "仅在", "尚未", "极端", "失效", "假设", "边界", "未来"],
    "conclusion": ["conclusion", "bridge", "summary", "verify", "evidence", "support", "scope", "contribution", "结论", "总结", "兼顾", "验证", "证据", "界定", "贡献"],
}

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

_ACTION_VERBS = (
    "outperform", "improve", "reduce", "achieve", "propose", "show", "raise", "lower", "confirm", "bridge", "enable", "cut", "demonstrate",
    "提升", "降低", "优于", "达到", "提出", "发现", "显著", "实现", "证实", "兼顾", "界定", "缩减",
)

_COND_KEYWORDS = (
    "baseline", "split", "fold", "batch", "warmup", "protocol", "ablation", "removing", "without", "temperature", "cpu", "gpu", "dataset", "setup", "hyperparameter", "regularization",
    "基线", "交叉", "消融", "去除", "协议", "条件", "预热", "样本", "参数", "正则", "温度", "设置", "硬件", "对比",
)

_QA_KEYWORDS = (
    "limitation", "caveat", "only tested", "not been evaluated", "violate", "assumption", "sample size", "future", "removing", "ablation", "error bar", "p <", "p<", "±", "r²", "r2", "fail",
    "局限", "不足", "仅在", "尚未", "失效", "假设", "极端", "消融", "误差", "显著性", "边界", "未来", "波动",
)


def _clean_sentence(s: str) -> str:
    txt = re.sub(r"^[-*•]\s*", "", (s or "").strip())
    txt = re.sub(r"\*{1,2}|`", "", txt)
    txt = re.sub(r"^\|+|\|+$", "", txt)
    txt = re.sub(r"\s*\|\s*", " | ", txt)
    return re.sub(r"\s+", " ", txt).strip()


def _is_noisy_sentence(s: str, skip_pipe_rows: bool = True) -> bool:
    if len(s) < 10 or re.match(r"^[|\s:\-]+$", s):
        return True
    if skip_pipe_rows and s.count(" | ") >= 2:
        return True
    if re.match(r"^(?:fig(?:ure)?|table|图|表)\s*\.?\s*\d+\s*[:：.]", s, re.I) and len(s) > 40:
        return True
    return False


def _jaccard_tok(ta: set[str], tb: set[str]) -> float:
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    return inter / (len(ta) + len(tb) - inter) if (ta or tb) else 0.0


def _collect_sentence_pool(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """收集全文去重候选句（带精确 page/section/role/source_file 锚点）。"""
    pool: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for sec in sections:
        s_meta = sec.get("sentence_meta")
        if s_meta:
            items = s_meta
        else:
            items = [
                {
                    "text": st,
                    "page": sec.get("start_page", 1),
                    "section": sec.get("title", ""),
                    "role": sec.get("role", "other"),
                    "source_file": sec.get("source_file", ""),
                }
                for st in sec.get("sentences", [])
            ]
        for it in items:
            cleaned = _clean_sentence(it.get("text", ""))
            if _is_noisy_sentence(cleaned, skip_pipe_rows=True):
                continue
            dedup_k = re.sub(r"\W+", "", cleaned.lower())[:42]
            if dedup_k in seen_keys:
                continue
            seen_keys.add(dedup_k)
            pool.append({
                "text": cleaned,
                "tokens": tokenize_academic(cleaned),
                "tok_set": set(tokenize_academic(cleaned)),
                "page": it.get("page") or sec.get("start_page", 1),
                "section": it.get("section") or sec.get("title", ""),
                "role": it.get("role") or sec.get("role", "other"),
                "source_file": it.get("source_file") or sec.get("source_file", ""),
                "numbers": extract_quant_numbers(cleaned),
            })
    return pool


def select_claims_bm25_mmr(
    pool: list[dict[str, Any]],
    slot_role: str,
    paper_title: str,
    max_items: int,
    mmr_lambda: float = 0.7,
    prefer_numbers: bool = True,
    used_keys: set[str] | None = None,
    allowed_roles: tuple[str, ...] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """BM25 + TextRank + 章节角色先验 + 定量密度联合打分 + MMR (λ=0.7) 去冗余选句。

    返回 (选中论断列表, 未选中候选列表)。
    """
    if not pool:
        return [], []
    docs_tokens = [c["tokens"] for c in pool]
    bm25 = BM25Index(docs_tokens)
    # 超过 90 句仅对前 90 句算 TextRank，其余取均值防止大图 O(n^2)
    tr_scores = compute_textrank_scores(docs_tokens[:90]) if len(docs_tokens) <= 90 else (
        compute_textrank_scores(docs_tokens[:90]) + [0.35] * (len(docs_tokens) - 90)
    )
    query_toks = list(_SLOT_QUERIES.get(slot_role, [])) + tokenize_academic(paper_title)[:6]
    bm_raw = bm25.score_all(query_toks)
    bm_max = max(bm_raw) if bm_raw and max(bm_raw) > 0 else 1.0

    used_keys = used_keys if used_keys is not None else set()
    rel_scores: list[float] = []
    for idx, c in enumerate(pool):
        role_match = 1.0 if c["role"] == slot_role else (
            0.7 if (allowed_roles and c["role"] in allowed_roles) else (
                0.55 if (slot_role == "problem" and c["role"] == "abstract") else (
                    0.45 if (slot_role in ("result", "comparison") and c["role"] in ("result", "comparison")) else 0.08
                )
            )
        )
        quant_sc = min(len(c["numbers"]), 3) / 3.0
        action_sc = 1.0 if any(v in c["text"].lower() for v in _ACTION_VERBS) else 0.0
        len_ok = 1.0 if (18 <= len(c["text"]) <= 155) else 0.5
        colon_pen = -0.35 if c["text"].endswith((":", "：")) else 0.0
        # 复用惩罚（避免跨页反复挑同一句话）
        ck = re.sub(r"\W+", "", c["text"].lower())[:42]
        reuse_pen = -0.42 if ck in used_keys else 0.0

        w_quant = 0.28 if prefer_numbers else 0.05
        rel = (
            0.30 * (bm_raw[idx] / bm_max)
            + 0.34 * role_match
            + w_quant * quant_sc
            + 0.14 * tr_scores[idx]
            + 0.10 * action_sc
            + 0.06 * len_ok
            + colon_pen
            + reuse_pen
        )
        rel_scores.append(rel)

    max_rel = max(rel_scores) if rel_scores else 1.0
    min_rel = min(rel_scores) if rel_scores else 0.0
    span = max(max_rel - min_rel, 1e-6)
    norm_rel = [(r - min_rel) / span for r in rel_scores]

    # 优先限定在目标叙事角色（allowed_roles）且未全局复用的候选子集内执行 MMR，杜绝跨页串台
    def _is_used(i: int) -> bool:
        return re.sub(r"\W+", "", pool[i]["text"].lower())[:42] in used_keys

    primary_roles = set(allowed_roles) if allowed_roles else {slot_role}
    in_role_fresh = [i for i in range(len(pool)) if pool[i]["role"] in primary_roles and not _is_used(i)]
    in_role_all = [i for i in range(len(pool)) if pool[i]["role"] in primary_roles]
    any_fresh = [i for i in range(len(pool)) if not _is_used(i) and rel_scores[i] > -0.25]

    chosen_idxs: list[int] = []
    # 分层候选池：先角色内未用句 → 再角色内已用句（若不足）→ 再全局未用高分句（若角色内为空）
    if in_role_fresh:
        tiers = [in_role_fresh]
        if len(in_role_fresh) < max_items:
            tiers.append([i for i in any_fresh if i not in in_role_fresh])
    elif in_role_all:
        tiers = [in_role_all]
    else:
        tiers = [any_fresh or list(range(len(pool)))]

    for tier in tiers:
        remaining = list(tier)
        while len(chosen_idxs) < max_items and remaining:
            best_i = -1
            best_mmr = -1e9
            for cand_i in remaining:
                redundancy = 0.0 if not chosen_idxs else max(_jaccard_tok(pool[cand_i]["tok_set"], pool[s_i]["tok_set"]) for s_i in chosen_idxs)
                mmr = mmr_lambda * norm_rel[cand_i] - (1.0 - mmr_lambda) * redundancy
                if mmr > best_mmr:
                    best_mmr = mmr
                    best_i = cand_i
            if best_i < 0:
                break
            chosen_idxs.append(best_i)
            remaining.remove(best_i)

    # 保持原论文内先后次序以便叙事自然，同时把 MMR 首选句打标给 Action Title
    top_idx = chosen_idxs[0] if chosen_idxs else -1
    ordered_chosen = [
        dict(pool[i], _is_top_claim=(i == top_idx))
        for i in sorted(chosen_idxs)
    ]
    chosen_set = set(chosen_idxs)
    extras = [pool[i] for i in sorted(range(len(pool)), key=lambda k: -rel_scores[k]) if i not in chosen_set]
    return ordered_chosen, extras


def _make_action_title(role: str, headline_src: str, fallback: str, lang: str) -> tuple[str, bool]:
    max_len = 28 if lang == "zh" else 76
    clean = _clean_sentence(headline_src)
    if clean:
        parts = split_sentences_academic(clean)
        first_clause = re.split(r"[;；!?！？]", parts[0])[0].strip() if parts else clean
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


def _infer_kpi_label(num_raw: str, quote_anchor: str, lang: str) -> str:
    if re.search(r"p\s*[<>≤≥=]", num_raw, re.I):
        return "显著性" if lang == "zh" else "Significance"
    if re.search(r"r[²2]\s*=", num_raw, re.I):
        return "拟合度" if lang == "zh" else "Goodness of Fit"
    pos = quote_anchor.lower().find(num_raw.lower())
    window = quote_anchor[max(0, pos - 36):pos + len(num_raw) + 20] if pos >= 0 else quote_anchor
    w_low = window.lower()
    for pat, zh_lbl, en_lbl in _METRIC_LABEL_RULES:
        if re.search(pat, w_low, re.I):
            return zh_lbl if lang == "zh" else en_lbl
    return ""


def _build_kpi_cards(matched_nums: list[str], all_anchors: list[dict[str, Any]], lang: str, max_cards: int = 4) -> list[dict[str, str]]:
    anchor_map = {a["raw"]: a for a in all_anchors}
    cards: list[dict[str, str]] = []
    seen_labels: set[str] = set()
    for raw_n in matched_nums:
        if re.search(r"°c|℃|^[-+−]?\d+k$", raw_n, re.I):
            continue
        lbl = _infer_kpi_label(raw_n, (anchor_map.get(raw_n) or {}).get("quote_anchor", ""), lang)
        if not lbl or lbl in seen_labels:
            continue
        seen_labels.add(lbl)
        cards.append({"value": raw_n, "label": lbl})
        if len(cards) >= max_cards:
            break
    return cards if len(cards) >= 2 else []


def _build_pipeline_steps(sents: list[str], lang: str, max_steps: int = 4) -> list[dict[str, str]]:
    steps: list[dict[str, str]] = []
    for raw in sents:
        c = _clean_sentence(raw)
        if len(c) < 16 or re.match(r"^(?:fig(?:ure)?|table|eq(?:uation)?|图|表|公式)\s*\.?\s*\(?[\divx]+\)?", c, re.I):
            continue
        parts = re.split(r"[:：]", c, maxsplit=1)
        if len(parts) == 2 and 3 <= len(parts[0]) <= 26:
            st_title, st_desc = parts[0].strip(), parts[1].strip()
        else:
            words = c.split()
            st_title = " ".join(words[:3]).rstrip(",;.") if (lang == "en" and len(words) >= 4) else c[:10].rstrip("，；、 ")
            st_desc = c
        st_title, _ = truncate_smart(st_title, 14 if lang == "zh" else 24)
        st_desc, _ = truncate_smart(st_desc, 26 if lang == "zh" else 56)
        steps.append({"step": f"{len(steps) + 1:02d}", "title": st_title, "desc": st_desc})
        if len(steps) >= max_steps:
            break
    return steps if len(steps) >= 2 else []


def _format_table_for_slide(raw_table: dict[str, Any] | None) -> dict[str, Any] | None:
    if not raw_table:
        return None
    headers = [re.sub(r"\*{1,2}|`", "", str(h)).strip() for h in raw_table.get("headers", [])][:5]
    rows = [[re.sub(r"\*{1,2}|`", "", str(c)).strip() for c in r][:5] for r in raw_table.get("rows", [])][:6]
    if len(headers) < 2 or not rows:
        return None
    return {"headers": headers, "rows": rows, "caption": re.sub(r"\*{1,2}|`", "", str(raw_table.get("caption", ""))).strip()}


def _match_anchors_for_text(text_blob: str, all_anchors: list[dict[str, Any]], limit: int = 12) -> list[str]:
    found: list[str] = []
    anchor_raw_set = {a["raw"] for a in all_anchors}
    anchor_norm_map = {a["normalized"]: a["raw"] for a in all_anchors}
    for pn in extract_quant_numbers(text_blob):
        cand = pn if pn in anchor_raw_set else anchor_norm_map.get(normalize_number_token(pn), "")
        if cand and cand not in found:
            found.append(cand)
        if len(found) >= limit:
            break
    return found


def _find_matching_image(ref_id: str, images: list[dict[str, Any]]) -> str:
    if not ref_id:
        return ""
    for img in images:
        if img.get("matched_ref_id") == ref_id:
            return img.get("path", "")
    base = re.sub(r"[a-z]$", "", ref_id)
    for img in images:
        if img.get("matched_ref_id") == base:
            return img.get("path", "")
    return ""


def match_visuals_hungarian(
    slides_draft: list[dict[str, Any]],
    fig_tabs: list[dict[str, Any]],
    images: list[dict[str, Any]],
) -> dict[int, dict[str, Any]]:
    """跨模态图文精确最大权二分匹配（匈牙利算法）。

    硬约束：
    - schematic 仅允许匹配 problem / method 概念页；
    - experimental / table 仅允许匹配 experiment / result / comparison 数据页；
    - equation 仅允许匹配 method / qa 页；
    返回 {slide_draft_index: visual_dict}。
    """
    candidates = [f for f in fig_tabs if not f.get("uncaptioned")]
    matchable_slide_idxs = [i for i, sl in enumerate(slides_draft) if sl.get("role") in ("problem", "method", "experiment", "result", "comparison", "qa")]
    if not candidates or not matchable_slide_idxs:
        return {}

    vis_docs = [
        tokenize_academic(" ".join([f.get("caption", ""), f.get("section", ""), " ".join(f.get("context_snippets") or [])]))
        for f in candidates
    ]
    bm25 = BM25Index(vis_docs)

    weights: list[list[float]] = []
    for s_i in matchable_slide_idxs:
        sl = slides_draft[s_i]
        s_role = sl.get("role", "")
        s_text = sl.get("title", "") + " " + " ".join(sl.get("bullets", [])) + " " + sl.get("_raw_claim_blob", "")
        s_toks = tokenize_academic(s_text)
        s_tok_set = set(s_toks)
        s_sec = (sl.get("evidence_refs") or [{}])[0].get("section", "").lower()
        s_page = (sl.get("evidence_refs") or [{}])[0].get("page") or 1
        bm_scores = bm25.score_all(s_toks)
        bm_max = max(bm_scores) if bm_scores and max(bm_scores) > 0 else 1.0

        row: list[float] = []
        for j, vis in enumerate(candidates):
            vtype = vis.get("visual_type", "figure_unspecified")
            # 硬性跨类型隔离（绝不允许示意图冒充实验图！）
            allowed = False
            if vtype == "schematic":
                allowed = s_role in ("problem", "method")
            elif vtype in ("experimental", "table"):
                allowed = s_role in ("experiment", "result", "comparison")
            elif vtype == "equation":
                allowed = s_role in ("method", "qa")
            else:
                allowed = s_role in ("method", "experiment", "result", "comparison", "qa")
            if not allowed:
                row.append(-1.0)
                continue

            v_tok_set = set(vis_docs[j])
            jac = _jaccard_tok(s_tok_set, v_tok_set)
            bm_norm = bm_scores[j] / bm_max if bm_scores[j] > 0 else 0.0
            score = 0.25 + 1.4 * bm_norm + 1.1 * jac

            # 显式图号提及强加成
            vid = vis.get("id", "")
            vnum = vid.split(":", 1)[1] if ":" in vid else vid
            vkind_re = "table|tbl|表" if vid.startswith("table:") else ("eq|equation|公式" if vid.startswith("eq:") else "fig|figure|图")
            if vnum and re.search(rf"(?:{vkind_re})\s*\.?\s*\(?{re.escape(vnum)}\b", s_text, re.I):
                score += 2.5

            # 同章节与页码邻近加成
            v_sec = (vis.get("section") or "").lower()
            if s_sec and v_sec and (s_sec in v_sec or v_sec in s_sec):
                score += 0.8
            v_page = vis.get("page")
            if v_page and s_page:
                score += 0.3 / (1.0 + abs(int(s_page) - int(v_page)))

            # 有实际本地图片文件轻微优先
            if _find_matching_image(vid, images):
                score += 0.4
            # 对 schematic 在 method 页给强优先（概念架构图优先挂方法页，避免被 problem 抢走）
            if vtype == "schematic" and s_role == "method":
                score += 2.6
            elif vtype == "schematic" and s_role == "problem":
                score -= 0.1
                score = max(score, 0.25)
            # 对 table/experimental 在 result/comparison 页给优先
            if vtype in ("experimental", "table") and s_role in ("result", "comparison"):
                score += 0.45
            row.append(round(score, 4))
        weights.append(row)

    pairs = max_weight_bipartite_matching(weights, min_weight=0.05)
    return {matchable_slide_idxs[r]: candidates[c] for r, c, _w in pairs}


def build_complementary_notes(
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
    candidate_sentences: list[dict[str, Any]],
    visual_type: str,
    idf_map: dict[str, float] | None = None,
    is_cover: bool = False,
    used_note_texts: set[str] | None = None,
) -> tuple[str, dict[str, float]]:
    """TF-IDF 差异化互补演讲备注生成：筛除复述句，补入实验条件、消融细节与预判 Q&A 原文证据。"""
    src_loc_zh = f"原文《{section_name}》" + (f"第 {source_page} 页" if source_page else "")
    src_loc_en = f"source '{section_name}'" + (f" (p. {source_page})" if source_page else "")
    ref_zh = ref_display if ref_display else "本节正文"
    ref_en = ref_display if ref_display else "this section"

    # 筛选与当前页文字低重叠（非复述）、但提供额外条件/消融/Q&A 价值的原文句子
    cond_picks: list[tuple[float, dict[str, Any]]] = []
    qa_picks: list[tuple[float, dict[str, Any]]] = []
    bg_picks: list[tuple[float, dict[str, Any]]] = []
    slide_lines_norm = [re.sub(r"\s+", "", ln.lower()) for ln in slide_text.splitlines() if len(ln.strip()) >= 8]

    for cand in candidate_sentences:
        ctxt = _clean_sentence(cand.get("text", "") if isinstance(cand, dict) else str(cand))
        if len(ctxt) < 16 or _is_noisy_sentence(ctxt):
            continue
        c_norm = re.sub(r"\s+", "", ctxt.lower())
        if any((c_norm in sln or sln in c_norm) for sln in slide_lines_norm):
            continue
        ov = compute_overlap_metrics(slide_text, ctxt, idf_map=idf_map)
        # 严筛重复复述句
        if ov["jaccard"] >= 0.34 or ov["tfidf_cosine"] >= 0.44 or ov["containment"] >= 0.55:
            continue
        low = ctxt.lower()
        c_role = cand.get("role", "") if isinstance(cand, dict) else ""
        c_page = cand.get("page") if isinstance(cand, dict) else None
        used_pen = -0.75 if (used_note_texts and c_norm in used_note_texts) else 0.0
        rec = {"text": ctxt, "norm": c_norm, "page": c_page, "section": cand.get("section", "") if isinstance(cand, dict) else "", "role": c_role}
        if any(k in low for k in _QA_KEYWORDS) or c_role == "limitation":
            qa_score = 1.0 + (0.4 if c_role == "limitation" else 0.0) + (0.3 if extract_quant_numbers(ctxt) else 0.0) - ov["tfidf_cosine"] + used_pen
            qa_picks.append((qa_score, rec))
        elif any(k in low for k in _COND_KEYWORDS) or c_role == "experiment":
            cond_score = 1.0 + (0.3 if c_role == role else 0.0) - ov["tfidf_cosine"] + used_pen
            cond_picks.append((cond_score, rec))
        else:
            bg_score = (0.25 if c_role == role else 0.1) + min(ov["tfidf_cosine"], 0.25) - ov["jaccard"] + used_pen
            bg_picks.append((bg_score, rec))

    cond_picks.sort(key=lambda x: -x[0])
    qa_picks.sort(key=lambda x: -x[0])
    bg_picks.sort(key=lambda x: -x[0])

    cond_item = cond_picks[0][1] if cond_picks else (bg_picks[0][1] if bg_picks else None)
    qa_item = qa_picks[0][1] if qa_picks else None
    if qa_item and cond_item and qa_item["text"] == cond_item["text"]:
        qa_item = qa_picks[1][1] if len(qa_picks) > 1 else None
    if used_note_texts is not None:
        if cond_item:
            used_note_texts.add(cond_item["norm"])
        if qa_item:
            used_note_texts.add(qa_item["norm"])

    if lang == "zh":
        prev_lbl = ROLE_LABELS.get(prev_role, ("前页", ""))[0]
        next_lbl = ROLE_LABELS.get(next_role, ("后续内容", ""))[0]
        if is_cover:
            trans = "开场先向听众点明本次汇报的核心问题脉络、时长安排及证据溯源规则。"
            focus = f"本页保持克制，一句话交代研究主题与材料范围（来源：{src_loc_zh}），提示后续页脚均保留定位。"
            qa = "听众若开场追问假设或实验协议，说明稍后会在实验设置与局限页统一展开具体条件。"
        else:
            trans = f"承接上一页「{prev_lbl}」，第 {page_num}/{total_pages} 页转向阐明当前环节在论证链中的作用。"
            if visual_type == "schematic":
                focus = f"口头强调 {ref_zh} 为结构示意图，仅说明设计思路，切勿误读为实测数据；随后引出「{next_lbl}」。"
            elif role == "limitation":
                focus = f"坦诚界定样本、假设与泛化边界，增强主结论可信度，并衔接「{next_lbl}」。"
            elif role == "conclusion":
                focus = f"回扣开篇问题，收束核心贡献与证据边界，提示所有判断均可在 {src_loc_zh} 复核。"
            else:
                focus = f"先引导视线看 {ref_zh} 的关键趋势或对照条件，再解释机制与取舍，切忌逐字读屏；讲完过渡至「{next_lbl}」。"
            if cond_item:
                c_short, _ = truncate_smart(cond_item["text"], 85)
                p_tag = f"（第 {cond_item['page']} 页）" if cond_item.get("page") else ""
                focus += f" 补充条件/细节{p_tag}：{c_short}"
            if qa_item:
                q_short, _ = truncate_smart(qa_item["text"], 85)
                p_tag = f"（第 {qa_item['page']} 页）" if qa_item.get("page") else ""
                qa = f"预判追问证据{p_tag}：{q_short}"
            elif role in ("result", "comparison"):
                qa = f"若被问及指标波动或基线公平性，请引回 {src_loc_zh} 核对协议条件，并如实说明未报告测试。"
            else:
                qa = f"若需核实背景定义或设计取舍，请指引查阅 {src_loc_zh} 及配套证据映射表。"
        notes = f"[过渡] {trans}\n[讲解重点] {focus}\n[预判 Q&A] {qa}"
    else:
        prev_lbl = ROLE_LABELS.get(prev_role, ("prior slide", "prior slide"))[1]
        next_lbl = ROLE_LABELS.get(next_role, ("next section", "next section"))[1]
        if is_cover:
            trans = "Open by framing the talk agenda, allocated time, and how every claim traces back to paper sections."
            focus = f"Keep the intro concise: state the study scope ({src_loc_en}) and note footer source anchors on each slide."
            qa = "If asked early about assumptions or protocol details, point to the dedicated setup and limitations slides ahead."
        else:
            trans = f"Following {prev_lbl}, slide {page_num} of {total_pages} establishes why this step matters in the narrative."
            if visual_type == "schematic":
                focus = f"Clarify aloud that {ref_en} is a conceptual schematic rather than empirical measurements, then bridge to {next_lbl}."
            elif role == "limitation":
                focus = f"State scope boundaries and assumptions candidly to calibrate claims before {next_lbl}."
            elif role == "conclusion":
                focus = f"Tie the core takeaway back to the opening question and direct reviewers to {src_loc_en} for verification."
            else:
                focus = f"Guide attention to {ref_en} to interpret mechanisms and trade-offs rather than reading bullets verbatim; bridge into {next_lbl}."
            if cond_item:
                c_short, _ = truncate_smart(cond_item["text"], 130)
                p_tag = f" (p. {cond_item['page']})" if cond_item.get("page") else ""
                focus += f" Unshown context{p_tag}: {c_short}"
            if qa_item:
                q_short, _ = truncate_smart(qa_item["text"], 130)
                p_tag = f" (p. {qa_item['page']})" if qa_item.get("page") else ""
                qa = f"Evidence for likely follow-ups{p_tag}: {q_short}"
            elif role in ("result", "comparison"):
                qa = f"Expect questions on variance or baseline fairness; cite {src_loc_en} for protocol conditions and flag unreported tests."
            else:
                qa = f"Use {src_loc_en} and the companion evidence map to address definitions or trade-off queries."
        notes = f"[Transition] {trans}\n[Speaker Focus] {focus}\n[Anticipated Q&A] {qa}"

    metrics = compute_overlap_metrics(slide_text, notes, idf_map=idf_map)
    return notes, metrics


def _attach_visual_to_slide(sl: dict[str, Any], visual: dict[str, Any], images: list[dict[str, Any]], lang: str, anchors: list[dict[str, Any]]) -> None:
    ref_id = visual["id"]
    ref_disp = format_ref_display(ref_id, lang)
    vtype = visual.get("visual_type", "")
    img_path = _find_matching_image(ref_id, images)
    visual_role = (
        "schematic_not_experimental_data" if vtype == "schematic"
        else ("quantitative_table" if vtype == "table" else "experimental_evidence")
    )
    sl["visual"] = {
        "ref_id": ref_id,
        "display_label": ref_disp or visual.get("display_label", ref_id),
        "visual_type": vtype,
        "visual_role": visual_role,
        "caption": (visual.get("caption") or "")[:180],
        "page": visual.get("page"),
        "section": visual.get("section", ""),
        "image_path": img_path,
        "warning": (
            ("示意图：仅展示方法/结构逻辑，非实验测量数据" if lang == "zh" else "Schematic: conceptual illustration only, NOT experimental data")
            if vtype == "schematic" else ""
        ),
    }
    ev = sl["evidence_refs"][0]
    ev["fig_or_table_id"] = ref_id
    ev["fig_display"] = ref_disp
    ev["visual_type"] = vtype or ev.get("visual_type", "text_section")
    if visual.get("page"):
        ev["page"] = visual["page"]
    if visual.get("section"):
        ev["section"] = visual["section"]
    if visual.get("source_file"):
        ev["source_file"] = visual["source_file"]
    if visual.get("caption"):
        ev["quote_anchor"] = visual["caption"][:160]
    blob = sl["title"] + "\n" + "\n".join(sl.get("bullets", [])) + "\n" + (visual.get("caption") or "")
    ev["numbers"] = _match_anchors_for_text(blob, anchors, limit=12)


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
    paper_title = paper.get("title") or "Academic Presentation"
    sections: list[dict[str, Any]] = paper.get("sections", [])
    fig_tabs: list[dict[str, Any]] = paper.get("figures_tables", [])
    raw_tables: list[dict[str, Any]] = paper.get("tables", [])
    anchors: list[dict[str, Any]] = paper.get("number_anchors", [])
    limitations: list[dict[str, Any]] = paper.get("limitations", [])
    images: list[dict[str, Any]] = digest.get("images", [])
    primary_source = next((sf for sf in digest.get("source_files", []) if sf.lower().endswith((".pdf", ".md", ".txt", ".tex"))), (digest.get("source_files") or ["paper"])[0])

    # 全文候选句池与 IDF（供 BM25+MMR 选句与 TF-IDF 备注互补）
    pool = _collect_sentence_pool(sections)
    idf_map = build_idf_map([c["text"] for c in pool]) if pool else {}
    global_used_keys: set[str] = set()
    used_table_indices: set[int] = set()

    def make_draft_slide(
        role: str,
        fallback_title: str,
        chosen_claims: list[dict[str, Any]],
        extra_claims: list[dict[str, Any]],
        src_sec_fallback: dict[str, Any] | None = None,
        prefer_table: bool = False,
    ) -> dict[str, Any]:
        # 记录已上屏句键供后续页面降权去重
        for cl in chosen_claims:
            global_used_keys.add(re.sub(r"\W+", "", cl["text"].lower())[:42])
        top_claim = next((c for c in chosen_claims if c.get("_is_top_claim")), None)
        if top_claim is None and chosen_claims:
            top_claim = (
                max(chosen_claims, key=lambda c: len(c.get("numbers", [])))
                if role in ("result", "comparison", "experiment")
                else chosen_claims[0]
            )
        title_src = top_claim["text"] if top_claim else ""
        title, title_trunc = _make_action_title(role, title_src, fallback_title, lang)

        slide_table = None
        if prefer_table and raw_tables:
            for tidx, rt in enumerate(raw_tables):
                if tidx not in used_table_indices:
                    slide_table = _format_table_for_slide(rt)
                    used_table_indices.add(tidx)
                    break

        max_len = 46 if lang == "zh" else 108
        bullets: list[str] = []
        raw_texts = [c["text"] for c in chosen_claims]
        limit_b = 3 if slide_table else 4
        for txt in raw_texts[:limit_b]:
            short, _ = truncate_smart(txt, max_len)
            bullets.append(short)
        if not bullets:
            bullets = [("待补充：请结合原文该节核对要点（当前自动提取文本不足）。" if lang == "zh" else "Review source section to refine key points (limited extracted text).")]

        anchor_cl = top_claim or (chosen_claims[0] if chosen_claims else None)
        sec_name = (anchor_cl["section"] if anchor_cl else "") or (src_sec_fallback["title"] if src_sec_fallback else ("Overview" if lang == "en" else "全文"))
        src_file = (anchor_cl["source_file"] if anchor_cl else "") or (src_sec_fallback.get("source_file") if src_sec_fallback else "") or primary_source
        src_page = (anchor_cl["page"] if anchor_cl else None) or (src_sec_fallback.get("start_page") if src_sec_fallback else 1)

        table_blob = (" ".join(slide_table["headers"]) + " " + " ".join(c for r in slide_table["rows"] for c in r)) if slide_table else ""
        matched_nums = _match_anchors_for_text(title + "\n" + "\n".join(bullets) + "\n" + table_blob, anchors, limit=12)
        quote_anchor = (anchor_cl["text"][:160] if anchor_cl else "")

        sl_obj: dict[str, Any] = {
            "role": role,
            "role_label": ROLE_LABELS[role][0 if lang == "zh" else 1],
            "title": title,
            "title_truncated": title_trunc,
            "bullets": bullets,
            "visual": None,
            "evidence_refs": [{
                "source_file": src_file,
                "page": src_page,
                "section": sec_name,
                "fig_or_table_id": "",
                "fig_display": "",
                "visual_type": "text_section",
                "quote_anchor": quote_anchor,
                "numbers": matched_nums,
            }],
            "_raw_claim_blob": " ".join(raw_texts),
            "_extra_cands": extra_claims,
        }
        if slide_table:
            sl_obj["table_data"] = slide_table
        return sl_obj

    def by_roles(roles: tuple[str, ...]) -> list[dict[str, Any]]:
        return [s for s in sections if s.get("role") in roles]

    prob_secs, meth_secs = by_roles(("problem", "abstract")), by_roles(("method",))
    exp_secs, res_secs = by_roles(("experiment",)), by_roles(("result",))
    cmp_secs, lim_secs, con_secs = by_roles(("comparison",)), by_roles(("limitation",)), by_roles(("conclusion",))

    # 1. Cover 封面页
    cover_title, cover_trunc = truncate_smart(paper_title, 56 if lang == "zh" else 88)
    audience = constraints.get("audience") or ("领域同行与评审" if lang == "zh" else "Academic Reviewers & Peers")
    meta_parts = ([str(paper["year"])] if paper.get("year") else []) + [f"{'受众' if lang == 'zh' else 'Audience'}: {audience}"]
    if constraints.get("duration_min"):
        meta_parts.append(f"{constraints['duration_min']} min")
    draft_slides: list[dict[str, Any]] = [{
        "role": "cover",
        "role_label": ROLE_LABELS["cover"][0 if lang == "zh" else 1],
        "title": cover_title,
        "title_truncated": cover_trunc,
        "subtitle": str(paper.get("authors") or ""),
        "meta_line": "  |  ".join(meta_parts),
        "bullets": [],
        "visual": None,
        "evidence_refs": [{
            "source_file": primary_source, "page": 1, "section": "Title / Cover",
            "fig_or_table_id": "", "fig_display": "", "visual_type": "metadata",
            "quote_anchor": paper_title[:140], "numbers": [],
        }],
        "_raw_claim_blob": "",
        "_extra_cands": pool,
    }]

    body_budget = max_slides - 1
    if body_budget <= 3:
        # 极紧预算 (max_slides <= 4)
        c_p, e_p = select_claims_bm25_mmr(pool, "problem", paper_title, 4, prefer_numbers=False, used_keys=global_used_keys, allowed_roles=("problem", "abstract", "method"))
        draft_slides.append(make_draft_slide("problem", "研究问题与核心方案" if lang == "zh" else "Research Problem & Approach", c_p, e_p, (prob_secs or meth_secs or sections or [None])[0]))
        c_r, e_r = select_claims_bm25_mmr(pool, "result", paper_title, 4, prefer_numbers=True, used_keys=global_used_keys, allowed_roles=("result", "comparison", "experiment"))
        draft_slides.append(make_draft_slide("result", "关键实验证据" if lang == "zh" else "Key Quantitative Evidence", c_r, e_r, (res_secs or cmp_secs or sections or [None])[0], prefer_table=bool(raw_tables)))
        if body_budget >= 3:
            c_c, e_c = select_claims_bm25_mmr(pool, "conclusion", paper_title, 4, prefer_numbers=True, used_keys=global_used_keys, allowed_roles=("conclusion", "limitation"))
            draft_slides.append(make_draft_slide("conclusion", "结论与适用边界" if lang == "zh" else "Conclusions & Limitations", c_c, e_c, (con_secs or lim_secs or sections or [None])[0]))
    else:
        # 常规预算：核心骨架 5 页（problem/method/result/limitation/conclusion），多余槽位用于 experiment/DP 分页结果/comparison/qa
        extra_slots = max(0, body_budget - 5)

        c_p, e_p = select_claims_bm25_mmr(pool, "problem", paper_title, 4, prefer_numbers=False, used_keys=global_used_keys, allowed_roles=("problem", "abstract"))
        draft_slides.append(make_draft_slide("problem", "研究动机与核心缺口" if lang == "zh" else "Problem & Research Gap", c_p, e_p, (prob_secs or sections or [None])[0]))

        c_m, e_m = select_claims_bm25_mmr(pool, "method", paper_title, 4, prefer_numbers=False, used_keys=global_used_keys, allowed_roles=("method",))
        draft_slides.append(make_draft_slide("method", "核心方法与整体架构" if lang == "zh" else "Proposed Method & Architecture", c_m, e_m, (meth_secs or sections or [None])[0]))

        if extra_slots > 0 and exp_secs:
            c_e, e_e = select_claims_bm25_mmr(pool, "experiment", paper_title, 4, prefer_numbers=True, used_keys=global_used_keys, allowed_roles=("experiment",))
            draft_slides.append(make_draft_slide("experiment", "实验协议与评价基准" if lang == "zh" else "Experimental Setup & Metrics", c_e, e_e, exp_secs[0]))
            extra_slots -= 1

        # 统计可分配给 result/comparison 的实验图表数，配合 DP 均匀分页
        exp_vis_cnt = sum(1 for f in fig_tabs if f.get("visual_type") in ("experimental", "table", "figure_unspecified") and not f.get("uncaptioned"))
        res_pool = [c for c in pool if c["role"] in ("result", "comparison")] or pool
        max_res_pages = 1 + min(extra_slots, max(0, max(exp_vis_cnt, math.ceil(len(res_pool) / 4)) - 1))
        if extra_slots > 0 and raw_tables and max_res_pages < 2:
            max_res_pages = 2
        max_res_pages = min(max_res_pages, 1 + extra_slots)
        extra_slots -= (max_res_pages - 1)

        # 用 BM25+MMR 选出高分结果/对比句，再由 DP 均匀分页划分到各结果页
        picked_res, extra_res = select_claims_bm25_mmr(
            pool, "result", paper_title, max(4, min(max_res_pages * 4, len(res_pool))),
            prefer_numbers=True, used_keys=global_used_keys, allowed_roles=("result", "comparison"),
        )
        loads = [float(max(14, len(c["text"]))) for c in picked_res]
        spans = dp_paginate_items(loads, max_pages=max_res_pages, page_capacity=max(sum(loads) / max(max_res_pages, 1) * 1.25, 180.0))
        if not spans:
            spans = [(0, len(picked_res))]
        # 若 DP 实际使用的页数少于预留，退还多余预算给后续附录页
        if len(spans) < max_res_pages:
            extra_slots += (max_res_pages - len(spans))
        for pi, (st, ed) in enumerate(spans):
            chunk = picked_res[st:ed]
            r_role = "result" if pi == 0 else "comparison"
            fb = ("核心实验结果" if pi == 0 else "对比与消融分析") if lang == "zh" else ("Main Quantitative Result" if pi == 0 else "Comparison & Ablation")
            src_fb = (res_secs if pi == 0 and res_secs else (cmp_secs or res_secs or sections or [None]))[0]
            draft_slides.append(make_draft_slide(r_role, fb, chunk, extra_res, src_fb, prefer_table=bool(raw_tables and (pi == len(spans) - 1 or len(raw_tables) > 1))))

        # 局限页（优先使用 extract_paper 识别的真实局限句）
        lim_cands = [
            {
                "text": _clean_sentence(x["text"]),
                "tokens": tokenize_academic(x["text"]),
                "tok_set": set(tokenize_academic(x["text"])),
                "page": x.get("page", 1),
                "section": x.get("section", "Limitations"),
                "role": "limitation",
                "source_file": x.get("source_file", primary_source),
                "numbers": x.get("numbers", []),
            }
            for x in limitations if len(_clean_sentence(x["text"])) >= 10
        ]
        if lim_cands:
            c_l, e_l = select_claims_bm25_mmr(lim_cands, "limitation", paper_title, 4, prefer_numbers=False, used_keys=set(), allowed_roles=("limitation",))
            e_l = e_l + [c for c in pool if c["role"] == "limitation"]
        else:
            c_l, e_l = select_claims_bm25_mmr(pool, "limitation", paper_title, 4, prefer_numbers=False, used_keys=global_used_keys, allowed_roles=("limitation",))
        if not c_l:
            c_l = [{
                "text": "原文未显式列出独立局限小节；汇报时需提醒当前结论仅受限于已报告实验设置与数据集范围。" if lang == "zh" else "No standalone limitations section detected; conclusions remain bounded by the reported protocol.",
                "page": sections[-1]["start_page"] if sections else 1,
                "section": sections[-1]["title"] if sections else "Scope",
                "role": "limitation", "source_file": primary_source, "numbers": [],
            }]
        draft_slides.append(make_draft_slide("limitation", "研究局限与适用边界" if lang == "zh" else "Limitations & Scope Boundaries", c_l, e_l, (lim_secs or sections or [None])[-1]))

        # 结论页
        c_con, e_con = select_claims_bm25_mmr(pool, "conclusion", paper_title, 4, prefer_numbers=True, used_keys=set(), allowed_roles=("conclusion",))
        draft_slides.append(make_draft_slide("conclusion", "核心结论与研究贡献" if lang == "zh" else "Key Takeaways & Contributions", c_con, e_con, (con_secs or sections or [None])[-1]))

        # 可选 Q&A 附录页
        if extra_slots > 0 and (any(f.get("kind") == "eq" for f in fig_tabs) or len(fig_tabs) > 1):
            qa_items = [
                {
                    "text": f"{format_ref_display(f['id'], lang)}: {f.get('caption') or f.get('section', '')}",
                    "page": f.get("page") or 1, "section": f.get("section", "Appendix"),
                    "role": "qa", "source_file": f.get("source_file", primary_source), "numbers": f.get("numbers", []),
                }
                for f in fig_tabs if not f.get("uncaptioned")
            ][:4]
            if qa_items:
                draft_slides.append(make_draft_slide("qa", "备选 Q&A 证据与索引" if lang == "zh" else "Backup Evidence & Index for Q&A", qa_items, pool, sections[-1] if sections else None))

    # 严格截断至 max_slides（保留封面与末页结论）
    if len(draft_slides) > max_slides:
        draft_slides = draft_slides[:max_slides - 2] + draft_slides[-2:]

    # 跨模态图文精确最大权二分匹配（彻底隔离 schematic vs experimental/table）
    matched_vis = match_visuals_hungarian(draft_slides, fig_tabs, images)
    for idx, vis in matched_vis.items():
        _attach_visual_to_slide(draft_slides[idx], vis, images, lang, anchors)

    # 后处理：KPI 数值卡片与方法阶段流程卡片（仅在无视觉图/表冲突时挂载）
    for sl in draft_slides:
        role = sl["role"]
        has_vis = bool(sl.get("visual"))
        has_tbl = bool(sl.get("table_data"))
        matched_nums = sl["evidence_refs"][0].get("numbers", [])
        if role in ("result", "comparison", "conclusion") and not has_tbl:
            kpis = _build_kpi_cards(matched_nums, anchors, lang, max_cards=(3 if has_vis else 4))
            if kpis:
                sl["kpi_cards"] = kpis
        if role == "method" and not has_vis:
            psteps = _build_pipeline_steps(sl.get("bullets", []), lang, max_steps=4)
            if psteps:
                sl["pipeline_steps"] = psteps

    # 为每页生成 TF-IDF 差异化互补演讲备注（跨页去重避免 Q&A 复读同一句）
    total = len(draft_slides)
    used_note_texts: set[str] = set()
    final_slides: list[dict[str, Any]] = []
    for idx, sl in enumerate(draft_slides, 1):
        prev_role = draft_slides[idx - 2]["role"] if idx > 1 else ""
        next_role = draft_slides[idx]["role"] if idx < total else "qa"
        tbl = sl.get("table_data")
        tbl_txt = (" " + " ".join(tbl["headers"]) + " " + " ".join(c for r in tbl["rows"] for c in r)) if tbl else ""
        slide_text = sl["title"] + "\n" + "\n".join(sl.get("bullets", [])) + tbl_txt
        ev0 = sl["evidence_refs"][0]
        vspec = sl.get("visual") or {}
        popped_cands = sl.pop("_extra_cands", [])
        seen_ct = {c["text"] for c in popped_cands}
        extra_cands = popped_cands + [c for c in pool if c["text"] not in seen_ct]
        sl.pop("_raw_claim_blob", None)
        notes, overlap = build_complementary_notes(
            role=sl["role"], lang=lang, page_num=idx, total_pages=total,
            prev_role=prev_role, next_role=next_role, slide_text=slide_text,
            ref_display=vspec.get("display_label", ""), section_name=ev0.get("section", ""),
            source_page=ev0.get("page"), candidate_sentences=extra_cands,
            visual_type=vspec.get("visual_type", ""), idf_map=idf_map,
            is_cover=(sl["role"] == "cover"),
            used_note_texts=used_note_texts,
        )
        sl["slide_number"] = idx
        sl["speaker_notes"] = notes
        sl["notes_overlap_check"] = overlap
        final_slides.append(sl)

    schematic_misuse = [
        s["slide_number"] for s in final_slides
        if s["role"] in ("result", "comparison") and (s.get("visual") or {}).get("visual_type") == "schematic"
    ]
    return {
        "schema_version": "3.0",
        "generated_at": utc_now_iso(),
        "case_id": digest.get("case_id", "unknown_case"),
        "paper_title": paper_title,
        "language": lang,
        "audience": audience,
        "duration_min": constraints.get("duration_min"),
        "max_slides": max_slides,
        "planned_slide_count": len(final_slides),
        "template_path": digest["templates"][0]["path"] if digest.get("templates") else "",
        "narrative_arc": [s["role"] for s in final_slides],
        "schematic_misuse_slides": schematic_misuse,
        "algorithms": ["bm25+textrank+mmr(0.7)", "hungarian_bipartite_matching", "dp_pagination", "tfidf_notes_complement"],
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
        c = extract_case_constraints(read_json_safe(Path(args.case_json)))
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
