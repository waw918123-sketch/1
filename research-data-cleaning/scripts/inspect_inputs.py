#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""科研数据清洗前置探查脚本（只读，零第三方依赖）。

功能：
1. 对输入目录全部文件记录路径、大小、SHA256（作为原始不可变快照基线）。
2. 解析 case.json / task.md（若存在），提取 case_id、output_contract 与引用的资源路径。
3. 对 CSV/TSV/TXT 表格执行多编码严格探测（含 BOM、混用换行符、乱码特征、列数错位检查）、
   分隔符识别、重复/空白列名检测。
4. 按字段统计：空值、疑似缺失/哨兵词（与真值 0 严格区分）、检出限表达式（<LOD / ND）、
   脏数值格式（Unicode 负号、全角字符、不换行空格、千分位、欧式小数逗号、科学计数法、
   ± 不确定度、括号负数、内嵌单位、百分号）、混杂日期格式及潜在主键重复候选。
5. 绝不修改输入文件，绝不执行填补，绝不推断总体统计量。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import io
import json
import math
import re
import sys
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

# 允许的候选编码顺序（优先无损严格解码）
CANDIDATE_ENCODINGS = [
    "utf-8-sig",
    "utf-8",
    "utf-16",
    "gb18030",
    "gbk",
    "big5",
    "cp1252",
    "latin-1",
]

# 常见乱码特征（UTF-8 被误读为 Latin-1/GBK 后的典型碎片）
MOJIBAKE_PATTERNS = [
    re.compile(r"Ã[\x80-\xbf]"),
    re.compile(r"Â[\x80-\xbfµ°±×÷]"),
    re.compile(r"â€[\x80-\xbf™œž˜–—‘’“”]"),
    re.compile(r"âˆ[\x80-\xbf’−]"),
    re.compile(r"锟斤拷"),
    re.compile(r"烫烫烫"),
    re.compile(r"\ufffd"),
]

# 语义分类的缺失/哨兵词表（全部转小写并去除首尾空白后匹配）
MISSING_TOKENS = {
    "missing": {"", "na", "n/a", "n.a.", "n.a", "null", "none", "nan", "nil", "blank", "missing", "nr", "n/r", "not reported", "not available", "unreported", "?", "-", "--", "---", "—", "–", ".", "..", "..."},
    "not_detected": {"nd", "n.d.", "n.d", "not detected", "non-detect", "nondetect", "undetected", "未检出", "未检测"},
    "below_detection": {"bdl", "blod", "<lod", "<loq", "blq", "below lod", "below loq", "below detection", "below detection limit", "低于检出限", "低于定量限"},
    "not_applicable": {"n/ap", "nap", "not applicable", "不适用"},
    "sentinel_numeric": {"-999", "-999.0", "-999.00", "-9999", "-9999.0", "-99999", "-99", "-99.0", "-888", "-777", "9999", "9999.0", "99999", "999999", "-999999"},
}

CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
INVISIBLE_CHARS_RE = re.compile(r"[\u00a0\u1680\u2000-\u200f\u2028-\u202f\u205f\u2060\u3000\ufeff]")
UNICODE_MINUS_CHARS = ("\u2212", "\u2013", "\u2014", "\uff0d")
INEQUALITY_RE = re.compile(r"^(<=|>=|≤|≥|<|>|＜|＞)\s*([+\-−]?\d[\d,.\s]*(?:[eE][+\-]?\d+)?)\s*(.*)$")
UNCERTAINTY_RE = re.compile(r"^([+\-−]?\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*(?:±|\+/-|\+-)\s*(\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*(.*)$")
INTERVAL_BRACKET_RE = re.compile(r"^\[\s*([+\-−]?\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*[,;，；]\s*([+\-−]?\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*\]\s*(.*)$")
RANGE_DASH_RE = re.compile(r"^([+\-−]?\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*(?:–|—|to|TO|~|～|-(?=\s*[+\-−]?\d))\s*([+\-−]?\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*(.*)$")
MEAN_SD_PAREN_RE = re.compile(r"^([+\-−]?\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*\(\s*(\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*\)\s*(.*)$")
SCI_UNICODE_RE = re.compile(r"^([+\-−]?\d+(?:[.,]\d+)?)\s*[×xX*]\s*10\^?([+\-−]?\d+)\s*(.*)$")
EMBEDDED_UNIT_RE = re.compile(r"^([+\-−]?\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*([a-zA-Zµμ°%‰/²³^·\-][a-zA-Z0-9µμ°%‰/²³^·\-_]*)$")
PAREN_NEG_RE = re.compile(r"^\(\s*(\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*\)$")
EURO_DEC_RE = re.compile(r"^[+\-−]?\d{1,3}(?:\.\d{3})*,\d+$|^[+\-−]?\d+,\d+$")
US_THOUSANDS_RE = re.compile(r"^[+\-−]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")
SIMPLE_NUM_RE = re.compile(r"^[+\-]?\d+(?:\.\d+)?(?:[eE][+\-]?\d+)?$")

DATE_PATTERNS = {
    "iso_datetime": re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+\-]\d{2}:?\d{2})?$"),
    "iso_date": re.compile(r"^\d{4}-\d{2}-\d{2}$"),
    "slash_ymd": re.compile(r"^\d{4}/\d{1,2}/\d{1,2}$"),
    "slash_dmy_or_mdy": re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$"),
    "dash_dmy_or_mdy": re.compile(r"^\d{1,2}-\d{1,2}-\d{4}$"),
    "month_name": re.compile(r"^(?:\d{1,2}[- ]+[A-Za-z]{3,9}[- ]+\d{4}|[A-Za-z]{3,9}[- ]+\d{1,2},?[- ]+\d{4})$"),
    "compact_ymd": re.compile(r"^\d{8}$"),
    "year_only": re.compile(r"^(?:18|19|20)\d{2}$"),
}

TEXT_TABLE_EXTS = {".csv", ".tsv", ".txt", ".dat"}
JSON_EXTS = {".json", ".jsonl", ".ndjson"}
BINARY_DOC_EXTS = {".pdf", ".xlsx", ".xls", ".docx", ".pptx", ".parquet", ".feather", ".h5", ".hdf5"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# 多字节 UTF-8 被误读为 Latin-1/cp1252 后常见的高置信前导碎片（用于安全触发单元格级乱码修复）
CELL_MOJI_TRIGGERS = re.compile(
    r"(?:Ã[\x80-\xbf]|Â[\x80-\xbfµ°±×÷]|â€[\x80-\xbf™œž˜–—‘’“”]|âˆ[\x80-\xbf’−]|â„[\x80-\xbf]|ï¼[\x80-\xbf]|ï»¿|"
    r"[\xe4-\xe9][\x80-\xbf]{2}|[\xc3\xc2][\x80-\xbf]\s*[\x80-\xbf]|锟斤拷)"
)
# 常见双重乱码（UTF-8→Latin-1→UTF-8→Latin-1）特征：Ãƒ / Ã‚ / Ã¤ / Ã¦ 等
DOUBLE_MOJI_TRIGGERS = re.compile(r"(?:Ãƒ|Ã‚|Ã¢|Ã¤|Ã¥|Ã¦|Ã§|Ã¨|Ã©|Ã¯|Âµ|Â°|Â±|â€)")
CJK_OR_SCI_RE = re.compile(r"[\u4e00-\u9fffµμ°±×÷≤≥−–—⁻¹²³℃‰]")
C1_CTRL_RE = re.compile(r"[\x80-\x9f]")


def _moji_score(s: str) -> int:
    return (
        len(CELL_MOJI_TRIGGERS.findall(s)) * 5
        + len(DOUBLE_MOJI_TRIGGERS.findall(s)) * 3
        + len(C1_CTRL_RE.findall(s)) * 4
        + s.count("\ufffd") * 10
        + len(CONTROL_CHAR_RE.findall(s)) * 4
    )


def repair_cell_mojibake(raw: str, max_rounds: int = 2) -> tuple[str, list[str]]:
    """单元格级乱码修复（cp1252/latin-1 -> utf-8/gb18030，最多 2 轮）。

    严格护栏：
    - 仅当存在明显多字节乱码特征时才尝试；合法拉丁文（如 José、café、naïve、Ångström、Müller）原样跳过。
    - 采用 2 轮有界搜索并强优先自同步的 utf-8 链路（避免 gb18030 误将双重 UTF-8 乱码解成伪汉字）。
    - 最终结果必须无新增替换符/控制字符、严格降低乱码分，且含有效中文/科研符号。
    """
    if not raw or not (CELL_MOJI_TRIGGERS.search(raw) or DOUBLE_MOJI_TRIGGERS.search(raw)):
        return raw, []
    orig_score = _moji_score(raw)
    if orig_score == 0:
        return raw, []
    orig_ctrl = len(CONTROL_CHAR_RE.findall(raw))

    # (current_str, steps, gb_penalty)
    frontier: list[tuple[str, list[str], int]] = [(raw, [], 0)]
    best: tuple[int, int, int, str, list[str]] | None = None  # (score, gb_penalty, rounds, cand, steps)
    seen: set[str] = {raw}

    for rnd in range(1, max_rounds + 1):
        next_frontier: list[tuple[str, list[str], int]] = []
        for cur, steps, gb_pen in frontier:
            cur_score = _moji_score(cur)
            for src_enc in ("cp1252", "latin-1"):
                try:
                    raw_bytes = cur.encode(src_enc, errors="strict")
                except UnicodeEncodeError:
                    continue
                for dst_enc in ("utf-8", "gb18030"):
                    try:
                        cand = raw_bytes.decode(dst_enc, errors="strict")
                    except UnicodeDecodeError:
                        continue
                    if cand in seen or "\ufffd" in cand:
                        continue
                    if len(CONTROL_CHAR_RE.findall(cand)) > orig_ctrl:
                        continue
                    cand_score = _moji_score(cand)
                    if cand_score >= cur_score:
                        continue
                    new_steps = steps + [f"r{rnd}:{src_enc}->{dst_enc}"]
                    new_gb = gb_pen + (10 if dst_enc == "gb18030" else 0)
                    has_cjk_or_sci = bool(CJK_OR_SCI_RE.search(cand))
                    # 防止把合法拉丁序列错改
                    if cand_score == 0 and not has_cjk_or_sci:
                        continue
                    seen.add(cand)
                    rank = (cand_score, new_gb, len(new_steps), cand, new_steps)
                    if has_cjk_or_sci and (best is None or rank[:3] < best[:3]):
                        best = rank
                    if cand_score > 0 and rnd < max_rounds:
                        next_frontier.append((cand, new_steps, new_gb))
        frontier = next_frontier
        if not frontier:
            break

    if best is None or best[0] >= orig_score:
        return raw, []
    return best[3], best[4]


def extract_case_id(obj: dict[str, Any]) -> Any:
    for k in ("case_id", "caseId", "id", "name"):
        if obj.get(k) not in (None, ""):
            return obj[k]
    return None


def extract_contract_obj(obj: dict[str, Any]) -> Any:
    for k in ("output_contract", "required_outputs", "output_fields"):
        if k in obj and obj[k] is not None:
            return obj[k]
    return None


def count_mojibake_hits(text: str) -> int:
    sample = text[:20000]
    return sum(len(p.findall(sample)) for p in MOJIBAKE_PATTERNS)


def detect_utf16_no_bom(raw: bytes) -> tuple[str | None, float, float]:
    """基于偶/奇字节 NUL 比例启发式识别无 BOM 的 UTF-16LE / UTF-16BE。"""
    sample = raw[:4000]
    if len(sample) < 4 or len(raw) % 2 != 0:
        return None, 0.0, 0.0
    pairs = len(sample) // 2
    even_zeros = sum(1 for i in range(0, pairs * 2, 2) if sample[i] == 0) / pairs
    odd_zeros = sum(1 for i in range(1, pairs * 2, 2) if sample[i] == 0) / pairs
    if odd_zeros >= 0.25 and even_zeros <= 0.05:
        return "utf-16-le", even_zeros, odd_zeros
    if even_zeros >= 0.25 and odd_zeros <= 0.05:
        return "utf-16-be", even_zeros, odd_zeros
    return None, even_zeros, odd_zeros


def build_post_decode_audit(text: str, even_z: float, odd_z: float, hint: str | None) -> dict[str, Any]:
    return {
        "null_byte_ratio_even": round(even_z, 4),
        "null_byte_ratio_odd": round(odd_z, 4),
        "utf16_no_bom_hint": hint,
        "control_chars": len(CONTROL_CHAR_RE.findall(text)),
        "invisible_or_nbsp_chars": len(INVISIBLE_CHARS_RE.findall(text)),
        "fullwidth_chars": sum(1 for ch in text if "\uff01" <= ch <= "\uff5e"),
        "replacement_chars": text.count("\ufffd"),
        "mojibake_hits": count_mojibake_hits(text),
    }


def decode_bytes_with_report(raw: bytes) -> dict[str, Any]:
    """尝试严格解码并给出编码判定、BOM、无 BOM UTF-16 启发式与解码后审计。"""
    bom = None
    if raw.startswith(b"\xef\xbb\xbf"):
        bom = "UTF-8-BOM"
    elif raw.startswith(b"\xff\xfe\x00\x00"):
        bom = "UTF-32-LE-BOM"
    elif raw.startswith(b"\x00\x00\xfe\xff"):
        bom = "UTF-32-BE-BOM"
    elif raw.startswith(b"\xff\xfe"):
        bom = "UTF-16-LE-BOM"
    elif raw.startswith(b"\xfe\xff"):
        bom = "UTF-16-BE-BOM"

    utf16_hint, even_z, odd_z = detect_utf16_no_bom(raw) if bom is None else (None, 0.0, 0.0)

    if not raw:
        return {
            "encoding": "utf-8",
            "bom": bom,
            "text": "",
            "strict": True,
            "mojibake_hits": 0,
            "replacement_chars": 0,
            "post_decode_audit": build_post_decode_audit("", 0.0, 0.0, None),
            "warnings": ["empty_file"],
        }

    candidates = []
    ordered_encodings = ["utf-8-sig", "utf-8", "utf-16-le", "utf-16-be", "gb18030", "gbk", "big5", "cp1252", "latin-1"]
    if bom == "UTF-8-BOM":
        ordered_encodings = ["utf-8-sig"] + [e for e in ordered_encodings if e != "utf-8-sig"]
    elif bom in ("UTF-16-LE-BOM", "UTF-16-BE-BOM"):
        ordered_encodings = ["utf-16"] + [e for e in ordered_encodings if e != "utf-16"]
    elif utf16_hint:
        ordered_encodings = [utf16_hint] + [e for e in ordered_encodings if e != utf16_hint]

    has_non_ascii = any(b >= 0x80 for b in raw[:20000])
    for enc in ordered_encodings:
        try:
            text = raw.decode(enc, errors="strict")
        except (UnicodeDecodeError, LookupError):
            continue
        if enc in ("utf-16-le", "utf-16-be") and bom is None and utf16_hint != enc:
            continue
        if enc == "utf-16" and bom is None and utf16_hint is None:
            continue
        sample = text[:20000]
        ctrl_count = len(CONTROL_CHAR_RE.findall(sample))
        # 允许少量注入的单字符控制故障（如数据清洗场景），仅在严重失配时排除编码
        if ctrl_count > max(12, len(sample) * 0.02):
            continue
        moji = count_mojibake_hits(text)
        repl = text.count("\ufffd")
        # 严格有效的含非 ASCII 字节 UTF-8 文件极大概率确为 UTF-8（绝不能让 gb18030 把其中乱码单元格误解成伪汉字）
        if enc in ("utf-8-sig", "utf-8") and bom is None and utf16_hint is None and has_non_ascii and repl == 0:
            score = -100.0 + (0.0 if enc == "utf-8-sig" else 0.01)
            candidates.append((score, enc, text, moji, repl))
            continue
        pref_penalty = {
            "utf-8-sig": 0 if bom == "UTF-8-BOM" else 0.1,
            "utf-8": 0.05,
            "utf-16": 0.02 if bom else 3.0,
            "utf-16-le": 0.15 if utf16_hint == "utf-16-le" else 3.5,
            "utf-16-be": 0.15 if utf16_hint == "utf-16-be" else 3.5,
            "gb18030": 1.0,
            "gbk": 1.1,
            "big5": 1.3,
            "cp1252": 2.0,
            "latin-1": 4.0,
        }.get(enc, 5.0)
        score = moji * 10 + repl * 20 + ctrl_count * 2 + pref_penalty
        candidates.append((score, enc, text, moji, repl))

    warnings: list[str] = []
    if candidates:
        candidates.sort(key=lambda x: x[0])
        _, enc, text, moji, repl = candidates[0]
        if enc == "utf-8-sig" and bom != "UTF-8-BOM":
            enc = "utf-8"
        if enc == "utf-16" and bom == "UTF-16-LE-BOM":
            enc = "utf-16-le-bom"
        elif enc == "utf-16" and bom == "UTF-16-BE-BOM":
            enc = "utf-16-be-bom"
        audit = build_post_decode_audit(text, even_z, odd_z, utf16_hint)
        if utf16_hint and enc in ("utf-16-le", "utf-16-be"):
            warnings.append(f"utf16_no_bom_detected={enc}")
        if moji > 0:
            warnings.append(f"suspected_mojibake_hits={moji}")
        if repl > 0:
            warnings.append(f"replacement_chars={repl}")
        if audit["control_chars"] > 0:
            warnings.append(f"control_chars_detected={audit['control_chars']}")
        if bom:
            warnings.append(f"bom_detected={bom}")
        return {
            "encoding": enc,
            "bom": bom,
            "text": text,
            "strict": True,
            "mojibake_hits": moji,
            "replacement_chars": repl,
            "post_decode_audit": audit,
            "warnings": warnings,
        }

    # 所有严格解码都失败时，以 replace 方式降级并明确报警
    text = raw.decode("utf-8", errors="replace")
    repl = text.count("\ufffd")
    audit = build_post_decode_audit(text, even_z, odd_z, utf16_hint)
    warnings.append("strict_decode_failed_fallback_utf8_replace")
    warnings.append(f"replacement_chars={repl}")
    return {
        "encoding": "utf-8 (fallback-replace)",
        "bom": bom,
        "text": text,
        "strict": False,
        "mojibake_hits": audit["mojibake_hits"],
        "replacement_chars": repl,
        "post_decode_audit": audit,
        "warnings": warnings,
    }


def detect_line_endings(text: str) -> list[str]:
    found = []
    if "\r\n" in text:
        found.append("CRLF")
    stripped = text.replace("\r\n", "")
    if "\n" in stripped:
        found.append("LF")
    if "\r" in stripped:
        found.append("CR")
    return found


def sniff_delimiter(text: str, ext: str) -> tuple[str, dict[str, int]]:
    lines = [ln for ln in text.splitlines()[:50] if ln.strip()]
    if not lines:
        return ("\t" if ext == ".tsv" else ","), {}

    delims = ["\t", ",", ";", "|"]
    scores: dict[str, int] = {}
    best_delim = "\t" if ext == ".tsv" else ","
    best_score = -1

    for d in delims:
        try:
            rows = list(csv.reader(io.StringIO("\n".join(lines)), delimiter=d))
        except csv.Error:
            continue
        lengths = [len(r) for r in rows if r]
        if not lengths:
            continue
        freq = Counter(lengths)
        mode_len, mode_count = freq.most_common(1)[0]
        if mode_len <= 1:
            scores[d] = 0
            continue
        # 奖励高列数一致性及扩展名先验
        ext_bonus = 2 if (ext == ".tsv" and d == "\t") or (ext == ".csv" and d == ",") else 0
        score = mode_count * 10 + min(mode_len, 20) + ext_bonus
        scores[d] = score
        if score > best_score:
            best_score = score
            best_delim = d

    return best_delim, scores


def normalize_token(val: str) -> str:
    return unicodedata.normalize("NFKC", val).strip().lower()


def classify_missing_token(val: str) -> str | None:
    if val == "":
        return "empty"
    if val.strip() == "":
        return "whitespace_only"
    norm = normalize_token(val)
    for cat, vocab in MISSING_TOKENS.items():
        if norm in vocab:
            return cat
    return None


def inspect_cell_value(raw: str) -> dict[str, Any]:
    """识别单元格语义与格式缺陷类型（只分类，不篡改）。"""
    flags: list[str] = []
    if raw != raw.strip():
        flags.append("leading_trailing_ws")
    if CONTROL_CHAR_RE.search(raw):
        flags.append("control_chars")
    if INVISIBLE_CHARS_RE.search(raw):
        flags.append("invisible_or_nbsp")
    if any(ch in raw for ch in UNICODE_MINUS_CHARS):
        flags.append("unicode_minus")
    if any("\uff01" <= ch <= "\uff5e" for ch in raw):
        flags.append("fullwidth_chars")

    miss_cat = classify_missing_token(raw)
    if miss_cat:
        return {"kind": miss_cat, "flags": flags, "numeric": None}

    # 归一化副本仅用于探测格式，不修改原始值
    probe = unicodedata.normalize("NFKC", raw).strip()
    probe = CONTROL_CHAR_RE.sub("", probe)
    probe = INVISIBLE_CHARS_RE.sub("", probe)
    for ch in UNICODE_MINUS_CHARS:
        probe = probe.replace(ch, "-")

    if probe.endswith("%") and SIMPLE_NUM_RE.match(probe[:-1].strip().replace(",", "")):
        flags.append("percent_string")
        return {"kind": "numeric_dirty", "flags": flags, "numeric": None}

    m_ineq = INEQUALITY_RE.match(probe)
    if m_ineq:
        flags.append("inequality_or_lod")
        return {"kind": "censored_bound", "flags": flags, "numeric": None}

    m_unc = UNCERTAINTY_RE.match(probe)
    if m_unc:
        flags.append("value_with_uncertainty")
        return {"kind": "uncertainty_expr", "flags": flags, "numeric": None}

    m_iv = INTERVAL_BRACKET_RE.match(probe)
    if m_iv:
        flags.append("interval_bracket")
        return {"kind": "interval_expr", "flags": flags, "numeric": None}

    m_msd = MEAN_SD_PAREN_RE.match(probe)
    if m_msd:
        flags.append("mean_sd_paren")
        return {"kind": "mean_sd_expr", "flags": flags, "numeric": None}

    for dname, pat in DATE_PATTERNS.items():
        if pat.match(probe):
            return {"kind": f"date:{dname}", "flags": flags, "numeric": None}

    m_rng = RANGE_DASH_RE.match(probe)
    if m_rng:
        flags.append("range_expr")
        return {"kind": "range_expr", "flags": flags, "numeric": None}

    m_sci = SCI_UNICODE_RE.match(probe)
    if m_sci:
        flags.append("unicode_scientific_notation")
        return {"kind": "numeric_dirty", "flags": flags, "numeric": None}

    m_paren = PAREN_NEG_RE.match(probe)
    if m_paren:
        flags.append("parenthesized_negative")
        return {"kind": "numeric_dirty", "flags": flags, "numeric": None}

    if US_THOUSANDS_RE.match(probe):
        flags.append("thousands_comma")
        try:
            return {"kind": "numeric_dirty", "flags": flags, "numeric": Decimal(probe.replace(",", ""))}
        except InvalidOperation:
            pass

    if EURO_DEC_RE.match(probe):
        flags.append("european_decimal_comma")
        return {"kind": "numeric_dirty", "flags": flags, "numeric": None}

    if SIMPLE_NUM_RE.match(probe):
        if "e" in probe or "E" in probe:
            flags.append("scientific_notation")
        try:
            d = Decimal(probe)
            if d == 0:
                return {"kind": "true_zero", "flags": flags, "numeric": d}
            kind = "numeric_dirty" if any(f in flags for f in ("control_chars", "unicode_minus", "fullwidth_chars", "invisible_or_nbsp", "leading_trailing_ws")) else "numeric_clean"
            return {"kind": kind, "flags": flags, "numeric": d}
        except InvalidOperation:
            pass

    m_unit = EMBEDDED_UNIT_RE.match(probe)
    if m_unit:
        flags.append("embedded_unit")
        try:
            if Decimal(m_unit.group(1).replace(",", "")) == 0:
                return {"kind": "true_zero_with_unit", "flags": flags, "numeric": Decimal("0")}
        except InvalidOperation:
            pass
        return {"kind": "numeric_with_unit", "flags": flags, "numeric": None}

    return {"kind": "text", "flags": flags, "numeric": None}


def detect_header_offset(rows: list[list[str]]) -> tuple[int, list[str]]:
    """探测表格前部可能存在的空行或单列说明标题行。"""
    notes: list[str] = []
    if not rows:
        return 0, notes
    # 取前 20 行列数分布作为正文宽度参考
    non_empty = [(i, r) for i, r in enumerate(rows[:30]) if any(c.strip() for c in r)]
    if not non_empty:
        return 0, ["all_rows_empty_in_head"]
    mode_cols = Counter(len(r) for _, r in non_empty).most_common(1)[0][0]
    for i, r in non_empty:
        non_blank_cells = sum(1 for c in r if c.strip())
        if len(r) == mode_cols and non_blank_cells >= min(2, mode_cols):
            if i > 0:
                notes.append(f"detected_preamble_rows_before_header={i}")
            return i, notes
    return 0, notes


def inspect_table_file(path: Path, max_sample_values: int = 6) -> dict[str, Any]:
    raw = path.read_bytes()
    dec = decode_bytes_with_report(raw)
    text = dec["text"]
    line_endings = detect_line_endings(text)
    delimiter, delim_scores = sniff_delimiter(text, path.suffix.lower())

    warnings = list(dec["warnings"])
    if len(line_endings) > 1:
        warnings.append(f"mixed_line_endings={line_endings}")

    try:
        all_rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    except csv.Error as exc:
        return {
            "kind": "delimited_table",
            "status": "parse_error",
            "error": str(exc),
            "encoding": dec["encoding"],
            "bom": dec["bom"],
            "warnings": warnings,
        }

    if not all_rows:
        return {
            "kind": "delimited_table",
            "status": "empty",
            "encoding": dec["encoding"],
            "bom": dec["bom"],
            "delimiter": repr(delimiter),
            "row_count": 0,
            "warnings": warnings + ["empty_table"],
        }

    header_idx, offset_notes = detect_header_offset(all_rows)
    warnings.extend(offset_notes)
    preamble_rows = all_rows[:header_idx]
    headers = all_rows[header_idx]
    data_rows = all_rows[header_idx + 1 :]

    # 检查列名异常
    stripped_headers = [h.strip().lstrip("\ufeff") for h in headers]
    dup_headers = [k for k, v in Counter(stripped_headers).items() if v > 1]
    blank_header_idxs = [i for i, h in enumerate(stripped_headers) if h == ""]
    ws_headers = [h for h in headers if h != h.strip() or "\ufeff" in h]
    if dup_headers:
        warnings.append(f"duplicate_headers={dup_headers}")
    if blank_header_idxs:
        warnings.append(f"blank_header_indices={blank_header_idxs}")
    if ws_headers:
        warnings.append("headers_have_whitespace_or_bom")

    expected_cols = len(headers)
    ragged_rows = []
    fully_blank_rows = []
    for offset, row in enumerate(data_rows):
        line_no = header_idx + 2 + offset
        if not any(c.strip() for c in row):
            fully_blank_rows.append(line_no)
        elif len(row) != expected_cols:
            ragged_rows.append({"row_index": line_no, "actual_cols": len(row), "expected_cols": expected_cols})

    if ragged_rows:
        warnings.append(f"ragged_row_count={len(ragged_rows)}")
    if fully_blank_rows:
        warnings.append(f"fully_blank_row_count={len(fully_blank_rows)}")

    # 精确重复行 & 规范化近似重复行统计
    exact_counter: Counter[tuple[str, ...]] = Counter()
    norm_counter: Counter[tuple[str, ...]] = Counter()
    for row in data_rows:
        if not any(c.strip() for c in row):
            continue
        padded = tuple(row + [""] * max(0, expected_cols - len(row)))[:expected_cols]
        exact_counter[padded] += 1
        norm_key = tuple(re.sub(r"\s+", " ", unicodedata.normalize("NFKC", c).strip().lower()) for c in padded)
        norm_counter[norm_key] += 1

    exact_dup_groups = sum(1 for v in exact_counter.values() if v > 1)
    exact_dup_extra_rows = sum(v - 1 for v in exact_counter.values() if v > 1)
    norm_dup_groups = sum(1 for v in norm_counter.values() if v > 1)
    norm_dup_extra_rows = sum(v - 1 for v in norm_counter.values() if v > 1)

    # 逐列探查
    columns_report: list[dict[str, Any]] = []
    for ci, raw_h in enumerate(headers):
        col_name = stripped_headers[ci] or f"__unnamed_col_{ci}"
        kinds: Counter[str] = Counter()
        flag_counts: Counter[str] = Counter()
        non_empty_values: list[str] = []
        numeric_vals: list[Decimal] = []
        suspicious_samples: list[str] = []
        distinct_norm: set[str] = set()
        raw_distinct: set[str] = set()
        date_styles: set[str] = set()

        for row in data_rows:
            if not any(c.strip() for c in row):
                continue
            val = row[ci] if ci < len(row) else ""
            raw_distinct.add(val)
            distinct_norm.add(re.sub(r"\s+", " ", unicodedata.normalize("NFKC", val).strip().lower()))
            info = inspect_cell_value(val)
            k = info["kind"]
            kinds[k] += 1
            for fl in info["flags"]:
                flag_counts[fl] += 1
            if k.startswith("date:"):
                date_styles.add(k)
            if info["numeric"] is not None:
                numeric_vals.append(info["numeric"])
            if k not in ("empty", "whitespace_only") and len(non_empty_values) < max_sample_values and val not in non_empty_values:
                non_empty_values.append(val)
            if (k in ("not_detected", "below_detection", "sentinel_numeric", "censored_bound", "uncertainty_expr", "numeric_with_unit", "numeric_dirty") or info["flags"]) and len(suspicious_samples) < max_sample_values and val not in suspicious_samples:
                suspicious_samples.append(val)

        non_blank_rows = len(data_rows) - len(fully_blank_rows)
        all_missing = (kinds["empty"] + kinds["whitespace_only"] + kinds["missing"]) == non_blank_rows and non_blank_rows > 0
        col_entry: dict[str, Any] = {
            "index": ci,
            "raw_header": raw_h,
            "trimmed_header": col_name,
            "non_blank_row_count": non_blank_rows,
            "distinct_raw_count": len(raw_distinct),
            "distinct_normalized_count": len(distinct_norm),
            "all_missing": all_missing,
            "value_kinds": dict(kinds.most_common()),
            "format_flags": dict(flag_counts.most_common()),
            "sample_values": non_empty_values,
            "suspicious_samples": suspicious_samples,
        }
        if len(date_styles) > 1:
            col_entry["mixed_date_styles"] = sorted(date_styles)
        if numeric_vals:
            col_entry["parsed_numeric_range"] = {
                "count": len(numeric_vals),
                "min": str(min(numeric_vals)),
                "max": str(max(numeric_vals)),
                "note": "仅基于可直接严格解析为 Decimal 的非哨兵数值计算，不含未检出/脏格式/填补值；非总体统计推断。",
            }
        # 检测仅大小写或空白差异导致的类别分裂
        if len(raw_distinct) > len(distinct_norm) and len(distinct_norm) <= 50:
            col_entry["case_or_ws_variant_gap"] = len(raw_distinct) - len(distinct_norm)
        columns_report.append(col_entry)

    return {
        "kind": "delimited_table",
        "status": "ok" if not ragged_rows and dec["strict"] else "ok_with_warnings",
        "encoding": dec["encoding"],
        "bom": dec["bom"],
        "post_decode_audit": dec.get("post_decode_audit", {}),
        "line_endings": line_endings,
        "delimiter": delimiter,
        "delimiter_repr": repr(delimiter),
        "delimiter_scores": delim_scores,
        "preamble_row_count": len(preamble_rows),
        "preamble_preview": preamble_rows[:5],
        "header_row_1based": header_idx + 1,
        "column_count": expected_cols,
        "headers_raw": headers,
        "data_row_count_including_blank": len(data_rows),
        "non_blank_row_count": len(data_rows) - len(fully_blank_rows),
        "fully_blank_row_lines": fully_blank_rows[:50],
        "ragged_rows_sample": ragged_rows[:20],
        "ragged_row_count": len(ragged_rows),
        "exact_duplicate_groups": exact_dup_groups,
        "exact_duplicate_extra_rows": exact_dup_extra_rows,
        "normalized_duplicate_groups": norm_dup_groups,
        "normalized_duplicate_extra_rows": norm_dup_extra_rows,
        "columns": columns_report,
        "warnings": warnings,
    }


def inspect_json_file(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    dec = decode_bytes_with_report(raw)
    warnings = list(dec["warnings"])
    ext = path.suffix.lower()
    if ext in (".jsonl", ".ndjson"):
        records = []
        errors = []
        for idx, line in enumerate(dec["text"].splitlines(), start=1):
            if not line.strip():
                continue
            try:
                records.append(json.loads(line))
            except json.JSONDecodeError as exc:
                errors.append({"line": idx, "error": str(exc)})
        key_counter: Counter[str] = Counter()
        for rec in records[:200]:
            if isinstance(rec, dict):
                key_counter.update(rec.keys())
        return {
            "kind": "jsonl",
            "status": "ok" if not errors else "partial_parse_error",
            "encoding": dec["encoding"],
            "record_count": len(records),
            "parse_errors_sample": errors[:10],
            "parse_error_count": len(errors),
            "top_keys": dict(key_counter.most_common(40)),
            "warnings": warnings,
        }

    try:
        obj = json.loads(dec["text"])
    except json.JSONDecodeError as exc:
        return {
            "kind": "json",
            "status": "parse_error",
            "encoding": dec["encoding"],
            "error": str(exc),
            "warnings": warnings,
        }

    summary: dict[str, Any] = {
        "kind": "json",
        "status": "ok",
        "encoding": dec["encoding"],
        "root_type": type(obj).__name__,
        "warnings": warnings,
    }
    if isinstance(obj, dict):
        summary["top_keys"] = list(obj.keys())[:80]
        cid = extract_case_id(obj)
        if cid is not None:
            summary["case_id"] = cid
        oc = extract_contract_obj(obj)
        if oc is not None:
            summary["output_contract"] = oc
        if any(k in obj for k in ("dictionary", "data_dictionary", "schema", "fields")):
            summary["has_dictionary"] = True
        if any(k in obj for k in ("workorder", "cleaning_workorder", "cleaning_rules", "instructions")):
            summary["has_workorder"] = True
    elif isinstance(obj, list):
        summary["record_count"] = len(obj)
        key_counter = Counter()
        for item in obj[:200]:
            if isinstance(item, dict):
                key_counter.update(item.keys())
        if key_counter:
            summary["item_keys"] = dict(key_counter.most_common(40))
    return summary


def detect_available_tools() -> dict[str, bool]:
    return {
        mod: bool(importlib.util.find_spec(mod))
        for mod in ("pandas", "numpy", "openpyxl", "xlrd", "pypdf", "fitz", "pdfplumber", "chardet", "yaml", "scipy", "matplotlib")
    }


def inspect_directory(input_dir: Path, max_file_mb: float = 50.0) -> dict[str, Any]:
    if not input_dir.exists():
        raise FileNotFoundError(f"输入目录不存在: {input_dir}")

    files_report: list[dict[str, Any]] = []
    case_meta: dict[str, Any] = {}
    all_paths = sorted(p for p in input_dir.rglob("*") if p.is_file() and not p.is_symlink())

    for p in all_paths:
        rel = p.relative_to(input_dir).as_posix()
        stat = p.stat()
        entry: dict[str, Any] = {
            "relative_path": rel,
            "size_bytes": stat.st_size,
            "sha256": sha256_file(p),
            "extension": p.suffix.lower(),
        }
        if stat.st_size > max_file_mb * 1024 * 1024:
            entry["inspection"] = {"kind": "large_file_skipped", "note": f"exceeds {max_file_mb}MB"}
        elif p.suffix.lower() in TEXT_TABLE_EXTS:
            entry["inspection"] = inspect_table_file(p)
        elif p.suffix.lower() in JSON_EXTS:
            entry["inspection"] = inspect_json_file(p)
            if p.name.lower() == "case.json" and entry["inspection"].get("status") == "ok":
                case_meta = {
                    "path": rel,
                    "case_id": entry["inspection"].get("case_id"),
                    "top_keys": entry["inspection"].get("top_keys", []),
                    "output_contract": entry["inspection"].get("output_contract"),
                }
        elif p.suffix.lower() in BINARY_DOC_EXTS:
            entry["inspection"] = {
                "kind": "binary_document",
                "status": "metadata_only",
                "note": "需结合预装工具（如 openpyxl / pdftotext / pdfplumber / OCR）按真实内容提取，禁止凭文件名臆测。",
            }
        else:
            raw = p.read_bytes()
            dec = decode_bytes_with_report(raw[:100000])
            entry["inspection"] = {
                "kind": "text_or_other",
                "encoding": dec["encoding"],
                "warnings": dec["warnings"],
                "preview_chars": len(raw),
            }
        files_report.append(entry)

    return {
        "schema_version": "research-data-cleaning/inspection/v1",
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "input_dir": input_dir.name,
        "python_version": sys.version.split()[0],
        "available_optional_packages": detect_available_tools(),
        "file_count": len(files_report),
        "case_metadata": case_meta,
        "files": files_report,
    }


def extract_contract_keys(oc: Any) -> list[str]:
    if isinstance(oc, list):
        return [k for k in oc if isinstance(k, str)]
    if isinstance(oc, dict):
        if isinstance(oc.get("required"), list):
            return [k for k in oc["required"] if isinstance(k, str)]
        if isinstance(oc.get("required_fields"), list):
            return [k for k in oc["required_fields"] if isinstance(k, str)]
        if isinstance(oc.get("fields"), dict):
            return list(oc["fields"].keys())
        if isinstance(oc.get("fields"), list):
            return [
                k["name"] if isinstance(k, dict) and isinstance(k.get("name"), str) else k
                for k in oc["fields"]
                if isinstance(k, str) or (isinstance(k, dict) and isinstance(k.get("name"), str))
            ]
        if isinstance(oc.get("properties"), dict):
            return list(oc["properties"].keys())
        return list(oc.keys())
    return []


def init_result_skeleton(report: dict[str, Any], out_path: Path) -> None:
    """尽早生成诚实的 partial result.json 骨架，保留原始 case_id 与 output_contract 全部键。"""
    meta = report.get("case_metadata") or {}
    req_keys = extract_contract_keys(meta.get("output_contract"))
    skeleton: dict[str, Any] = {k: None for k in req_keys}
    skeleton["case_id"] = meta.get("case_id")
    skeleton["status"] = "partial"
    skeleton["sources"] = [
        {"path": f["relative_path"], "sha256": f["sha256"], "size_bytes": f["size_bytes"]}
        for f in report.get("files", [])
    ]
    skeleton.setdefault("uncertainty", ["初始化骨架：待结合数据字典与清洗工单执行清洗并回填核验结果"])
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(skeleton, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="科研数据清洗前置探查脚本（只读）")
    parser.add_argument("--input-dir", required=True, help="只读输入目录（如 /input）")
    parser.add_argument("--out", required=True, help="输出 inspection_report.json 路径")
    parser.add_argument("--init-result", default=None, help="可选：初始化诚实的 partial result.json 骨架路径")
    parser.add_argument("--max-file-mb", type=float, default=50.0, help="单文件深探上限（MB）")
    args = parser.parse_args(argv)

    report = inspect_directory(Path(args.input_dir), max_file_mb=args.max_file_mb)
    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if args.init_result:
        init_path = Path(args.init_result)
        if not init_path.exists():
            init_result_skeleton(report, init_path)
            print(f"[inspect] init_result={init_path}")

    # 打印精炼摘要，节省 Agent 上下文与请求轮次
    print(f"[inspect] files={report['file_count']} out={out_path}")
    if report["case_metadata"]:
        print(f"[inspect] case_id={report['case_metadata'].get('case_id')} keys={report['case_metadata'].get('top_keys')}")
    for f in report["files"]:
        ins = f["inspection"]
        kind = ins.get("kind")
        warn = ",".join(ins.get("warnings", []))
        if kind == "delimited_table":
            print(
                f"  - {f['relative_path']} | enc={ins.get('encoding')} delim={ins.get('delimiter_repr')} "
                f"rows={ins.get('non_blank_row_count')} cols={ins.get('column_count')} "
                f"ragged={ins.get('ragged_row_count')} exact_dup_extra={ins.get('exact_duplicate_extra_rows')} "
                f"norm_dup_extra={ins.get('normalized_duplicate_extra_rows')} warnings=[{warn}]"
            )
        else:
            print(f"  - {f['relative_path']} | kind={kind} status={ins.get('status')} warnings=[{warn}]")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
