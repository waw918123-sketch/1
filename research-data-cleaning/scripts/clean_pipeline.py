#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""科研数据清洗确定性执行流水线（配置驱动、零第三方依赖、Decimal 精确计算）。

核心原则：
1. 绝不修改输入文件；支持 expected_sha256 校验。
2. 绝不推断总体统计量，绝不静默填补缺失值或非法值（区分 missing / ND / <LOD / sentinel / true_zero）。
3. 全程 Decimal 精确运算，杜绝 IEEE-754 浮点漂移；未知单位或歧义日期拒绝猜测并显式标记。
4. 支持精确行去重与规范化主键近似去重；主键冲突默认隔离或显式留痕，绝不静默丢弃。
5. 输出完整证据链：cleaned_table.{csv,json}、quarantine_rows.csv、change_log.jsonl、
   rules_applied.json、quality_report.{json,md}、run_manifest.json。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, ROUND_HALF_UP, localcontext
from pathlib import Path
from typing import Any

# 允许同目录导入 inspect_inputs
_SCRIPT_DIR = Path(__file__).resolve().parent
if str(_SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_DIR))

from inspect_inputs import (  # noqa: E402
    EURO_DEC_RE,
    INVISIBLE_CHARS_RE,
    INEQUALITY_RE,
    PAREN_NEG_RE,
    SCI_UNICODE_RE,
    SIMPLE_NUM_RE,
    UNCERTAINTY_RE,
    UNICODE_MINUS_CHARS,
    US_THOUSANDS_RE,
    decode_bytes_with_report,
    detect_header_offset,
    sha256_file,
    sniff_delimiter,
)

DEFAULT_SENTINELS = {
    "missing": ["", "na", "n/a", "n.a.", "n.a", "null", "none", "nan", "nr", "n/r", "not reported", "not available", "?", "-", "--", "—", "–", "."],
    "not_detected": ["nd", "n.d.", "n.d", "not detected", "non-detect", "nondetect", "undetected", "未检出", "未检测"],
    "below_detection": ["bdl", "blod", "blq", "<lod", "<loq", "below lod", "below loq", "below detection", "below detection limit", "低于检出限", "低于定量限"],
    "not_applicable": ["n/ap", "nap", "not applicable", "不适用"],
    "sentinel_numeric": ["-999", "-999.0", "-999.00", "-9999", "-9999.0", "-99999", "-99", "-888", "-777", "9999", "9999.0", "99999", "999999"],
}

EMBEDDED_NUM_UNIT_RE = re.compile(
    r"^([+\-−]?\d[\d,.]*(?:[eE][+\-]?\d+)?)\s*([a-zA-Zµμ°%‰/²³^·\-][a-zA-Z0-9µμ°%‰/²³^·\-_]*)$"
)

ROUNDING_MODES = {
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_HALF_UP": ROUND_HALF_UP,
}


def norm_unit_str(unit: str) -> str:
    """仅规范化希腊微符号与空白，保留大小写语义（如 mL vs ml、mg vs Mg）。"""
    u = unit.strip()
    u = u.replace("\u00b5", "u").replace("\u03bc", "u").replace("μ", "u").replace("µ", "u")
    u = INVISIBLE_CHARS_RE.sub("", u)
    return re.sub(r"\s+", "", u)


def build_unit_table(raw_map: dict[str, str | int | float]) -> tuple[dict[tuple[str, str], Decimal], dict[tuple[str, str], Decimal]]:
    exact: dict[tuple[str, str], Decimal] = {}
    lower: dict[tuple[str, str], Decimal] = {}
    for k, v in raw_map.items():
        if "->" not in k:
            continue
        src, dst = k.split("->", 1)
        ns, nd = norm_unit_str(src), norm_unit_str(dst)
        factor = Decimal(str(v))
        exact[(ns, nd)] = factor
        lower[(ns.lower(), nd.lower())] = factor
    return exact, lower


def lookup_unit_factor(
    src_unit: str,
    dst_unit: str,
    exact_map: dict[tuple[str, str], Decimal],
    lower_map: dict[tuple[str, str], Decimal],
) -> tuple[Decimal | None, str]:
    ns, nd = norm_unit_str(src_unit), norm_unit_str(dst_unit)
    if not ns:
        return None, "missing_source_unit"
    if ns == nd:
        return Decimal("1"), "identity"
    if (ns, nd) in exact_map:
        return exact_map[(ns, nd)], "exact_rule"
    if ns.lower() == nd.lower():
        # 例如 mL 与 ml 仅大小写差异，但避免把 Mg 与 mg 误等同
        if ns.lower() in {"mg/l", "ug/l", "ng/l", "g/l", "ug/ml", "ng/ml", "mg/ml", "ml", "l", "ul"}:
            return Decimal("1"), "case_normalized_identity"
    if (ns.lower(), nd.lower()) in lower_map:
        return lower_map[(ns.lower(), nd.lower())], "case_insensitive_rule"
    return None, f"unknown_conversion:{ns}->{nd}"


def format_decimal_exact(d: Decimal, sig_digits: int | None = None, dec_places: int | None = None, rounding: str = "ROUND_HALF_EVEN") -> str:
    rmode = ROUNDING_MODES.get(rounding, ROUND_HALF_EVEN)
    if d == 0:
        d = Decimal("0")
    if dec_places is not None:
        quant = Decimal("1").scaleb(-int(dec_places))
        d = d.quantize(quant, rounding=rmode)
        return format(d, "f")
    if sig_digits is not None:
        with localcontext() as ctx:
            ctx.prec = max(1, int(sig_digits))
            ctx.rounding = rmode
            d = +d
    # 避免科学计数法丢失可读性，同时保留精确小数位（去掉尾部无意义小数零）
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def build_sentinel_lookup(global_cfg: dict[str, Any]) -> dict[str, str]:
    vocab_src = global_cfg.get("sentinel_values") or DEFAULT_SENTINELS
    lookup: dict[str, str] = {}
    for cat, items in vocab_src.items():
        for item in items:
            lookup[unicodedata.normalize("NFKC", str(item)).strip().lower()] = cat
    return lookup


def classify_sentinel(raw: str, lookup: dict[str, str], extra_numeric_sentinels: list[str] | None = None) -> tuple[str | None, str]:
    if raw == "":
        return "empty", ""
    if raw.strip() == "":
        return "whitespace_only", raw
    norm = unicodedata.normalize("NFKC", raw).strip().lower()
    if extra_numeric_sentinels:
        extra_set = {unicodedata.normalize("NFKC", str(x)).strip().lower() for x in extra_numeric_sentinels}
        if norm in extra_set:
            return "sentinel_numeric", raw.strip()
    if norm in lookup:
        return lookup[norm], raw.strip()
    return None, raw


def normalize_text(raw: str, strip_ws: bool = True, strip_inv: bool = True, collapse_ws: bool = False, nfkc: bool = False) -> str:
    s = raw
    if nfkc:
        s = unicodedata.normalize("NFKC", s)
    if strip_inv:
        s = INVISIBLE_CHARS_RE.sub(" " if collapse_ws else "", s)
    if strip_ws:
        s = s.strip()
    if collapse_ws:
        s = re.sub(r"\s+", " ", s)
    return s


def parse_decimal_strict(
    raw: str,
    col_cfg: dict[str, Any],
    unit_override: str | None = None,
) -> dict[str, Any]:
    """严格解析科研数值（Decimal 精确），返回 value / unit / status / flags / note。"""
    flags: list[str] = []
    s = raw
    if INVISIBLE_CHARS_RE.search(s):
        flags.append("stripped_invisible")
        s = INVISIBLE_CHARS_RE.sub("", s)
    s = s.strip()
    if any("\uff01" <= ch <= "\uff5e" for ch in s):
        flags.append("nfkc_fullwidth")
        s = unicodedata.normalize("NFKC", s)
    if col_cfg.get("parse_unicode_minus", True) and any(ch in s for ch in UNICODE_MINUS_CHARS):
        flags.append("unicode_minus")
        for ch in UNICODE_MINUS_CHARS:
            s = s.replace(ch, "-")

    # 百分号处理
    if s.endswith("%"):
        mode = col_cfg.get("parse_percent_as", "preserve")
        inner = s[:-1].strip().replace(",", "")
        if SIMPLE_NUM_RE.match(inner):
            d = Decimal(inner)
            if mode == "strip":
                return {"ok": True, "decimal": d, "status": "cleaned_percent_stripped", "flags": flags + ["percent_stripped"], "extracted_unit": "%", "note": "剥离百分号，保留百分数数值"}
            if mode == "fraction":
                return {"ok": True, "decimal": d / Decimal("100"), "status": "cleaned_percent_fraction", "flags": flags + ["percent_to_fraction"], "extracted_unit": "fraction", "note": "百分数除以 100 转为小数"}
            return {"ok": False, "preserved": raw.strip(), "status": "percent_preserved", "flags": flags + ["percent_preserved"], "extracted_unit": "%", "note": "未指定换算策略，保留原百分号表达式"}

    # 检出限/不等式表达式（绝不静默去符号）
    m_ineq = INEQUALITY_RE.match(s)
    if m_ineq:
        op, num_str, tail_unit = m_ineq.group(1), m_ineq.group(2), m_ineq.group(3).strip()
        return {
            "ok": False,
            "preserved": s,
            "status": f"censored_bound:{op}",
            "flags": flags + ["censored_bound"],
            "extracted_unit": tail_unit or unit_override,
            "note": f"删失/不等式数值（{op}{num_str}），拒绝静默剥离不等号或填补为常数",
        }

    # ± 不确定度表达式（如文献汇总表常见均值±SD）
    m_unc = UNCERTAINTY_RE.match(s)
    if m_unc:
        return {
            "ok": False,
            "preserved": s,
            "status": "uncertainty_expression",
            "flags": flags + ["uncertainty_expression"],
            "extracted_unit": m_unc.group(3).strip() or unit_override,
            "note": "含 ± 不确定度表达式，需按工单决定拆分均值/不确定度列或保留原文",
        }

    # 括号负数 (12.3)
    m_paren = PAREN_NEG_RE.match(s)
    if m_paren:
        if col_cfg.get("parse_parenthesized_negative", False):
            s = "-" + m_paren.group(1)
            flags.append("parenthesized_negative")
        else:
            return {
                "ok": False,
                "preserved": raw.strip(),
                "status": "parse_failed:parenthesized_negative",
                "flags": flags + ["parenthesized_negative"],
                "extracted_unit": unit_override,
                "note": "检测到括号负数但规则未开启 parse_parenthesized_negative，已保留原值",
            }

    # Unicode 科学计数法 1.2×10^-3
    extracted_unit = unit_override
    m_sci = SCI_UNICODE_RE.match(s)
    if m_sci:
        mantissa = m_sci.group(1).replace(",", ".")
        exp = m_sci.group(2)
        if m_sci.group(3).strip():
            extracted_unit = m_sci.group(3).strip()
        s = f"{mantissa}E{exp}"
        flags.append("unicode_scientific_notation")

    # 内嵌单位 12.5 mg/L
    if not SIMPLE_NUM_RE.match(s) and not US_THOUSANDS_RE.match(s) and not EURO_DEC_RE.match(s):
        m_unit = EMBEDDED_NUM_UNIT_RE.match(s)
        if m_unit and col_cfg.get("allow_embedded_unit", True):
            s = m_unit.group(1)
            extracted_unit = m_unit.group(2).strip()
            flags.append("extracted_embedded_unit")

    dec_fmt = col_cfg.get("decimal_format", "auto")
    if dec_fmt == "european" or (dec_fmt == "auto" and EURO_DEC_RE.match(s) and not US_THOUSANDS_RE.match(s)):
        s_conv = s.replace(".", "").replace(",", ".")
        if s_conv != s:
            flags.append("european_decimal_comma")
            s = s_conv
    elif dec_fmt == "us" or (dec_fmt == "auto" and US_THOUSANDS_RE.match(s)):
        s_conv = s.replace(",", "")
        if s_conv != s:
            flags.append("thousands_comma")
            s = s_conv

    if not SIMPLE_NUM_RE.match(s):
        return {
            "ok": False,
            "preserved": raw.strip(),
            "status": "parse_failed",
            "flags": flags + ["non_numeric_string"],
            "extracted_unit": extracted_unit,
            "note": f"无法严格解析为数值: {raw!r}",
        }

    try:
        d = Decimal(s)
    except InvalidOperation:
        return {
            "ok": False,
            "preserved": raw.strip(),
            "status": "parse_failed",
            "flags": flags + ["decimal_invalid"],
            "extracted_unit": extracted_unit,
            "note": f"Decimal 解析失败: {raw!r}",
        }

    if not d.is_finite():
        return {
            "ok": False,
            "preserved": raw.strip(),
            "status": "parse_failed:non_finite",
            "flags": flags + ["non_finite"],
            "extracted_unit": extracted_unit,
            "note": "非有限数值（NaN/Inf）",
        }

    status = "valid_zero" if d == 0 else "valid"
    if flags:
        status = "cleaned_zero" if d == 0 else "cleaned"
    return {"ok": True, "decimal": d, "status": status, "flags": flags, "extracted_unit": extracted_unit, "note": ""}


def parse_date_strict(raw: str, col_cfg: dict[str, Any]) -> dict[str, Any]:
    s = normalize_text(raw, strip_ws=True, strip_inv=True, collapse_ws=True, nfkc=True)
    out_fmt = col_cfg.get("output_format", "%Y-%m-%d")
    input_formats = col_cfg.get("input_formats") or [
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%SZ",
        "%d-%b-%Y",
        "%d %b %Y",
        "%b %d, %Y",
        "%B %d, %Y",
        "%Y%m%d",
    ]
    for fmt in input_formats:
        try:
            dt = datetime.strptime(s, fmt)
            return {
                "ok": True,
                "value": dt.strftime(out_fmt),
                "status": "valid" if s == dt.strftime(out_fmt) else "cleaned_date",
                "note": f"matched_format={fmt}",
            }
        except ValueError:
            continue

    # 检测 DD/MM/YYYY vs MM/DD/YYYY 歧义
    m = re.match(r"^(\d{1,2})([/\-])(\d{1,2})\2(\d{4})$", s)
    if m:
        a, sep, b, yr = int(m.group(1)), m.group(2), int(m.group(3)), int(m.group(4))
        ambig_mode = col_cfg.get("ambiguous_slash_order", "error")
        if a <= 12 and b <= 12 and a != b:
            if ambig_mode == "dmy":
                try:
                    dt = datetime(yr, b, a)
                    return {"ok": True, "value": dt.strftime(out_fmt), "status": "cleaned_date_dmy", "note": "按配置 dmy 消歧"}
                except ValueError:
                    pass
            elif ambig_mode == "mdy":
                try:
                    dt = datetime(yr, a, b)
                    return {"ok": True, "value": dt.strftime(out_fmt), "status": "cleaned_date_mdy", "note": "按配置 mdy 消歧"}
                except ValueError:
                    pass
            return {"ok": False, "value": s, "status": "date_ambiguous", "note": f"日期日/月存在歧义 ({s})，拒绝猜测"}
        # 若其中一个 > 12，则可无歧义判定
        if a > 12 and b <= 12:
            try:
                dt = datetime(yr, b, a)
                return {"ok": True, "value": dt.strftime(out_fmt), "status": "cleaned_date_inferred_dmy", "note": "首段>12，无歧义判定为 DD/MM/YYYY"}
            except ValueError:
                pass
        if b > 12 and a <= 12:
            try:
                dt = datetime(yr, a, b)
                return {"ok": True, "value": dt.strftime(out_fmt), "status": "cleaned_date_inferred_mdy", "note": "中段>12，无歧义判定为 MM/DD/YYYY"}
            except ValueError:
                pass

    return {"ok": False, "value": s, "status": "date_parse_failed", "note": f"无法按已知格式解析日期: {s!r}"}


def make_dedup_key(row: dict[str, str], pk_cols: list[str], norm_cfg: dict[str, Any]) -> tuple[str, ...]:
    parts: list[str] = []
    for c in pk_cols:
        v = row.get(c, "")
        if norm_cfg.get("unicode_nfkc", True):
            v = unicodedata.normalize("NFKC", v)
        if norm_cfg.get("strip_whitespace", True):
            v = INVISIBLE_CHARS_RE.sub(" ", v).strip()
        if norm_cfg.get("collapse_internal_whitespace", True):
            v = re.sub(r"\s+", " ", v)
        if norm_cfg.get("lowercase", True):
            v = v.lower()
        if norm_cfg.get("strip_punctuation", False):
            v = re.sub(r"[^\w\s]", "", v)
        parts.append(v)
    return tuple(parts)


def run_cleaning(rules_path: Path, out_dir_override: Path | None = None, input_override: Path | None = None) -> dict[str, Any]:
    rules = json.loads(rules_path.read_text(encoding="utf-8"))
    inp_cfg = rules.get("input", {})
    out_cfg = rules.get("output", {})
    glob_cfg = rules.get("global_cleaning", {})
    col_cfgs = rules.get("columns", {})
    header_map = rules.get("header_mapping", {})
    dedup_cfg = rules.get("deduplication", {})
    qc_cfg = rules.get("quality_checks", {})

    input_path = input_override or Path(inp_cfg["path"])
    if not input_path.is_absolute() and not input_path.exists():
        candidate = rules_path.parent / inp_cfg["path"]
        if candidate.exists():
            input_path = candidate
    if not input_path.exists():
        raise FileNotFoundError(f"输入文件不存在: {input_path}")

    out_dir = out_dir_override or Path(out_cfg.get("dir", "./output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    # 安全防护：绝不允许把输出目录直接设成输入文件所在文件
    if out_dir.resolve() == input_path.resolve():
        raise ValueError("安全检查失败：输出路径不能覆盖输入文件。")

    input_sha256 = sha256_file(input_path)
    expected_sha = inp_cfg.get("expected_sha256")
    if expected_sha and expected_sha.lower() != input_sha256.lower():
        raise ValueError(f"输入文件 SHA256 不匹配！expected={expected_sha} actual={input_sha256}")

    raw_bytes = input_path.read_bytes()
    if inp_cfg.get("encoding", "auto") == "auto":
        dec = decode_bytes_with_report(raw_bytes)
        text = dec["text"]
        used_encoding = dec["encoding"]
        decode_warnings = list(dec["warnings"])
    else:
        used_encoding = inp_cfg["encoding"]
        text = raw_bytes.decode(used_encoding, errors="strict")
        decode_warnings = []

    if inp_cfg.get("delimiter", "auto") == "auto":
        delimiter, _ = sniff_delimiter(text, input_path.suffix.lower())
    else:
        delimiter = inp_cfg["delimiter"]

    all_rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    warnings: list[str] = list(decode_warnings)
    if not all_rows:
        # 空表优雅处理
        headers = []
        preamble_rows = []
        data_rows_raw = []
        header_idx = 0
        warnings.append("empty_table")
    else:
        h_setting = inp_cfg.get("header_row_1based", "auto")
        if h_setting == "auto":
            header_idx, off_notes = detect_header_offset(all_rows)
            warnings.extend(off_notes)
        else:
            header_idx = max(0, int(h_setting) - 1)
        preamble_rows = all_rows[:header_idx] if inp_cfg.get("drop_preamble_rows", True) else []
        headers_raw = all_rows[header_idx]
        data_rows_raw = all_rows[header_idx + 1 :]

        # 规范化并消歧列名
        seen_names: Counter[str] = Counter()
        headers = []
        for idx, rh in enumerate(headers_raw):
            clean_h = normalize_text(rh.lstrip("\ufeff"), strip_ws=True, strip_inv=True, collapse_ws=True)
            mapped = header_map.get(rh, header_map.get(clean_h, clean_h))
            if not mapped:
                mapped = f"__unnamed_col_{idx}"
                warnings.append(f"unnamed_column_at_{idx}")
            seen_names[mapped] += 1
            if seen_names[mapped] > 1:
                new_name = f"{mapped}__dup{seen_names[mapped]}"
                warnings.append(f"duplicate_header_renamed:{mapped}->{new_name}")
                headers.append(new_name)
            else:
                headers.append(mapped)

    sentinel_lookup = build_sentinel_lookup(glob_cfg)
    exact_units, lower_units = build_unit_table(rules.get("unit_conversions", {}))
    preserve_raw = bool(out_cfg.get("preserve_raw_columns", True))
    raw_suffix = out_cfg.get("raw_column_suffix", "__raw")
    status_suffix = out_cfg.get("status_column_suffix", "__qc_status")
    never_impute = bool(glob_cfg.get("never_impute_missing", True))

    change_log: list[dict[str, Any]] = []
    quarantine_rows: list[dict[str, Any]] = []
    cleaned_records: list[dict[str, Any]] = []
    col_stats: dict[str, Counter[str]] = {c: Counter() for c in headers}
    col_unit_summary: dict[str, Counter[str]] = {c: Counter() for c in headers}

    blank_rows_dropped: list[int] = []
    ragged_rows_count = 0
    total_input_data_rows = len(data_rows_raw)

    # 第一遍：行级结构检查 + 列级清洗与质控
    for offset, raw_row in enumerate(data_rows_raw):
        src_line = header_idx + 2 + offset
        if not any(c.strip() for c in raw_row):
            if inp_cfg.get("drop_fully_blank_rows", True):
                blank_rows_dropped.append(src_line)
                change_log.append({
                    "source_line_1based": src_line,
                    "column": "__row__",
                    "action": "drop_blank_row",
                    "reason": "fully_blank_row",
                    "old_value": delimiter.join(raw_row),
                    "new_value": None,
                })
                continue

        if headers and len(raw_row) != len(headers):
            policy = inp_cfg.get("ragged_row_policy", "quarantine")
            ragged_rows_count += 1
            if policy == "quarantine":
                quarantine_rows.append({
                    "source_line_1based": src_line,
                    "quarantine_reason": f"ragged_row:actual={len(raw_row)},expected={len(headers)}",
                    "raw_record_json": json.dumps(raw_row, ensure_ascii=False),
                })
                change_log.append({
                    "source_line_1based": src_line,
                    "column": "__row__",
                    "action": "quarantine_row",
                    "reason": "ragged_row",
                    "old_value": json.dumps(raw_row, ensure_ascii=False),
                    "new_value": None,
                })
                continue
            # pad_or_truncate 模式显式记录
            padded = raw_row + [""] * max(0, len(headers) - len(raw_row))
            if len(padded) > len(headers):
                warnings.append(f"truncated_extra_cols_line_{src_line}")
            raw_row = padded[: len(headers)]

        raw_dict = {headers[i]: raw_row[i] for i in range(len(headers))}
        out_row: dict[str, Any] = {"__source_line": src_line}
        row_quarantine_reasons: list[str] = []
        unit_col_targets: dict[str, set[str]] = defaultdict(set)

        for col in headers:
            raw_val = raw_dict[col]
            ccfg = col_cfgs.get(col, {})
            ctype = ccfg.get("type", "string")
            extra_num_sentinels = ccfg.get("sentinel_numeric_override")

            col_stats[col]["total_rows_seen"] += 1
            miss_cat, _ = classify_sentinel(raw_val, sentinel_lookup, extra_num_sentinels)

            if miss_cat is not None:
                # 缺失 / 未检出 / 低于检出限 / 哨兵值：绝不填补，统一输出空值并保留语义标签
                out_row[col] = ""
                status = f"{miss_cat}" if miss_cat in ("empty", "whitespace_only") else f"{miss_cat}:{raw_val.strip()}"
                col_stats[col][f"missing_cat:{miss_cat}"] += 1
                if miss_cat == "sentinel_numeric":
                    col_stats[col]["sentinel_converted_to_null"] += 1
                if raw_val != "" or miss_cat != "empty":
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": "classify_missing_no_impute",
                        "reason": miss_cat,
                        "old_value": raw_val,
                        "new_value": "",
                    })
                if preserve_raw:
                    out_row[f"{col}{raw_suffix}"] = raw_val
                    out_row[f"{col}{status_suffix}"] = status
                continue

            if ctype in ("decimal", "float", "integer", "number"):
                unit_col = ccfg.get("unit_column")
                row_unit = raw_dict.get(unit_col, "").strip() if unit_col and unit_col in raw_dict else ccfg.get("source_unit")
                parsed = parse_decimal_strict(raw_val, ccfg, unit_override=row_unit)

                if not parsed["ok"]:
                    preserved = parsed["preserved"]
                    status = parsed["status"]
                    out_row[col] = "" if status.startswith("parse_failed") and ccfg.get("null_on_parse_fail", False) else preserved
                    col_stats[col][f"status:{status}"] += 1
                    col_stats[col]["parse_or_special_non_numeric"] += 1
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": "flag_non_numeric_preserved",
                        "reason": status,
                        "old_value": raw_val,
                        "new_value": out_row[col],
                        "note": parsed.get("note", ""),
                    })
                    if preserve_raw:
                        out_row[f"{col}{raw_suffix}"] = raw_val
                        out_row[f"{col}{status_suffix}"] = status
                    continue

                dval: Decimal = parsed["decimal"]
                status = parsed["status"]
                notes: list[str] = []
                if parsed["flags"]:
                    col_stats[col]["format_normalized"] += 1
                    notes.extend(parsed["flags"])

                # 单位换算
                target_unit = ccfg.get("target_unit")
                src_unit = parsed.get("extracted_unit") or row_unit
                old_unit = src_unit
                if target_unit:
                    factor, match_kind = lookup_unit_factor(src_unit or "", target_unit, exact_units, lower_units)
                    if factor is None:
                        col_stats[col]["unit_conversion_failed"] += 1
                        strict_u = ccfg.get("unit_conversion_strict", True)
                        status = f"unit_error:{match_kind}"
                        notes.append(match_kind)
                        if strict_u:
                            row_quarantine_reasons.append(f"{col}:{status}")
                        out_val_str = format_decimal_exact(dval)
                    else:
                        if factor != Decimal("1"):
                            dval = dval * factor
                            col_stats[col]["unit_converted"] += 1
                            status = "unit_converted" if dval != 0 else "unit_converted_zero"
                            notes.append(f"unit:{norm_unit_str(src_unit or '')}->{norm_unit_str(target_unit)} (*{factor})")
                        col_unit_summary[col][f"{norm_unit_str(src_unit or '')}->{norm_unit_str(target_unit)}"] += 1
                        out_val_str = format_decimal_exact(
                            dval,
                            sig_digits=ccfg.get("significant_digits"),
                            dec_places=ccfg.get("decimal_places"),
                            rounding=ccfg.get("rounding", "ROUND_HALF_EVEN"),
                        )
                        if unit_col and unit_col in raw_dict and col_cfgs.get(unit_col, {}).get("rewrite_to_target_unit", True):
                            unit_col_targets[unit_col].add(target_unit)
                else:
                    out_val_str = format_decimal_exact(
                        dval,
                        sig_digits=ccfg.get("significant_digits"),
                        dec_places=ccfg.get("decimal_places"),
                        rounding=ccfg.get("rounding", "ROUND_HALF_EVEN"),
                    )

                # 物理范围 / 质控检查
                pmin = ccfg.get("physical_min")
                pmax = ccfg.get("physical_max")
                out_of_range = False
                if pmin is not None and dval < Decimal(str(pmin)):
                    out_of_range = True
                    notes.append(f"below_physical_min({pmin})")
                if pmax is not None and dval > Decimal(str(pmax)):
                    out_of_range = True
                    notes.append(f"above_physical_max({pmax})")

                if out_of_range:
                    col_stats[col]["qc_out_of_range"] += 1
                    action = ccfg.get("outlier_action", "flag")
                    rationale = ccfg.get("outlier_rationale", "物理上下限质控越界")
                    if action == "flag":
                        status = f"qc_out_of_range"
                    elif action == "nullify":
                        if never_impute:
                            out_val_str = ""
                            status = "qc_out_of_range_nullified"
                    elif action == "quarantine_row":
                        status = "qc_out_of_range_quarantined"
                        row_quarantine_reasons.append(f"{col}:out_of_range({dval})")
                    elif action == "cap":
                        if pmin is not None and dval < Decimal(str(pmin)):
                            dval = Decimal(str(pmin))
                        if pmax is not None and dval > Decimal(str(pmax)):
                            dval = Decimal(str(pmax))
                        out_val_str = format_decimal_exact(dval, ccfg.get("significant_digits"), ccfg.get("decimal_places"), ccfg.get("rounding", "ROUND_HALF_EVEN"))
                        status = "qc_capped"
                    notes.append(f"outlier_action={action} ({rationale})")

                if dval == 0 and "unit_error" not in status and not out_of_range:
                    col_stats[col]["true_zero"] += 1
                elif "unit_error" not in status:
                    col_stats[col]["valid_numeric"] += 1

                if out_val_str != raw_val or notes:
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": status,
                        "reason": "; ".join(notes) if notes else "normalized",
                        "old_value": raw_val,
                        "new_value": out_val_str,
                        "old_unit": old_unit,
                        "new_unit": target_unit or old_unit,
                    })

                out_row[col] = out_val_str
                if preserve_raw:
                    out_row[f"{col}{raw_suffix}"] = raw_val
                    out_row[f"{col}{status_suffix}"] = status

            elif ctype == "date":
                dp = parse_date_strict(raw_val, ccfg)
                out_row[col] = dp["value"]
                status = dp["status"]
                if dp["ok"]:
                    col_stats[col]["valid_date"] += 1
                    if status != "valid":
                        col_stats[col]["format_normalized"] += 1
                else:
                    col_stats[col][f"status:{status}"] += 1
                if dp["value"] != raw_val or not dp["ok"]:
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": status,
                        "reason": dp["note"],
                        "old_value": raw_val,
                        "new_value": dp["value"],
                    })
                if preserve_raw:
                    out_row[f"{col}{raw_suffix}"] = raw_val
                    out_row[f"{col}{status_suffix}"] = status

            elif ctype == "boolean":
                norm_b = normalize_text(raw_val, strip_ws=True, strip_inv=True, collapse_ws=True, nfkc=True).lower()
                if norm_b in {"true", "1", "yes", "y", "t", "是"}:
                    val_b, status = "true", "valid" if raw_val == "true" else "cleaned_bool"
                elif norm_b in {"false", "0", "no", "n", "f", "否"}:
                    val_b, status = "false", "valid" if raw_val == "false" else "cleaned_bool"
                else:
                    val_b, status = raw_val.strip(), "bool_parse_failed"
                out_row[col] = val_b
                col_stats[col]["valid_bool" if status != "bool_parse_failed" else "status:bool_parse_failed"] += 1
                if val_b != raw_val or status == "bool_parse_failed":
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": status,
                        "reason": "boolean_normalization",
                        "old_value": raw_val,
                        "new_value": val_b,
                    })
                if preserve_raw:
                    out_row[f"{col}{raw_suffix}"] = raw_val
                    out_row[f"{col}{status_suffix}"] = status

            else:
                # string / category
                s_val = normalize_text(
                    raw_val,
                    strip_ws=ccfg.get("strip_whitespace", glob_cfg.get("strip_whitespace", True)),
                    strip_inv=glob_cfg.get("strip_invisible_chars", True),
                    collapse_ws=ccfg.get("collapse_internal_whitespace", glob_cfg.get("collapse_internal_whitespace", False)),
                    nfkc=ccfg.get("unicode_nfkc", glob_cfg.get("unicode_nfkc", False)),
                )
                case_mode = ccfg.get("normalize_case")
                if case_mode == "upper":
                    s_val = s_val.upper()
                elif case_mode == "lower":
                    s_val = s_val.lower()
                elif case_mode == "title":
                    s_val = s_val.title()

                val_map = ccfg.get("value_map") or {}
                mapped_note = ""
                if s_val in val_map:
                    mapped_note = f"value_map:{s_val}->{val_map[s_val]}"
                    s_val = str(val_map[s_val])
                else:
                    # 忽略大小写与微符号匹配值映射
                    for mk, mv in val_map.items():
                        if norm_unit_str(mk).lower() == norm_unit_str(s_val).lower():
                            mapped_note = f"value_map_norm:{s_val}->{mv}"
                            s_val = str(mv)
                            break

                status = "valid" if s_val == raw_val else "cleaned_text"
                allowed = ccfg.get("allowed_values")
                if allowed is not None and s_val not in allowed:
                    status = "invalid_category"
                    col_stats[col]["invalid_category"] += 1
                    mapped_note = f"not_in_allowed_values:{s_val}"
                else:
                    col_stats[col]["valid_text"] += 1

                if s_val != raw_val:
                    col_stats[col]["format_normalized"] += 1
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": status,
                        "reason": mapped_note or "text_normalization",
                        "old_value": raw_val,
                        "new_value": s_val,
                    })
                elif status == "invalid_category":
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": status,
                        "reason": mapped_note,
                        "old_value": raw_val,
                        "new_value": s_val,
                    })

                out_row[col] = s_val
                if preserve_raw:
                    out_row[f"{col}{raw_suffix}"] = raw_val
                    out_row[f"{col}{status_suffix}"] = status

        # 单位列同步更新为目标标准单位（保留 __raw 与变更记录），避免已换算行因单位写法不同误触发主键冲突
        for ucol, targets in unit_col_targets.items():
            if len(targets) == 1:
                new_u = next(iter(targets))
                old_u_cur = str(out_row.get(ucol, ""))
                if old_u_cur != new_u:
                    out_row[ucol] = new_u
                    col_stats[ucol]["format_normalized"] += 1
                    if preserve_raw:
                        out_row[f"{ucol}{status_suffix}"] = "unit_standardized"
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": ucol,
                        "action": "unit_standardized",
                        "reason": "synced_with_converted_metric_target_unit",
                        "old_value": raw_dict.get(ucol, old_u_cur),
                        "new_value": new_u,
                    })
            elif len(targets) > 1:
                warnings.append(f"shared_unit_col_conflicting_targets:{ucol}:line_{src_line}")

        if row_quarantine_reasons:
            quarantine_rows.append({
                "source_line_1based": src_line,
                "quarantine_reason": "; ".join(row_quarantine_reasons),
                "raw_record_json": json.dumps(raw_dict, ensure_ascii=False),
            })
            change_log.append({
                "source_line_1based": src_line,
                "column": "__row__",
                "action": "quarantine_row",
                "reason": "; ".join(row_quarantine_reasons),
                "old_value": json.dumps(raw_dict, ensure_ascii=False),
                "new_value": None,
            })
            continue

        cleaned_records.append(out_row)

    # 第二遍：精确去重与主键近似去重
    duplicate_groups_report: list[dict[str, Any]] = []
    dedup_removed_count = 0
    dedup_conflict_quarantined_count = 0
    if dedup_cfg.get("enabled", True) and cleaned_records:
        pk_cols = dedup_cfg.get("primary_key") or []
        norm_cfg = dedup_cfg.get("key_normalization") or {}
        exact_policy = dedup_cfg.get("exact_row_policy", "keep_first")
        conflict_policy = dedup_cfg.get("key_conflict_policy", "quarantine_conflicts")

        # 2a. 全字段（清洗后核心列）完全相同去重
        if exact_policy in ("keep_first", "keep_last"):
            seen_exact: dict[tuple[str, ...], int] = {}
            keep_flags = [True] * len(cleaned_records)
            for idx, rec in enumerate(cleaned_records):
                sig = tuple(str(rec.get(c, "")) for c in headers)
                if sig in seen_exact:
                    if exact_policy == "keep_first":
                        keep_flags[idx] = False
                        dropped = rec
                        kept_line = cleaned_records[seen_exact[sig]]["__source_line"]
                    else:
                        prev = seen_exact[sig]
                        keep_flags[prev] = False
                        dropped = cleaned_records[prev]
                        kept_line = rec["__source_line"]
                        seen_exact[sig] = idx
                    dedup_removed_count += 1
                    quarantine_rows.append({
                        "source_line_1based": dropped["__source_line"],
                        "quarantine_reason": f"exact_duplicate_of_line_{kept_line}",
                        "raw_record_json": json.dumps({c: dropped.get(c, "") for c in headers}, ensure_ascii=False),
                    })
                    change_log.append({
                        "source_line_1based": dropped["__source_line"],
                        "column": "__row__",
                        "action": "dedup_exact_removed",
                        "reason": f"exact_duplicate_of_line_{kept_line}",
                        "old_value": json.dumps({c: dropped.get(c, "") for c in headers}, ensure_ascii=False),
                        "new_value": None,
                    })
                else:
                    seen_exact[sig] = idx
            cleaned_records = [r for r, k in zip(cleaned_records, keep_flags) if k]

        # 2b. 真实主键规范化近似去重
        if pk_cols:
            missing_pk_cols = [c for c in pk_cols if c not in headers]
            if missing_pk_cols:
                warnings.append(f"dedup_primary_key_missing_cols={missing_pk_cols}")
            else:
                groups: dict[tuple[str, ...], list[int]] = defaultdict(list)
                for idx, rec in enumerate(cleaned_records):
                    k = make_dedup_key({c: str(rec.get(c, "")) for c in headers}, pk_cols, norm_cfg)
                    # 主键全空不强行合并，避免把缺失主键误判为同一条
                    if all(part == "" for part in k):
                        continue
                    groups[k].append(idx)

                drop_indices: set[int] = set()
                for key_tuple, idxs in groups.items():
                    if len(idxs) <= 1:
                        continue
                    non_pk = [c for c in headers if c not in pk_cols]
                    # 比较非主键列是否存在实质冲突
                    distinct_payloads = {
                        tuple(normalize_text(str(cleaned_records[i].get(c, "")), True, True, True, True) for c in non_pk)
                        for i in idxs
                    }
                    src_lines = [cleaned_records[i]["__source_line"] for i in idxs]
                    if len(distinct_payloads) == 1:
                        chosen = idxs[0] if dedup_cfg.get("completeness_tiebreaker", "first") == "first" else idxs[-1]
                        for i in idxs:
                            if i != chosen:
                                drop_indices.add(i)
                                dedup_removed_count += 1
                                quarantine_rows.append({
                                    "source_line_1based": cleaned_records[i]["__source_line"],
                                    "quarantine_reason": f"pk_normalized_duplicate_of_line_{cleaned_records[chosen]['__source_line']}",
                                    "raw_record_json": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                })
                                change_log.append({
                                    "source_line_1based": cleaned_records[i]["__source_line"],
                                    "column": "__row__",
                                    "action": "dedup_pk_removed",
                                    "reason": f"pk_normalized_duplicate_key={list(key_tuple)}",
                                    "old_value": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                    "new_value": None,
                                })
                        duplicate_groups_report.append({
                            "primary_key": list(key_tuple),
                            "source_lines": src_lines,
                            "conflict": False,
                            "resolution": f"kept_line_{cleaned_records[chosen]['__source_line']}",
                        })
                    else:
                        # 存在数值/字段冲突
                        if conflict_policy == "quarantine_conflicts":
                            for i in idxs:
                                drop_indices.add(i)
                                dedup_conflict_quarantined_count += 1
                                quarantine_rows.append({
                                    "source_line_1based": cleaned_records[i]["__source_line"],
                                    "quarantine_reason": f"pk_conflict_group:{'|'.join(key_tuple)}",
                                    "raw_record_json": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                })
                                change_log.append({
                                    "source_line_1based": cleaned_records[i]["__source_line"],
                                    "column": "__row__",
                                    "action": "quarantine_pk_conflict",
                                    "reason": f"conflicting_non_pk_values_key={list(key_tuple)}",
                                    "old_value": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                    "new_value": None,
                                })
                            resolution = "quarantined_all_for_review"
                        elif conflict_policy == "keep_most_complete":
                            scored = sorted(
                                idxs,
                                key=lambda i: sum(1 for c in non_pk if str(cleaned_records[i].get(c, "")).strip() != ""),
                                reverse=True,
                            )
                            chosen = scored[0]
                            for i in idxs:
                                if i != chosen:
                                    drop_indices.add(i)
                                    dedup_removed_count += 1
                                    quarantine_rows.append({
                                        "source_line_1based": cleaned_records[i]["__source_line"],
                                        "quarantine_reason": f"pk_conflict_dropped_for_most_complete_line_{cleaned_records[chosen]['__source_line']}",
                                        "raw_record_json": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                    })
                                    change_log.append({
                                        "source_line_1based": cleaned_records[i]["__source_line"],
                                        "column": "__row__",
                                        "action": "dedup_pk_conflict_removed",
                                        "reason": f"keep_most_complete_line_{cleaned_records[chosen]['__source_line']}",
                                        "old_value": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                        "new_value": None,
                                    })
                            resolution = f"kept_most_complete_line_{cleaned_records[chosen]['__source_line']}"
                        else:
                            # flag_only
                            resolution = "flagged_all_kept"
                        duplicate_groups_report.append({
                            "primary_key": list(key_tuple),
                            "source_lines": src_lines,
                            "conflict": True,
                            "resolution": resolution,
                        })

                if drop_indices:
                    cleaned_records = [r for i, r in enumerate(cleaned_records) if i not in drop_indices]

    # 输出列顺序
    out_columns: list[str] = []
    for c in headers:
        out_columns.append(c)
        if preserve_raw:
            out_columns.append(f"{c}{raw_suffix}")
            out_columns.append(f"{c}{status_suffix}")

    table_filename = out_cfg.get("table_filename", "cleaned_table.csv")
    json_table_filename = Path(table_filename).with_suffix(".json").name
    quarantine_filename = out_cfg.get("quarantine_filename", "quarantine_rows.csv")
    csv_encoding = "utf-8-sig" if out_cfg.get("emit_utf8_bom", False) else "utf-8"

    cleaned_csv_path = out_dir / table_filename
    with cleaned_csv_path.open("w", encoding=csv_encoding, newline="") as f:
        writer = csv.DictWriter(f, fieldnames=out_columns, extrasaction="ignore")
        writer.writeheader()
        for rec in cleaned_records:
            writer.writerow({k: rec.get(k, "") for k in out_columns})

    cleaned_json_path = out_dir / json_table_filename
    json_rows = []
    for rec in cleaned_records:
        jr: dict[str, Any] = {"__source_line": rec["__source_line"]}
        for k in out_columns:
            v = rec.get(k, "")
            if k in headers and v == "":
                jr[k] = None
            else:
                jr[k] = v
        json_rows.append(jr)
    cleaned_json_path.write_text(json.dumps(json_rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    quarantine_path = out_dir / quarantine_filename
    with quarantine_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["source_line_1based", "quarantine_reason", "raw_record_json"])
        writer.writeheader()
        writer.writerows(quarantine_rows)

    change_log_path = out_dir / "change_log.jsonl"
    with change_log_path.open("w", encoding="utf-8", newline="\n") as f:
        for ev in change_log:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")

    rules_applied_path = out_dir / "rules_applied.json"
    rules_applied_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 行守恒汇总
    kept_rows = len(cleaned_records)
    quarantined_total = len(quarantine_rows)
    blank_dropped_count = len(blank_rows_dropped)
    row_conservation_ok = (total_input_data_rows == kept_rows + quarantined_total + blank_dropped_count)

    # 质量报告严格从结果与计数直接派生（禁止手写）
    quality_columns: dict[str, Any] = {}
    for c in headers:
        cs = col_stats[c]
        quality_columns[c] = {
            "total_rows_seen": cs["total_rows_seen"],
            "missing_empty": cs["missing_cat:empty"],
            "missing_whitespace": cs["missing_cat:whitespace_only"],
            "missing_token": cs["missing_cat:missing"],
            "not_detected": cs["missing_cat:not_detected"],
            "below_detection": cs["missing_cat:below_detection"],
            "not_applicable": cs["missing_cat:not_applicable"],
            "sentinel_numeric_converted": cs["sentinel_converted_to_null"],
            "true_zero_preserved": cs["true_zero"],
            "valid_numeric": cs["valid_numeric"],
            "format_normalized": cs["format_normalized"],
            "unit_converted": cs["unit_converted"],
            "unit_conversion_failed": cs["unit_conversion_failed"],
            "qc_out_of_range": cs["qc_out_of_range"],
            "parse_or_special_non_numeric": cs["parse_or_special_non_numeric"],
            "invalid_category": cs["invalid_category"],
            "unit_transitions": dict(col_unit_summary[c]),
            "detailed_statuses": dict(cs),
        }

    # 同步统计 cleaned_records 实际空值率，便于与最终产出表 1:1 核对
    final_table_null_counts = {
        c: sum(1 for r in cleaned_records if str(r.get(c, "")) == "") for c in headers
    }

    quality_report = {
        "schema_version": "research-data-cleaning/quality_report/v1",
        "case_id": rules.get("case_id"),
        "input_file": str(input_path),
        "input_sha256": input_sha256,
        "detected_encoding": used_encoding,
        "delimiter_repr": repr(delimiter),
        "preamble_rows_skipped": len(preamble_rows),
        "preamble_preview": preamble_rows[:5],
        "row_accounting": {
            "total_input_data_rows": total_input_data_rows,
            "fully_blank_rows_dropped": blank_dropped_count,
            "ragged_rows_seen": ragged_rows_count,
            "quarantined_and_dedup_rows": quarantined_total,
            "dedup_removed_rows": dedup_removed_count,
            "dedup_conflict_quarantined_rows": dedup_conflict_quarantined_count,
            "kept_cleaned_rows": kept_rows,
            "row_conservation_equation": "total_input_data_rows == kept_cleaned_rows + quarantined_and_dedup_rows + fully_blank_rows_dropped",
            "row_conservation_ok": row_conservation_ok,
        },
        "final_table_shape": {"rows": kept_rows, "canonical_columns": len(headers), "output_columns": len(out_columns)},
        "final_table_null_counts": final_table_null_counts,
        "duplicate_groups": duplicate_groups_report,
        "change_log_event_count": len(change_log),
        "columns": quality_columns,
        "warnings": warnings,
        "imputation_policy": "no_imputation_strict" if never_impute else "configured",
    }

    qr_json_path = out_dir / "quality_report.json"
    qr_json_path.write_text(json.dumps(quality_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 生成 Markdown 质量报告（所有数字直接取自 quality_report 对象）
    md_lines = [
        f"# 数据质量报告（{quality_report['case_id']}）",
        "",
        "## 1. 输入与行守恒核对",
        f"- 输入文件：`{input_path}`",
        f"- 输入 SHA256：`{input_sha256}`",
        f"- 解码方式：`{used_encoding}`，分隔符：`{repr(delimiter)}`",
        f"- 跳过表前说明行：{len(preamble_rows)}",
        f"- 原始数据行：`{total_input_data_rows}` = 保留清洗行 `{kept_rows}` + 隔离/去重行 `{quarantined_total}` + 全空行 `{blank_dropped_count}`（守恒校验：`{row_conservation_ok}`）",
        f"- 去重移除行：`{dedup_removed_count}`；主键冲突隔离行：`{dedup_conflict_quarantined_count}`；列数错位行：`{ragged_rows_count}`",
        f"- 审计日志事件数：`{len(change_log)}`",
        f"- 缺失填补策略：`{quality_report['imputation_policy']}`",
        "",
        "## 2. 字段级问题清单（来自实际执行统计）",
        "",
        "| 列名 | 最终空值 | 空/空白/缺失词 | ND未检出 | <LOD低于检出限 | 哨兵转空 | 真值0保留 | 单位换算 | 单位失败 | 物理越界 | 格式规范 | 非数值/待复核 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for c in headers:
        q = quality_columns[c]
        miss_total = q["missing_empty"] + q["missing_whitespace"] + q["missing_token"]
        md_lines.append(
            f"| `{c}` | {final_table_null_counts[c]} | {miss_total} | {q['not_detected']} | {q['below_detection']} | "
            f"{q['sentinel_numeric_converted']} | {q['true_zero_preserved']} | {q['unit_converted']} | "
            f"{q['unit_conversion_failed']} | {q['qc_out_of_range']} | {q['format_normalized']} | {q['parse_or_special_non_numeric']} |"
        )
    if duplicate_groups_report:
        md_lines.extend(["", "## 3. 重复主键组与处置", ""])
        for g in duplicate_groups_report:
            md_lines.append(f"- 主键 `{g['primary_key']}` | 行号 `{g['source_lines']}` | 冲突=`{g['conflict']}` | 处置=`{g['resolution']}`")
    if warnings:
        md_lines.extend(["", "## 4. 警告与需人工确认项", ""])
        for w in warnings:
            md_lines.append(f"- `{w}`")

    qr_md_path = out_dir / "quality_report.md"
    qr_md_path.write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # 生成可复跑清单
    output_files = {}
    for p in (cleaned_csv_path, cleaned_json_path, quarantine_path, change_log_path, rules_applied_path, qr_json_path, qr_md_path):
        output_files[p.name] = {"size_bytes": p.stat().st_size, "sha256": sha256_file(p)}

    manifest = {
        "schema_version": "research-data-cleaning/manifest/v1",
        "case_id": rules.get("case_id"),
        "executed_at_utc": datetime.now(timezone.utc).isoformat(),
        "python_version": sys.version.split()[0],
        "seed": rules.get("seed", 0),
        "input_file": str(input_path),
        "input_sha256": input_sha256,
        "rules_file": str(rules_path),
        "rules_sha256": sha256_file(rules_path),
        "replay_command": f"python {Path(__file__).name} --rules {rules_applied_path.name} --input {input_path} --out-dir {out_dir}",
        "output_files": output_files,
        "row_conservation_ok": row_conservation_ok,
        "warnings": warnings,
    }
    manifest_path = out_dir / "run_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {"quality_report": quality_report, "manifest": manifest, "out_dir": str(out_dir)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="科研数据清洗确定性执行流水线")
    parser.add_argument("--rules", required=True, help="声明式清洗规则 JSON 路径")
    parser.add_argument("--input", default=None, help="可选：覆盖规则中的 input.path")
    parser.add_argument("--out-dir", default=None, help="可选：覆盖规则中的 output.dir")
    args = parser.parse_args(argv)

    res = run_cleaning(
        Path(args.rules),
        out_dir_override=Path(args.out_dir) if args.out_dir else None,
        input_override=Path(args.input) if args.input else None,
    )
    qr = res["quality_report"]
    ra = qr["row_accounting"]
    print(
        f"[clean] case_id={qr['case_id']} kept={ra['kept_cleaned_rows']} "
        f"quarantined={ra['quarantined_and_dedup_rows']} blank={ra['fully_blank_rows_dropped']} "
        f"conservation={ra['row_conservation_ok']} events={qr['change_log_event_count']} warnings={len(qr['warnings'])}"
    )
    return 0 if ra["row_conservation_ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
