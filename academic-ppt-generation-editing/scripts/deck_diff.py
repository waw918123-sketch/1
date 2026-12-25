#!/usr/bin/env python3
"""逐页结构化差异报告与语义级科学漂移检测引擎（v3）。

核心算法升级：
1. 双阶段页级对齐：优先稳定 slide_id（兼容字节哈希硬审计），失配页自动启用
   「规范化内容指纹 + 64-bit SimHash + token/bigram Jaccard + 匈牙利最大权二分匹配」，
   在同时重排 + 增删 + 局部改写时仍精准判定 untouched / moved / modified / added / deleted；
2. 页内行/句级 LCS 最小编辑脚本（Shortest Edit Script），定位真实改动并配对替换句；
3. 语义级科学数字与限定词漂移检测：精准捕获取整（87.3%→87%）、数量级/小数位偏移（0.05→0.5）、
   单位尺度篡改（μM→mM，自动放行 1000 μM→1 mM 等价换算）、符号翻转、p 值阈值放宽（p<0.01→p<0.05）
   与限定词删除，零误报；
4. 集成全册跨页术语一致性矩阵（advisory）。
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from deck_io import (
    atomic_write_json,
    atomic_write_text,
    extract_qualifiers,
    normalize_token_key,
    parse_pptx,
    safe_read_json,
    scan_terminology_consistency,
    sha256_bytes,
    utc_now_iso,
)

# 物理单位量纲与 SI 缩放系数（大小写敏感：区分 mM 与 M、MB 与 Mb）
_UNIT_NORM_SCALE: dict[str, tuple[str, float, str]] = {
    "nm": ("length", 1e-9, "nm"),
    "μm": ("length", 1e-6, "μm"), "um": ("length", 1e-6, "μm"),
    "mm": ("length", 1e-3, "mm"), "cm": ("length", 1e-2, "cm"),
    "m": ("length", 1.0, "m"), "km": ("length", 1e3, "km"),
    "ng": ("mass", 1e-9, "ng"),
    "μg": ("mass", 1e-6, "μg"), "ug": ("mass", 1e-6, "μg"),
    "mg": ("mass", 1e-3, "mg"), "g": ("mass", 1.0, "g"), "kg": ("mass", 1e3, "kg"),
    "ns": ("time", 1e-9, "ns"),
    "μs": ("time", 1e-6, "μs"), "us": ("time", 1e-6, "μs"),
    "ms": ("time", 1e-3, "ms"), "s": ("time", 1.0, "s"),
    "min": ("time", 60.0, "min"), "h": ("time", 3600.0, "h"),
    "fM": ("conc", 1e-15, "fM"), "pM": ("conc", 1e-12, "pM"), "nM": ("conc", 1e-9, "nM"),
    "μM": ("conc", 1e-6, "μM"), "uM": ("conc", 1e-6, "μM"),
    "mM": ("conc", 1e-3, "mM"), "M": ("conc", 1.0, "M"),
    "μmol": ("amount", 1e-6, "μmol"), "umol": ("amount", 1e-6, "μmol"),
    "mmol": ("amount", 1e-3, "mmol"), "mol": ("amount", 1.0, "mol"),
    "μL": ("vol", 1e-6, "μL"), "uL": ("vol", 1e-6, "μL"),
    "mL": ("vol", 1e-3, "mL"), "L": ("vol", 1.0, "L"),
    "μg/mL": ("mass_conc", 1e-3, "μg/mL"), "ug/mL": ("mass_conc", 1e-3, "μg/mL"),
    "mg/mL": ("mass_conc", 1.0, "mg/mL"),
    "Hz": ("freq", 1.0, "Hz"), "kHz": ("freq", 1e3, "kHz"),
    "MHz": ("freq", 1e6, "MHz"), "GHz": ("freq", 1e9, "GHz"),
    "mW": ("power", 1e-3, "mW"), "W": ("power", 1.0, "W"), "kW": ("power", 1e3, "kW"),
    "mV": ("volt", 1e-3, "mV"), "V": ("volt", 1.0, "V"),
    "mA": ("curr", 1e-3, "mA"), "A": ("curr", 1.0, "A"),
    "eV": ("energy", 1.0, "eV"), "keV": ("energy", 1e3, "keV"),
    "MeV": ("energy", 1e6, "MeV"), "GeV": ("energy", 1e9, "GeV"),
    "KB": ("data", 1e3, "KB"), "MB": ("data", 1e6, "MB"),
    "GB": ("data", 1e9, "GB"), "TB": ("data", 1e12, "TB"),
    "Pa": ("press", 1.0, "Pa"), "kPa": ("press", 1e3, "kPa"), "MPa": ("press", 1e6, "MPa"),
    "°C": ("temp", 1.0, "°C"), "℃": ("temp", 1.0, "°C"), "K": ("temp_k", 1.0, "K"),
    "%": ("pct", 1.0, "%"), "‰": ("permille", 1.0, "‰"),
}

_SUP_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺", "0123456789-+")
_PVAL_RE = re.compile(r"^(p|q|FDR|α)([<>≤≥=])(\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)$", re.IGNORECASE)
_SCI_POW_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?)[×x*]10(?:\^([+-]?\d+)|([⁻⁺]?[⁰¹²³⁴⁵⁶⁷⁸⁹]+))(.*)$")
_NUM_CORE_RE = re.compile(r"^([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)(.*)$")
_TOKEN_RE = re.compile(r"[A-Za-z0-9_.\-%μ°]+|[\u4e00-\u9fff]{2}")
_SENT_SPLIT_RE = re.compile(r"(?<=[。！？；;])\s*|\n+")
HARD_DRIFT_KINDS = frozenset({
    "rounding",
    "magnitude_shift",
    "unit_scale_shift",
    "sign_flip",
    "pvalue_threshold_shift",
    "qualifier_dropped",
})


def _parse_numeric_token(tok: str) -> dict[str, Any] | None:
    clean = re.sub(r"\s+", "", tok)
    pm = _PVAL_RE.match(clean)
    if pm:
        return {
            "raw": tok, "kind": "pvalue", "stat": pm.group(1).lower(),
            "op": pm.group(2), "value": float(pm.group(3)),
            "decimals": len(pm.group(3).split(".")[1]) if "." in pm.group(3) else 0,
            "dim": "pvalue", "scale": 1.0, "unit": pm.group(1).lower(),
        }
    sm = _SCI_POW_RE.match(clean)
    if sm:
        exp_s = sm.group(2) if sm.group(2) is not None else sm.group(3).translate(_SUP_MAP)
        val = float(sm.group(1)) * (10.0 ** int(exp_s))
        u_raw = sm.group(4)
        dim, scale, u_norm = _UNIT_NORM_SCALE.get(u_raw, (u_raw, 1.0, u_raw))
        return {
            "raw": tok, "kind": "value", "value": val,
            "decimals": len(sm.group(1).split(".")[1]) if "." in sm.group(1) else 0,
            "explicit_sign": sm.group(1)[0] in "+-",
            "dim": dim, "scale": scale, "unit": u_norm,
        }
    nm = _NUM_CORE_RE.match(clean)
    if not nm:
        return None
    num_s, u_raw = nm.group(1), nm.group(2)
    # 排除 ±误差后缀中的纯符号，只比较主数值与主单位
    u_raw = re.sub(r"^±\d+(?:\.\d+)?", "", u_raw)
    try:
        val = float(num_s)
    except ValueError:
        return None
    dim, scale, u_norm = _UNIT_NORM_SCALE.get(u_raw, (u_raw, 1.0, u_raw))
    dec = len(num_s.split(".")[1]) if "." in num_s and "e" not in num_s.lower() else 0
    return {
        "raw": tok, "kind": "value", "value": val, "decimals": dec,
        "explicit_sign": num_s[0] in "+-", "dim": dim, "scale": scale, "unit": u_norm,
    }


def _classify_token_pair(b: dict[str, Any], a: dict[str, Any]) -> tuple[str | None, float]:
    """判定一对 (before, after) 科学数值 token 是否构成语义漂移，返回 (kind, score)。score 越高匹配越确定。"""
    if b["kind"] == "pvalue" and a["kind"] == "pvalue" and b["stat"] == a["stat"]:
        if b["op"] == a["op"] and b["value"] == a["value"]:
            return None, 0.0
        return "pvalue_threshold_shift", 10.0

    if b["kind"] != "value" or a["kind"] != "value":
        return None, 0.0

    bv, av = b["value"], a["value"]
    same_unit = b["unit"] == a["unit"]
    same_dim = b["dim"] == a["dim"] and bool(b["dim"])

    # 单位尺度篡改（含跨量纲突变）：若物理值等价（如 1000 μM == 1 mM）则诚实放行
    if not same_unit:
        if same_dim:
            b_si, a_si = bv * b["scale"], av * a["scale"]
            if b_si != 0 and abs(b_si - a_si) / abs(b_si) <= 0.01:
                return None, 0.0
            if bv != 0 and av != 0 and abs(abs(bv) - abs(av)) / max(abs(bv), abs(av)) <= 0.15:
                return "unit_scale_shift", 9.5
            # 同量纲但数值比例也变了（如 10 μM -> 5 mM）
            return "unit_scale_shift", 8.0
        # 若数字完全相同但非空单位突变（如 μM -> mL / % -> ms）
        if b["unit"] and a["unit"] and abs(bv - av) <= 1e-9:
            return "unit_scale_shift", 7.5
        return None, 0.0

    # 同单位：符号翻转
    if bv * av < 0:
        ratio = max(abs(bv), abs(av)) / max(min(abs(bv), abs(av)), 1e-12)
        if ratio <= 1.25:
            return "sign_flip", 9.5
        return "sign_flip", 7.0

    # 同单位同符号：零变化放行
    if abs(bv - av) <= 1e-12:
        return None, 0.0

    # 数量级 / 小数点漂移（优先于取整判定，防止 0.05 -> 0.5 被误归类为四舍五入！）
    if abs(bv) > 0 and abs(av) > 0:
        ratio = max(abs(bv), abs(av)) / min(abs(bv), abs(av))
        if ratio >= 2.0:
            is_pow10 = any(abs(ratio - p) / p <= 0.05 for p in (10.0, 100.0, 1000.0))
            return "magnitude_shift", 9.2 if is_pow10 else 6.0

    # 疑似取整（小数位数减少且差值落入四舍五入容忍区间）
    if b["decimals"] > a["decimals"] and abs(bv - av) <= max(0.5 if abs(bv) >= 1.0 else 0.05, abs(bv) * 0.05):
        return "rounding", 9.0

    return None, 0.0


def _detect_numeric_changes(
    before_tokens: list[str],
    after_tokens: list[str],
    before_text: str = "",
    after_text: str = "",
) -> dict[str, Any]:
    cb = Counter(before_tokens)
    ca = Counter(after_tokens)
    removed = sorted((cb - ca).elements())
    added = sorted((ca - cb).elements())

    parsed_r = [_parse_numeric_token(t) for t in removed]
    parsed_a = [_parse_numeric_token(t) for t in added]

    # 按匹配置信度从高到低贪心一对一配对，避免一个 removed 同时误配多个 added
    cand_pairs: list[tuple[float, int, int, str]] = []
    for ri, pb in enumerate(parsed_r):
        if pb is None:
            continue
        for ai, pa in enumerate(parsed_a):
            if pa is None:
                continue
            kind, score = _classify_token_pair(pb, pa)
            if kind is not None:
                cand_pairs.append((score, ri, ai, kind))
    cand_pairs.sort(key=lambda x: x[0], reverse=True)

    used_r: set[int] = set()
    used_a: set[int] = set()
    drifts: list[dict[str, str]] = []
    suspected_rounding: list[dict[str, str]] = []
    for _, ri, ai, kind in cand_pairs:
        if ri in used_r or ai in used_a:
            continue
        used_r.add(ri)
        used_a.add(ai)
        ev = {"kind": kind, "before": removed[ri], "after": added[ai]}
        drifts.append(ev)
        if kind == "rounding":
            suspected_rounding.append({"before": removed[ri], "after": added[ai]})

    # 限定词被删检测（仅比较真实正文+备注文本且文本有改动时触发）
    qualifier_dropped: list[str] = []
    if before_text and after_text and before_text != after_text:
        qb = Counter(normalize_token_key(q) for q in extract_qualifiers(before_text))
        qa = Counter(normalize_token_key(q) for q in extract_qualifiers(after_text))
        raw_map: dict[str, str] = {}
        for q in extract_qualifiers(before_text):
            raw_map.setdefault(normalize_token_key(q), q)
        for key in sorted((qb - qa).elements()):
            # 排除同一限定词仅仅换了单复数/缩写写法（如 approx. vs approximate）
            if key.startswith("approx") and any(k.startswith("approx") for k in qa):
                continue
            if key.startswith("signific") and any(k.startswith("signific") for k in qa):
                continue
            q_raw = raw_map.get(key, key)
            qualifier_dropped.append(q_raw)
            drifts.append({"kind": "qualifier_dropped", "before": q_raw, "after": ""})

    return {
        "removed": removed,
        "added": added,
        "suspected_rounding": suspected_rounding,
        "drifts": drifts,
        "qualifier_dropped": qualifier_dropped,
        "changed": bool(removed or added or qualifier_dropped),
    }


def _split_diff_units(text: str) -> list[str]:
    units: list[str] = []
    for part in _SENT_SPLIT_RE.split(text or ""):
        p = part.strip()
        if p:
            units.append(p)
    return units


def lcs_edit_script(before_units: list[str], after_units: list[str]) -> dict[str, Any]:
    """行/句级 LCS 最小编辑脚本（Shortest Edit Script）。大输入自动回退 SequenceMatcher。"""
    n, m = len(before_units), len(after_units)
    ops: list[dict[str, Any]] = []
    if n * m <= 250000:
        dp = [[0] * (m + 1) for _ in range(n + 1)]
        for i in range(n - 1, -1, -1):
            bi = before_units[i]
            row = dp[i]
            nxt = dp[i + 1]
            for j in range(m - 1, -1, -1):
                if bi == after_units[j]:
                    row[j] = 1 + nxt[j + 1]
                else:
                    row[j] = nxt[j] if nxt[j] >= row[j + 1] else row[j + 1]
        i = j = 0
        while i < n or j < m:
            if i < n and j < m and before_units[i] == after_units[j]:
                ops.append({"op": "equal", "before_idx": i, "after_idx": j, "text": before_units[i]})
                i += 1
                j += 1
            elif i < n and (j == m or dp[i + 1][j] >= dp[i][j + 1]):
                ops.append({"op": "delete", "before_idx": i, "after_idx": None, "text": before_units[i]})
                i += 1
            else:
                ops.append({"op": "insert", "before_idx": None, "after_idx": j, "text": after_units[j]})
                j += 1
    else:
        sm = difflib.SequenceMatcher(a=before_units, b=after_units, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                for k in range(i2 - i1):
                    ops.append({"op": "equal", "before_idx": i1 + k, "after_idx": j1 + k, "text": before_units[i1 + k]})
            if tag in ("delete", "replace"):
                for k in range(i1, i2):
                    ops.append({"op": "delete", "before_idx": k, "after_idx": None, "text": before_units[k]})
            if tag in ("insert", "replace"):
                for k in range(j1, j2):
                    ops.append({"op": "insert", "before_idx": None, "after_idx": k, "text": after_units[k]})

    removed = [o["text"] for o in ops if o["op"] == "delete"]
    added = [o["text"] for o in ops if o["op"] == "insert"]
    replaced_pairs: list[dict[str, str]] = []
    idx = 0
    while idx < len(ops):
        dels: list[str] = []
        ins: list[str] = []
        while idx < len(ops) and ops[idx]["op"] == "delete":
            dels.append(ops[idx]["text"])
            idx += 1
        while idx < len(ops) and ops[idx]["op"] == "insert":
            ins.append(ops[idx]["text"])
            idx += 1
        if dels and ins:
            for d_t, i_t in zip(dels, ins):
                replaced_pairs.append({"before": d_t, "after": i_t})
        elif not dels and not ins:
            idx += 1
    return {
        "added": added,
        "removed": removed,
        "edit_distance": len(added) + len(removed),
        "replaced_pairs": replaced_pairs,
        "ops": ops,
    }


def _line_diff(before_text: str, after_text: str) -> dict[str, Any]:
    return lcs_edit_script(_split_diff_units(before_text), _split_diff_units(after_text))


def _content_fingerprint(slide: dict[str, Any]) -> str:
    norm = re.sub(r"\s+", " ", f"{slide.get('title', '')}\n{slide.get('text', '')}\n{slide.get('notes_text', '')}").strip().lower()
    return sha256_bytes(norm.encode("utf-8"))


def _shingle_tokens(text: str) -> set[str]:
    low = (text or "").lower()
    toks = _TOKEN_RE.findall(low)
    # 补充 CJK 逐字二元组以提升短标题/改写鲁棒性
    cjk_chars = [ch for ch in low if "\u4e00" <= ch <= "\u9fff"]
    for i in range(len(cjk_chars) - 1):
        toks.append(cjk_chars[i] + cjk_chars[i + 1])
    return set(toks)


def compute_simhash64(text: str) -> int:
    """计算 64-bit 文本 SimHash 指纹。"""
    toks = _shingle_tokens(text)
    if not toks:
        return 0
    weights = [0] * 64
    for tok in toks:
        h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest(), "big")
        for bit in range(64):
            weights[bit] += 1 if (h >> bit) & 1 else -1
    fp = 0
    for bit, w in enumerate(weights):
        if w > 0:
            fp |= 1 << bit
    return fp


def _slide_similarity(sb: dict[str, Any], sa: dict[str, Any]) -> float:
    tb = f"{sb.get('title', '')} {sb.get('title', '')} {sb.get('text', '')}"
    ta = f"{sa.get('title', '')} {sa.get('title', '')} {sa.get('text', '')}"
    toks_b, toks_a = _shingle_tokens(tb), _shingle_tokens(ta)
    if not toks_b and not toks_a:
        return 1.0 if sb.get("raw_sha256") == sa.get("raw_sha256") else 0.0
    union = len(toks_b | toks_a)
    jacc = len(toks_b & toks_a) / union if union else 0.0
    hb, ha = compute_simhash64(tb), compute_simhash64(ta)
    simhash_sim = 1.0 - (hb ^ ha).bit_count() / 64.0
    title_b = _shingle_tokens(sb.get("title", ""))
    title_a = _shingle_tokens(sa.get("title", ""))
    t_jacc = len(title_b & title_a) / len(title_b | title_a) if (title_b or title_a) else 0.0
    return 0.50 * jacc + 0.30 * simhash_sim + 0.20 * t_jacc


def _max_weight_bipartite_match(weights: list[list[float]], threshold: float) -> list[tuple[int, int, float]]:
    """匈牙利算法（最大权二分匹配），确保重排+改写+增删场景下全局最优页级对齐。"""
    nb = len(weights)
    na = len(weights[0]) if nb else 0
    if nb == 0 or na == 0:
        return []
    dim = max(nb, na)
    # 只保留达到阈值的正权重边，否则视作 0（允许不配对）
    cost = [[0.0] * (dim + 1) for _ in range(dim + 1)]
    for i in range(nb):
        for j in range(na):
            w = weights[i][j]
            cost[i + 1][j + 1] = -(w if w >= threshold else 0.0)
    u = [0.0] * (dim + 1)
    v = [0.0] * (dim + 1)
    p = [0] * (dim + 1)
    way = [0] * (dim + 1)
    for i in range(1, dim + 1):
        p[0] = i
        j0 = 0
        minv = [float("inf")] * (dim + 1)
        used = [False] * (dim + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = float("inf")
            j1 = 0
            for j in range(1, dim + 1):
                if not used[j]:
                    cur = cost[i0][j] - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(0, dim + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    matches: list[tuple[int, int, float]] = []
    for j in range(1, dim + 1):
        i = p[j]
        if 1 <= i <= nb and 1 <= j <= na:
            w = weights[i - 1][j - 1]
            if w >= threshold:
                matches.append((i - 1, j - 1, round(w, 4)))
    return matches


def align_slides(
    before_slides: list[dict[str, Any]],
    after_slides: list[dict[str, Any]],
    use_slide_id: bool = True,
    similarity_threshold: float = 0.35,
) -> list[dict[str, Any]]:
    """对前后两版幻灯片列表进行稳定对齐，返回配对元信息列表。"""
    pairs: list[dict[str, Any]] = []
    used_b: set[int] = set()
    used_a: set[int] = set()

    # 第 1 阶段：稳定 slide_id 精确对齐（保证常规编辑的字节级硬校验不失真）
    if use_slide_id:
        a_id_map = {str(s["slide_id"]): idx for idx, s in enumerate(after_slides) if s.get("slide_id") is not None}
        for bi, sb in enumerate(before_slides):
            sid = str(sb["slide_id"]) if sb.get("slide_id") is not None else ""
            if sid and sid in a_id_map:
                ai = a_id_map[sid]
                used_b.add(bi)
                used_a.add(ai)
                pairs.append({"before": sb, "after": after_slides[ai], "method": "slide_id", "similarity": 1.0})

    # 第 2 阶段：对失配页使用内容 SHA-256 指纹精确匹配（免疫 ID 重置与重排）
    rem_b = [i for i in range(len(before_slides)) if i not in used_b]
    rem_a = [i for i in range(len(after_slides)) if i not in used_a]
    if rem_b and rem_a:
        fp_a: dict[str, list[int]] = {}
        for ai in rem_a:
            fp_a.setdefault(_content_fingerprint(after_slides[ai]), []).append(ai)
        for bi in rem_b:
            fp = _content_fingerprint(before_slides[bi])
            cands = fp_a.get(fp)
            if cands:
                ai = cands.pop(0)
                used_b.add(bi)
                used_a.add(ai)
                pairs.append({"before": before_slides[bi], "after": after_slides[ai], "method": "content_fingerprint", "similarity": 1.0})

    # 第 3 阶段：剩余失配页执行 SimHash + token/bigram Jaccard 匈牙利最大权二分匹配
    rem_b = [i for i in range(len(before_slides)) if i not in used_b]
    rem_a = [i for i in range(len(after_slides)) if i not in used_a]
    if rem_b and rem_a:
        weights = [[_slide_similarity(before_slides[bi], after_slides[ai]) for ai in rem_a] for bi in rem_b]
        for rbi, rai, sim in _max_weight_bipartite_match(weights, similarity_threshold):
            bi, ai = rem_b[rbi], rem_a[rai]
            used_b.add(bi)
            used_a.add(ai)
            pairs.append({"before": before_slides[bi], "after": after_slides[ai], "method": "simhash_jaccard", "similarity": sim})

    for bi, sb in enumerate(before_slides):
        if bi not in used_b:
            pairs.append({"before": sb, "after": None, "method": "unmatched", "similarity": 0.0})
    for ai, sa in enumerate(after_slides):
        if ai not in used_a:
            pairs.append({"before": None, "after": sa, "method": "unmatched", "similarity": 0.0})

    pairs.sort(key=lambda p: (
        p["after"]["index"] if p["after"] is not None else 10**6 + p["before"]["index"],
        p["before"]["index"] if p["before"] is not None else 0,
    ))
    return pairs


def build_diff(
    before_pptx: Path,
    after_pptx: Path,
    target_slide_ids: set[str] | None = None,
    version_manifest: dict[str, Any] | None = None,
    from_version: str = "before",
    to_version: str = "after",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """生成 (slide_diff, change_log) 结构化字典。"""
    pb = parse_pptx(before_pptx)
    pa = parse_pptx(after_pptx)
    targets = set(target_slide_ids or set())

    master_changes = sorted(
        k
        for k in (set(pb["protected_hashes"]) | set(pa["protected_hashes"]))
        if pb["protected_hashes"].get(k) != pa["protected_hashes"].get(k)
    )
    master_theme_untouched = len(master_changes) == 0

    aligned = align_slides(pb["slides"], pa["slides"], use_slide_id=True)
    b_ids_kept = {str(p["before"]["slide_id"]) for p in aligned if p["before"] and p["after"]}
    order_b = [str(s["slide_id"]) for s in pb["slides"] if str(s["slide_id"]) in b_ids_kept]
    order_a = [str(s["slide_id"]) for s in pa["slides"] if str(s["slide_id"]) in b_ids_kept]
    reordered = order_b != order_a

    slide_diffs: list[dict[str, Any]] = []
    untouched_violations: list[dict[str, Any]] = []
    numeric_warnings: list[dict[str, Any]] = []
    citation_drifts: list[dict[str, Any]] = []
    modified_slides: list[str] = []

    for pair in aligned:
        sb, sa = pair["before"], pair["after"]
        method, sim = pair["method"], pair["similarity"]
        if sb is None and sa is not None:
            sid = str(sa["slide_id"])
            modified_slides.append(sid)
            slide_diffs.append({
                "slide_id": sid, "status": "added", "moved": False,
                "alignment_method": method, "alignment_similarity": sim,
                "index_before": None, "index_after": sa["index"], "title": sa["title"],
                "is_target": sid in targets or not targets,
                "xml_raw_unchanged": False, "notes_raw_unchanged": False,
                "text_diff": {"added": sa["lines"], "removed": [], "edit_distance": len(sa["lines"]), "replaced_pairs": []},
                "notes_diff": {"added": _split_diff_units(sa["notes_text"]), "removed": [], "edit_distance": len(_split_diff_units(sa["notes_text"])), "replaced_pairs": []},
                "numeric_changes": {"removed": [], "added": sa["numeric_tokens"], "suspected_rounding": [], "drifts": [], "qualifier_dropped": [], "changed": bool(sa["numeric_tokens"])},
                "citation_drift": {"removed": [], "added": sa["citations"]},
                "image_changes": [{"part": im["part"], "pixel_size": im["pixel_size"], "box_aspect": im["box_aspect"]} for im in sa["images"]],
            })
            continue
        if sa is None and sb is not None:
            sid = str(sb["slide_id"])
            modified_slides.append(sid)
            slide_diffs.append({
                "slide_id": sid, "status": "deleted", "moved": False,
                "alignment_method": method, "alignment_similarity": sim,
                "index_before": sb["index"], "index_after": None, "title": sb["title"],
                "is_target": sid in targets or not targets,
                "xml_raw_unchanged": False, "notes_raw_unchanged": False,
                "text_diff": {"added": [], "removed": sb["lines"], "edit_distance": len(sb["lines"]), "replaced_pairs": []},
                "notes_diff": {"added": [], "removed": _split_diff_units(sb["notes_text"]), "edit_distance": len(_split_diff_units(sb["notes_text"])), "replaced_pairs": []},
                "numeric_changes": {"removed": sb["numeric_tokens"], "added": [], "suspected_rounding": [], "drifts": [], "qualifier_dropped": [], "changed": bool(sb["numeric_tokens"])},
                "citation_drift": {"removed": sb["citations"], "added": []},
                "image_changes": [],
            })
            continue

        assert sb is not None and sa is not None
        sid = str(sa["slide_id"])
        xml_same = sb["raw_sha256"] == sa["raw_sha256"]
        notes_same = sb["notes_raw_sha256"] == sa["notes_raw_sha256"]
        content_same = xml_same and notes_same
        if method != "slide_id":
            content_same = _content_fingerprint(sb) == _content_fingerprint(sa)
        moved = sb["index"] != sa["index"]
        text_diff = _line_diff(sb["text"], sa["text"])
        notes_diff = _line_diff(sb["notes_text"], sa["notes_text"])

        b_full = (sb["text"] + "\n" + sb["notes_text"]).strip()
        a_full = (sa["text"] + "\n" + sa["notes_text"]).strip()
        num_chg = _detect_numeric_changes(
            sb["numeric_tokens"], sa["numeric_tokens"], before_text=b_full, after_text=a_full
        )

        cb_cit = Counter(normalize_token_key(c) for c in sb["citations"])
        ca_cit = Counter(normalize_token_key(c) for c in sa["citations"])
        cit_removed = sorted((cb_cit - ca_cit).elements())
        cit_added = sorted((ca_cit - cb_cit).elements())

        img_changed = (
            [{"before": sb["images"], "after": sa["images"]}]
            if [(i["part"], i["box_emu"]) for i in sb["images"]] != [(i["part"], i["box_emu"]) for i in sa["images"]]
            else []
        )

        if not content_same or not xml_same or not notes_same:
            status = "modified"
            modified_slides.append(sid)
        elif moved:
            status = "moved"
        else:
            status = "untouched"

        is_target = sid in targets or str(sb["slide_id"]) in targets
        if targets and (not is_target) and (not xml_same or not notes_same):
            untouched_violations.append({
                "slide_id": sid,
                "index_before": sb["index"],
                "index_after": sa["index"],
                "xml_changed": not xml_same,
                "notes_changed": not notes_same,
            })

        if num_chg["changed"]:
            numeric_warnings.append({"slide_id": sid, "index_after": sa["index"], **num_chg})
        if cit_removed or cit_added:
            citation_drifts.append({"slide_id": sid, "index_after": sa["index"], "removed": cit_removed, "added": cit_added})

        slide_diffs.append({
            "slide_id": sid, "status": status, "moved": moved,
            "alignment_method": method, "alignment_similarity": sim,
            "index_before": sb["index"], "index_after": sa["index"], "title": sa["title"],
            "is_target": is_target,
            "xml_raw_unchanged": xml_same, "notes_raw_unchanged": notes_same,
            "text_diff": {k: text_diff[k] for k in ("added", "removed", "edit_distance", "replaced_pairs")},
            "notes_diff": {k: notes_diff[k] for k in ("added", "removed", "edit_distance", "replaced_pairs")},
            "numeric_changes": num_chg,
            "citation_drift": {"removed": cit_removed, "added": cit_added},
            "image_changes": img_changed,
        })

    untouched_verified = master_theme_untouched and len(untouched_violations) == 0
    term_matrix = scan_terminology_consistency(pa)

    slide_diff: dict[str, Any] = {
        "schema_version": "2.0",
        "from_version": from_version,
        "to_version": to_version,
        "before_file": before_pptx.name,
        "after_file": after_pptx.name,
        "before_sha256": pb["file_sha256"],
        "after_sha256": pa["file_sha256"],
        "slide_count_before": pb["slide_count"],
        "slide_count_after": pa["slide_count"],
        "reordered": reordered,
        "modified_slide_ids": modified_slides,
        "target_slide_ids": sorted(targets),
        "master_theme_untouched": master_theme_untouched,
        "master_theme_changes": master_changes,
        "untouched_violations": untouched_violations,
        "untouched_verified": untouched_verified,
        "numeric_warnings": numeric_warnings,
        "citation_drifts": citation_drifts,
        "terminology_consistency": term_matrix,
        "slides": slide_diffs,
        "generated_at": utc_now_iso(),
    }

    entries = [
        {
            "version_id": v["version_id"],
            "parent_version": v.get("parent_version"),
            "action": v.get("action"),
            "reason": v.get("reason"),
            "deck_sha256": v.get("deck_sha256"),
            "slide_count": v.get("slide_count"),
            "target_slide_ids": v.get("target_slide_ids", []),
            "touched_parts_count": len(v.get("touched_parts", [])),
            "created_at": v.get("created_at"),
        }
        for v in (version_manifest.get("versions", []) if version_manifest else [])
    ]
    change_log: dict[str, Any] = {
        "schema_version": "2.0",
        "current_version": version_manifest.get("current_version") if version_manifest else to_version,
        "base_version": version_manifest.get("base_version") if version_manifest else from_version,
        "untouched_verified": untouched_verified,
        "master_theme_untouched": master_theme_untouched,
        "after_sha256": pa["file_sha256"],
        "entries": entries,
        "generated_at": utc_now_iso(),
    }
    return slide_diff, change_log


def render_diff_md(diff: dict[str, Any]) -> str:
    lines = [
        f"# 逐页差异报告（{diff['from_version']} → {diff['to_version']}）",
        "",
        f"- 页数变化：`{diff['slide_count_before']}` → `{diff['slide_count_after']}` | 页面重排：`{diff['reordered']}`",
        f"- 母版/主题未变更 (`master_theme_untouched`)：`{diff['master_theme_untouched']}` | 非目标页保护 (`untouched_verified`)：`{diff['untouched_verified']}`",
        f"- 数字/语义漂移告警页数：`{len(diff['numeric_warnings'])}` | 图表引用漂移告警数：`{len(diff['citation_drifts'])}`",
        "",
    ]
    if diff["master_theme_changes"]:
        lines.extend([f"> ⚠️ 母版/主题被改动：{', '.join(diff['master_theme_changes'])}", ""])
    if diff["untouched_violations"]:
        lines.append("> ⚠️ 非目标页越权改动：")
        for v in diff["untouched_violations"]:
            lines.append(f"- slide_id={v['slide_id']} (页 {v['index_before']}→{v['index_after']})")
        lines.append("")

    lines.extend(["## 逐页明细", ""])
    for s in diff["slides"]:
        lines.append(f"### slide_id `{s['slide_id']}`（页 `{s['index_before']}` → `{s['index_after']}`，状态：`{s['status']}`，对齐：`{s.get('alignment_method', 'slide_id')}`）")
        lines.append(f"- 标题：{s['title']}")
        lines.append(f"- XML 原始字节一致：`{s['xml_raw_unchanged']}` | 备注一致：`{s['notes_raw_unchanged']}` | LCS 编辑距离：`{s['text_diff'].get('edit_distance', 0)}`")
        if s["text_diff"]["removed"]:
            lines.append("- 删除正文：" + " | ".join(s["text_diff"]["removed"]))
        if s["text_diff"]["added"]:
            lines.append("- 新增正文：" + " | ".join(s["text_diff"]["added"]))
        if s["notes_diff"]["removed"]:
            lines.append("- 删除备注：" + " | ".join(s["notes_diff"]["removed"]))
        if s["notes_diff"]["added"]:
            lines.append("- 新增备注：" + " | ".join(s["notes_diff"]["added"]))
        if s["numeric_changes"].get("drifts"):
            items = [f"{d['kind']}:{d['before']}→{d['after']}" for d in s["numeric_changes"]["drifts"]]
            lines.append(f"- ⚠️ 语义数值/限定词漂移：{', '.join(items)}")
        if s["citation_drift"]["removed"] or s["citation_drift"]["added"]:
            lines.append(f"- ⚠️ 引用变化：删除={s['citation_drift']['removed']} 新增={s['citation_drift']['added']}")
        lines.append("")
    tc = diff.get("terminology_consistency") or {}
    if tc.get("findings"):
        lines.extend(["## 全册术语一致性提示（advisory）", ""])
        for f in tc["findings"]:
            lines.append(f"- `{f['concept']}`：{f['suggestion']}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_changelog_md(log: dict[str, Any]) -> str:
    lines = [
        "# 演示稿多轮修改日志",
        "",
        f"- 基准版本：`{log['base_version']}` | 当前版本：`{log['current_version']}`",
        f"- 母版/主题未变更：`{log['master_theme_untouched']}` | 非目标页保护：`{log['untouched_verified']}`",
        "",
        "| 版本 | 父版本 | 动作 | 页数 | 受影响 slide_id | 触及部件数 | 说明 |",
        "|---|---|---|---:|---|---:|---|",
    ]
    for e in log["entries"]:
        tids = ",".join(e.get("target_slide_ids") or []) or "-"
        lines.append(
            f"| `{e['version_id']}` | `{e.get('parent_version') or '-'}` | `{e.get('action')}` | {e.get('slide_count')} | {tids} | {e.get('touched_parts_count', 0)} | {e.get('reason') or ''} |"
        )
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="生成逐页结构化差异报告 slide_diff.{json,md} 与 change_log.{json,md}")
    ap.add_argument("--before", default=None, help="基准 .pptx（省略时读取 versions/v000/deck.pptx）")
    ap.add_argument("--after", required=True, help="当前 .pptx 路径")
    ap.add_argument("--versions-dir", default=None, help="版本目录（默认与 --after 同级的 versions/）")
    ap.add_argument("--out-dir", default=None, help="报告输出目录（默认与 --after 同级）")
    ap.add_argument("--from-version", default=None, help="起始版本号")
    args = ap.parse_args()

    after_p = Path(args.after)
    out_dir = Path(args.out_dir) if args.out_dir else after_p.parent
    vdir = Path(args.versions_dir) if args.versions_dir else (after_p.parent / "versions")
    manifest_path = vdir / "manifest.json"
    manifest = safe_read_json(manifest_path) if manifest_path.exists() else None

    from_ver = args.from_version or (manifest["base_version"] if manifest else "before")
    to_ver = manifest["current_version"] if manifest else "after"
    before_p = Path(args.before) if args.before else (vdir / from_ver / "deck.pptx")
    if not before_p.exists():
        raise FileNotFoundError(f"基准 .pptx 不存在: {before_p}")

    target_ids: set[str] = set()
    if manifest:
        seen_from = False
        for v in manifest.get("versions", []):
            if v["version_id"] == from_ver:
                seen_from = True
                continue
            if seen_from and v.get("action") == "edit":
                target_ids.update(str(x) for x in v.get("target_slide_ids", []))

    slide_diff, change_log = build_diff(
        before_p, after_p, target_slide_ids=target_ids, version_manifest=manifest, from_version=from_ver, to_version=to_ver
    )
    atomic_write_json(out_dir / "slide_diff.json", slide_diff)
    atomic_write_text(out_dir / "slide_diff.md", render_diff_md(slide_diff))
    atomic_write_json(out_dir / "change_log.json", change_log)
    atomic_write_text(out_dir / "change_log.md", render_changelog_md(change_log))
    print(json.dumps({
        "slide_diff": str(out_dir / "slide_diff.json"),
        "change_log": str(out_dir / "change_log.json"),
        "untouched_verified": slide_diff["untouched_verified"],
        "master_theme_untouched": slide_diff["master_theme_untouched"],
        "numeric_warnings": len(slide_diff["numeric_warnings"]),
        "terminology_flagged": slide_diff["terminology_consistency"]["concepts_flagged"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
