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

from dataclasses import dataclass

from inspect_inputs import (  # noqa: E402
    CONTROL_CHAR_RE,
    DATE_PATTERNS,
    EURO_DEC_RE,
    INVISIBLE_CHARS_RE,
    INEQUALITY_RE,
    INTERVAL_BRACKET_RE,
    MEAN_SD_PAREN_RE,
    PAREN_NEG_RE,
    RANGE_DASH_RE,
    SCI_UNICODE_RE,
    SIMPLE_NUM_RE,
    UNCERTAINTY_RE,
    UNICODE_MINUS_CHARS,
    US_THOUSANDS_RE,
    decode_bytes_with_report,
    detect_header_offset,
    extract_case_id,
    extract_contract_obj,
    extract_contract_keys,
    inspect_directory,
    repair_cell_mojibake,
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


@dataclass(frozen=True)
class AffineRule:
    scale: Decimal | None
    offset: Decimal | None
    kind: str  # "linear" | "affine" | "identity" | "non_affine_blocked"
    note: str = ""


DEFAULT_STANDARD_UNIT_RULES: dict[str, Any] = {
    "g/L->mg/L": "1000",
    "mg/L->mg/L": "1",
    "ug/L->mg/L": "0.001",
    "μg/L->mg/L": "0.001",
    "μg/mL->mg/L": "1",
    "ug/mL->mg/L": "1",
    "ng/mL->mg/L": "0.001",
    "ng/L->mg/L": "0.000001",
    "kg->g": "1000",
    "g->mg": "1000",
    "mg->ug": "1000",
    "mg->g": "0.001",
    "ug->mg": "0.001",
    "L->mL": "1000",
    "mL->L": "0.001",
    "uL->mL": "0.001",
    "mM->uM": "1000",
    "uM->mM": "0.001",
    "uM->nM": "1000",
    "nM->uM": "0.001",
    "mM->nM": "1000000",
    "nM->mM": "0.000001",
    "mol/L->mM": "1000",
    "C->K": {"scale": "1", "offset": "273.15"},
    "°C->K": {"scale": "1", "offset": "273.15"},
    "℃->K": {"scale": "1", "offset": "273.15"},
    "K->C": {"scale": "1", "offset": "-273.15"},
    "K->°C": {"scale": "1", "offset": "-273.15"},
    "pH->H+": {"nonlinear": True, "note": "pH 为对数尺度，拒绝盲做仿射转换"},
    "dB->ratio": {"nonlinear": True, "note": "dB 为对数尺度，拒绝盲做仿射转换"},
}

_UNIT_ALIAS_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^(?:℃|°C|degC|deg\.?C)$", re.IGNORECASE), "C"),
    (re.compile(r"^([a-zA-Z]+)mol/L$"), r"\1M"),
    (re.compile(r"^([a-zA-Z]+)/l$"), r"\1/L"),
    (re.compile(r"^([a-zA-Z]+)/ml$"), r"\1/mL"),
    (re.compile(r"^([a-zA-Z]+)l$"), r"\1L"),
]


def norm_unit_str(unit: str) -> str:
    """规范化科研单位常见别名（保留大小写语义与模糊单位 ppm/ppb 拒绝猜基准）。"""
    u = unit.strip()
    u = u.replace("\u00b5", "u").replace("\u03bc", "u").replace("μ", "u").replace("µ", "u")
    u = u.replace("℃", "C").replace("°C", "C").replace("⁻", "-").replace("¹", "1").replace("²", "2").replace("³", "3")
    u = u.replace("·", " ").replace("•", " ")
    u = CONTROL_CHAR_RE.sub("", u)
    u = INVISIBLE_CHARS_RE.sub(" ", u)
    # 常见指数写法：mg l-1 / mg L^-1 / mg per L -> mg/L
    u = re.sub(r"\s+per\s+", "/", u, flags=re.IGNORECASE)
    u = re.sub(r"\s*([a-zA-Z]+)\s+([a-zA-Z]+)\s*\^?\s*-\s*1$", r"\1/\2", u)
    u = re.sub(r"\s+", "", u)
    # 统一常用摩尔浓度与体积大小写别名（不改变 Mg vs mg、M vs m）
    u = re.sub(r"^([umUnnp]?)(?:mol/L|mol/l)$", lambda m: ("u" if m.group(1) in ("u", "U") else m.group(1)) + "M", u)
    u = re.sub(r"^([kKmunp]?g)/([mMuU]?)[lL]$", lambda m: f"{m.group(1)}/{m.group(2).lower()}L", u)
    if re.match(r"^(?:degC|deg\.?C)$", u, re.IGNORECASE):
        u = "C"
    # 不猜测 ppm / ppb（可能为质量比或体积比）
    return u


def _parse_affine_spec(val: Any) -> AffineRule:
    if isinstance(val, dict):
        if val.get("nonlinear") is True or val.get("affine") is False:
            return AffineRule(None, None, "non_affine_blocked", str(val.get("note", "标记为非线性/非仿射转换，拒绝盲转")))
        scale = Decimal(str(val.get("scale", val.get("factor", "1"))))
        offset = Decimal(str(val.get("offset", "0")))
        kind = "linear" if offset == 0 else "affine"
        return AffineRule(scale, offset, kind, str(val.get("note", "")))
    return AffineRule(Decimal(str(val)), Decimal("0"), "linear")


def build_unit_table(raw_map: dict[str, Any]) -> tuple[dict[tuple[str, str], AffineRule], dict[tuple[str, str], AffineRule]]:
    exact: dict[tuple[str, str], AffineRule] = {}
    lower: dict[tuple[str, str], AffineRule] = {}
    for k, v in raw_map.items():
        if "->" not in k:
            continue
        src, dst = k.split("->", 1)
        ns, nd = norm_unit_str(src), norm_unit_str(dst)
        rule = _parse_affine_spec(v)
        exact[(ns, nd)] = rule
        lower[(ns.lower(), nd.lower())] = rule
    return exact, lower


def lookup_unit_rule(
    src_unit: str,
    dst_unit: str,
    exact_map: dict[tuple[str, str], AffineRule],
    lower_map: dict[tuple[str, str], AffineRule],
) -> tuple[AffineRule | None, str]:
    ns, nd = norm_unit_str(src_unit), norm_unit_str(dst_unit)
    if not ns:
        return None, "missing_source_unit"
    if ns == nd:
        return AffineRule(Decimal("1"), Decimal("0"), "identity"), "identity"
    if (ns, nd) in exact_map:
        rule = exact_map[(ns, nd)]
        return rule, rule.kind if rule.kind == "non_affine_blocked" else "exact_rule"
    if ns.lower() == nd.lower():
        if ns.lower() in {"mg/l", "ug/l", "ng/l", "g/l", "ug/ml", "ng/ml", "mg/ml", "ml", "l", "ul", "%", "°c", "c", "k"}:
            return AffineRule(Decimal("1"), Decimal("0"), "identity"), "case_normalized_identity"
    if (ns.lower(), nd.lower()) in lower_map:
        rule = lower_map[(ns.lower(), nd.lower())]
        return rule, rule.kind if rule.kind == "non_affine_blocked" else "case_insensitive_rule"
    return None, f"unknown_conversion:{ns}->{nd}"


def apply_affine(val: Decimal, rule: AffineRule) -> Decimal:
    assert rule.scale is not None and rule.offset is not None
    return val * rule.scale + rule.offset


def apply_affine_spread(spread: Decimal, rule: AffineRule) -> Decimal:
    assert rule.scale is not None
    return abs(rule.scale) * spread


def _parse_single_number_str(num_s: str, col_cfg: dict[str, Any]) -> Decimal | None:
    s = num_s.strip()
    for ch in UNICODE_MINUS_CHARS:
        s = s.replace(ch, "-")
    dec_fmt = col_cfg.get("decimal_format", "auto")
    if dec_fmt == "european" or (dec_fmt == "auto" and EURO_DEC_RE.match(s) and not US_THOUSANDS_RE.match(s)):
        s = s.replace(".", "").replace(",", ".")
    elif dec_fmt == "us" or (dec_fmt == "auto" and US_THOUSANDS_RE.match(s)):
        s = s.replace(",", "")
    if not SIMPLE_NUM_RE.match(s):
        return None
    try:
        d = Decimal(s)
        return d if d.is_finite() else None
    except InvalidOperation:
        return None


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


def normalize_text(raw: str, strip_ws: bool = True, strip_inv: bool = True, collapse_ws: bool = False, nfkc: bool = False, strip_ctrl: bool = True) -> str:
    s = raw
    if nfkc:
        s = unicodedata.normalize("NFKC", s)
    if strip_ctrl:
        s = CONTROL_CHAR_RE.sub("", s)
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
    """严格解析科研数值与汇总表达式（Decimal 精确），返回 value / unit / status / flags / note。"""
    flags: list[str] = []
    s = raw
    if CONTROL_CHAR_RE.search(s):
        flags.append("stripped_control_chars")
        s = CONTROL_CHAR_RE.sub("", s)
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

    # 百分号处理（含 0% 零值带单位护栏）
    if s.endswith("%"):
        mode = col_cfg.get("parse_percent_as", "preserve")
        inner = s[:-1].strip().replace(",", "")
        if SIMPLE_NUM_RE.match(inner):
            d = Decimal(inner)
            if mode == "strip":
                return {"ok": True, "decimal": d, "status": "cleaned_zero" if d == 0 else "cleaned_percent_stripped", "flags": flags + ["percent_stripped"], "extracted_unit": "%", "note": "剥离百分号，保留百分数数值"}
            if mode == "fraction":
                return {"ok": True, "decimal": d / Decimal("100"), "status": "cleaned_zero" if d == 0 else "cleaned_percent_fraction", "flags": flags + ["percent_to_fraction"], "extracted_unit": "fraction", "note": "百分数除以 100 转为小数"}
            return {"ok": False, "preserved": s, "status": "zero_with_unit_preserved" if d == 0 else "percent_preserved", "flags": flags + ["percent_preserved"], "extracted_unit": "%", "note": "未指定换算策略，保留原百分号表达式"}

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

    # 汇总表聚合表达式（±、区间 [lo, hi]、lo-hi/lo to hi、mean (SD)）
    if col_cfg.get("parse_aggregate_expressions", True):
        m_unc = UNCERTAINTY_RE.match(s)
        if m_unc:
            a = _parse_single_number_str(m_unc.group(1), col_cfg)
            b = _parse_single_number_str(m_unc.group(2), col_cfg)
            if a is not None and b is not None:
                return {
                    "ok": False,
                    "expr_kind": "plus_minus",
                    "parts": (a, b),
                    "preserved": s,
                    "status": "uncertainty_expression",
                    "flags": flags + ["uncertainty_expression"],
                    "extracted_unit": m_unc.group(3).strip() or unit_override,
                    "note": "含 ± 不确定度表达式，支持仿射单位安全换算（偏移量不作用于 SD/误差）",
                }
        m_iv = INTERVAL_BRACKET_RE.match(s)
        if m_iv:
            lo = _parse_single_number_str(m_iv.group(1), col_cfg)
            hi = _parse_single_number_str(m_iv.group(2), col_cfg)
            if lo is not None and hi is not None:
                return {
                    "ok": False,
                    "expr_kind": "interval_bracket",
                    "parts": (lo, hi),
                    "preserved": s,
                    "status": "interval_expr",
                    "flags": flags + ["interval_bracket"],
                    "extracted_unit": m_iv.group(3).strip() or unit_override,
                    "note": "区间表达式 [lo, hi]，支持仿射端点换算（负比例自动反转端点）",
                }
        m_msd = MEAN_SD_PAREN_RE.match(s)
        if m_msd:
            mean_v = _parse_single_number_str(m_msd.group(1), col_cfg)
            sd_v = _parse_single_number_str(m_msd.group(2), col_cfg)
            if mean_v is not None and sd_v is not None:
                return {
                    "ok": False,
                    "expr_kind": "mean_sd_paren",
                    "parts": (mean_v, sd_v),
                    "preserved": s,
                    "status": "mean_sd_expr",
                    "flags": flags + ["mean_sd_paren"],
                    "extracted_unit": m_msd.group(3).strip() or unit_override,
                    "note": "汇总均值(SD)表达式，支持仿射安全换算（偏移量仅作用于均值）",
                }
        # 避免把 ISO 日期 2024-05-01 误判为区间
        if not any(pat.match(s) for pat in DATE_PATTERNS.values()):
            m_rng = RANGE_DASH_RE.match(s)
            if m_rng:
                lo = _parse_single_number_str(m_rng.group(1), col_cfg)
                hi = _parse_single_number_str(m_rng.group(2), col_cfg)
                if lo is not None and hi is not None:
                    return {
                        "ok": False,
                        "expr_kind": "range_dash",
                        "parts": (lo, hi),
                        "preserved": s,
                        "status": "range_expr",
                        "flags": flags + ["range_expr"],
                        "extracted_unit": m_rng.group(3).strip() or unit_override,
                        "note": "区间范围表达式 lo-hi，支持仿射端点换算",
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
    post_decode_audit: dict[str, Any] = {}
    if inp_cfg.get("encoding", "auto") == "auto":
        dec = decode_bytes_with_report(raw_bytes)
        text = dec["text"]
        used_encoding = dec["encoding"]
        decode_warnings = list(dec["warnings"])
        post_decode_audit = dict(dec.get("post_decode_audit", {}))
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
    post_decode_cell_repairs: Counter[str] = Counter()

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
            work_val = raw_val
            moji_repairs: list[str] = []
            if glob_cfg.get("repair_cell_mojibake", True):
                work_val, moji_repairs = repair_cell_mojibake(raw_val)
                if moji_repairs:
                    post_decode_cell_repairs["mojibake_repaired_cells"] += 1
                    col_stats[col]["mojibake_repaired"] += 1
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": "mojibake_repaired",
                        "reason": ",".join(moji_repairs),
                        "old_value": raw_val,
                        "new_value": work_val,
                    })
            if CONTROL_CHAR_RE.search(work_val):
                post_decode_cell_repairs["control_chars_cells"] += 1
            if INVISIBLE_CHARS_RE.search(work_val):
                post_decode_cell_repairs["invisible_or_nbsp_cells"] += 1
            if any("\uff01" <= ch <= "\uff5e" for ch in work_val):
                post_decode_cell_repairs["fullwidth_cells"] += 1

            # 仅对数值/日期/布尔列、空值或显式声明 missing_codes 的文本列执行缺失/哨兵归空，
            # 防止把普通备注文本列里的“低于检出限”字样误判为数值缺失。
            is_typed_non_text = ctype in ("decimal", "float", "integer", "number", "date", "boolean")
            explicit_str_missing = {
                unicodedata.normalize("NFKC", str(x)).strip().lower()
                for x in (ccfg.get("missing_codes") or [])
            }
            if is_typed_non_text:
                miss_cat, _ = classify_sentinel(work_val, sentinel_lookup, extra_num_sentinels)
            elif work_val == "":
                miss_cat = "empty"
            elif work_val.strip() == "":
                miss_cat = "whitespace_only"
            elif explicit_str_missing and unicodedata.normalize("NFKC", work_val).strip().lower() in explicit_str_missing:
                miss_cat = "missing"
            else:
                miss_cat = None

            # 数值哨兵带内嵌单位（如 "-999 mg/L"）仍按哨兵分类，绝不影响 "0 mg/L"
            if miss_cat is None and ctype in ("decimal", "float", "integer", "number"):
                m_su = EMBEDDED_NUM_UNIT_RE.match(normalize_text(work_val, True, True, False, True, True))
                if m_su:
                    cand_cat, _ = classify_sentinel(m_su.group(1), sentinel_lookup, extra_num_sentinels)
                    if cand_cat == "sentinel_numeric":
                        miss_cat = "sentinel_numeric"
            # 后续清洗使用乱码修复后的 work_val，但 __raw 始终保留未触碰的 raw_val
            raw_val_orig = raw_val
            raw_val = work_val

            if miss_cat is not None:
                # 缺失 / 未检出 / 低于检出限 / 哨兵值：绝不填补，统一输出空值并保留语义标签
                out_row[col] = ""
                status = f"{miss_cat}" if miss_cat in ("empty", "whitespace_only") else f"{miss_cat}:{raw_val.strip()}"
                col_stats[col][f"missing_cat:{miss_cat}"] += 1
                if miss_cat == "sentinel_numeric":
                    col_stats[col]["sentinel_converted_to_null"] += 1
                if raw_val_orig != "" or miss_cat != "empty":
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": "classify_missing_no_impute",
                        "reason": miss_cat,
                        "old_value": raw_val_orig,
                        "new_value": "",
                    })
                if preserve_raw:
                    out_row[f"{col}{raw_suffix}"] = raw_val_orig
                    out_row[f"{col}{status_suffix}"] = status
                continue

            if ctype in ("decimal", "float", "integer", "number"):
                unit_col = ccfg.get("unit_column")
                row_unit = raw_dict.get(unit_col, "").strip() if unit_col and unit_col in raw_dict else ccfg.get("source_unit")
                parsed = parse_decimal_strict(raw_val, ccfg, unit_override=row_unit)

                if not parsed["ok"]:
                    preserved = parsed["preserved"]
                    status = parsed["status"]
                    expr_kind = parsed.get("expr_kind")
                    target_unit = ccfg.get("target_unit")
                    src_unit = parsed.get("extracted_unit") or row_unit
                    expr_note = parsed.get("note", "")
                    out_expr = "" if status.startswith("parse_failed") and ccfg.get("null_on_parse_fail", False) else preserved

                    # 汇总表聚合表达式仿射安全转换（± / [lo, hi] / lo-hi / mean (SD)）
                    if expr_kind and target_unit:
                        rule, match_kind = lookup_unit_rule(src_unit or "", target_unit, exact_units, lower_units)
                        if rule is None:
                            col_stats[col]["unit_conversion_failed"] += 1
                            status = f"unit_error:{match_kind}"
                            expr_note = f"{expr_note}; {match_kind}"
                            if ccfg.get("unit_conversion_strict", True):
                                row_quarantine_reasons.append(f"{col}:{status}")
                        elif rule.kind == "non_affine_blocked":
                            col_stats[col]["unit_conversion_failed"] += 1
                            status = "non_affine_blocked"
                            expr_note = f"{expr_note}; {rule.note}"
                            warnings.append(f"non_affine_blocked:{col}:line_{src_line}:{src_unit}->{target_unit}")
                            if ccfg.get("unit_conversion_strict", True):
                                row_quarantine_reasons.append(f"{col}:non_affine_blocked({src_unit}->{target_unit})")
                        else:
                            p0, p1 = parsed["parts"]
                            sig_d, dec_p, rmd = ccfg.get("significant_digits"), ccfg.get("decimal_places"), ccfg.get("rounding", "ROUND_HALF_EVEN")
                            if expr_kind in ("interval_bracket", "range_dash") and p0 > p1:
                                status = "invalid_interval_bounds"
                                expr_note = f"原始区间下界大于上界 ({p0} > {p1})，拒绝静默交换"
                                warnings.append(f"invalid_interval_bounds:{col}:line_{src_line}")
                            else:
                                if expr_kind == "plus_minus":
                                    v0 = apply_affine(p0, rule)
                                    v1 = apply_affine_spread(p1, rule)
                                    out_expr = f"{format_decimal_exact(v0, sig_d, dec_p, rmd)} ± {format_decimal_exact(v1, sig_d, dec_p, rmd)}"
                                elif expr_kind == "mean_sd_paren":
                                    v0 = apply_affine(p0, rule)
                                    v1 = apply_affine_spread(p1, rule)
                                    out_expr = f"{format_decimal_exact(v0, sig_d, dec_p, rmd)} ({format_decimal_exact(v1, sig_d, dec_p, rmd)})"
                                else:
                                    v0 = apply_affine(p0, rule)
                                    v1 = apply_affine(p1, rule)
                                    if v0 > v1:
                                        v0, v1 = v1, v0
                                        expr_note = f"{expr_note}; negative_scale_interval_reversed"
                                    s0, s1 = format_decimal_exact(v0, sig_d, dec_p, rmd), format_decimal_exact(v1, sig_d, dec_p, rmd)
                                    out_expr = f"[{s0}, {s1}]" if expr_kind == "interval_bracket" else f"{s0}-{s1}"
                                if rule.kind != "identity" or norm_unit_str(src_unit or "") != norm_unit_str(target_unit):
                                    col_stats[col]["unit_converted"] += 1
                                status = f"affine_converted:{expr_kind}"
                                col_unit_summary[col][f"{norm_unit_str(src_unit or '')}->{norm_unit_str(target_unit)}"] += 1
                                expr_note = f"expr={expr_kind}; unit={norm_unit_str(src_unit or '')}->{norm_unit_str(target_unit)} (scale={rule.scale}, offset={rule.offset}); {expr_note}"
                                if unit_col and unit_col in raw_dict and col_cfgs.get(unit_col, {}).get("rewrite_to_target_unit", True):
                                    unit_col_targets[unit_col].add(target_unit)

                    out_row[col] = out_expr
                    col_stats[col][f"status:{status}"] += 1
                    col_stats[col]["parse_or_special_non_numeric"] += 1
                    change_log.append({
                        "source_line_1based": src_line,
                        "column": col,
                        "action": status if expr_kind and target_unit else "flag_non_numeric_preserved",
                        "reason": expr_note or status,
                        "old_value": raw_val,
                        "new_value": out_row[col],
                        "old_unit": src_unit,
                        "new_unit": target_unit if (expr_kind and status.startswith("affine_converted")) else src_unit,
                    })
                    if preserve_raw:
                        out_row[f"{col}{raw_suffix}"] = raw_val_orig
                        out_row[f"{col}{status_suffix}"] = status
                    continue

                dval: Decimal = parsed["decimal"]
                status = parsed["status"]
                notes: list[str] = []
                if parsed["flags"]:
                    col_stats[col]["format_normalized"] += 1
                    notes.extend(parsed["flags"])

                # 单位换算（支持线性比例、仿射偏移与非线性阻断）
                target_unit = ccfg.get("target_unit")
                src_unit = parsed.get("extracted_unit") or row_unit
                old_unit = src_unit
                if target_unit:
                    rule, match_kind = lookup_unit_rule(src_unit or "", target_unit, exact_units, lower_units)
                    if rule is None:
                        col_stats[col]["unit_conversion_failed"] += 1
                        strict_u = ccfg.get("unit_conversion_strict", True)
                        status = f"unit_error:{match_kind}"
                        notes.append(match_kind)
                        if strict_u:
                            row_quarantine_reasons.append(f"{col}:{status}")
                        out_val_str = format_decimal_exact(dval)
                    elif rule.kind == "non_affine_blocked":
                        col_stats[col]["unit_conversion_failed"] += 1
                        strict_u = ccfg.get("unit_conversion_strict", True)
                        status = "non_affine_blocked"
                        notes.append(rule.note or "non_affine_blocked")
                        warnings.append(f"non_affine_blocked:{col}:line_{src_line}:{src_unit}->{target_unit}")
                        if strict_u:
                            row_quarantine_reasons.append(f"{col}:non_affine_blocked({src_unit}->{target_unit})")
                        out_val_str = format_decimal_exact(dval)
                    else:
                        if rule.scale != Decimal("1") or rule.offset != Decimal("0"):
                            dval = apply_affine(dval, rule)
                            col_stats[col]["unit_converted"] += 1
                            status = "unit_converted_zero" if dval == 0 else "unit_converted"
                            notes.append(f"unit:{norm_unit_str(src_unit or '')}->{norm_unit_str(target_unit)} (scale={rule.scale}, offset={rule.offset})")
                        elif dval == 0:
                            status = "cleaned_zero" if notes else "valid_zero"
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
                    out_row[f"{col}{raw_suffix}"] = raw_val_orig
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
                    out_row[f"{col}{raw_suffix}"] = raw_val_orig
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
                    out_row[f"{col}{raw_suffix}"] = raw_val_orig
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
                    out_row[f"{col}{raw_suffix}"] = raw_val_orig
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

    # 第二遍：顺序无关精确去重与主键近似去重（冲突整组隔离并记录逐列差异）
    duplicate_groups_report: list[dict[str, Any]] = []
    dedup_removed_count = 0
    dedup_conflict_quarantined_count = 0
    order_invariant = bool(dedup_cfg.get("order_invariant", True))
    if dedup_cfg.get("enabled", True) and cleaned_records:
        pk_cols = dedup_cfg.get("primary_key") or []
        norm_cfg = dedup_cfg.get("key_normalization") or {}
        exact_policy = dedup_cfg.get("exact_row_policy", "keep_first")
        conflict_policy = dedup_cfg.get("key_conflict_policy", "quarantine_conflicts")

        def _raw_canon_tuple(rec: dict[str, Any]) -> tuple[str, ...]:
            return tuple(str(rec.get(f"{c}{raw_suffix}", rec.get(c, ""))) if preserve_raw else str(rec.get(c, "")) for c in headers)

        # 2a. 全字段（清洗后核心列）完全相同去重（规范化排序，确保输入乱序结果一致）
        if exact_policy in ("keep_first", "keep_last"):
            exact_groups: dict[tuple[str, ...], list[int]] = defaultdict(list)
            for idx, rec in enumerate(cleaned_records):
                sig = tuple(str(rec.get(c, "")) for c in headers)
                exact_groups[sig].append(idx)
            keep_flags = [True] * len(cleaned_records)
            for sig in sorted(exact_groups.keys()):
                idxs = exact_groups[sig]
                if len(idxs) <= 1:
                    continue
                if order_invariant:
                    idxs = sorted(idxs, key=lambda i: (_raw_canon_tuple(cleaned_records[i]), cleaned_records[i]["__source_line"]))
                chosen = idxs[0] if exact_policy == "keep_first" else idxs[-1]
                kept_line = cleaned_records[chosen]["__source_line"]
                for i in idxs:
                    if i == chosen:
                        continue
                    keep_flags[i] = False
                    dropped = cleaned_records[i]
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
            cleaned_records = [r for r, k in zip(cleaned_records, keep_flags) if k]

        # 2b. 真实主键规范化近似去重（按主键字典序 + 行内容规范序处理，完全顺序无关）
        if pk_cols:
            missing_pk_cols = [c for c in pk_cols if c not in headers]
            if missing_pk_cols:
                warnings.append(f"dedup_primary_key_missing_cols={missing_pk_cols}")
            else:
                groups: dict[tuple[str, ...], list[int]] = defaultdict(list)
                for idx, rec in enumerate(cleaned_records):
                    k = make_dedup_key({c: str(rec.get(c, "")) for c in headers}, pk_cols, norm_cfg)
                    if all(part == "" for part in k):
                        continue
                    groups[k].append(idx)

                drop_indices: set[int] = set()
                for key_tuple in sorted(groups.keys()):
                    idxs = groups[key_tuple]
                    if len(idxs) <= 1:
                        continue
                    non_pk = [c for c in headers if c not in pk_cols]
                    if order_invariant:
                        idxs = sorted(
                            idxs,
                            key=lambda i: (
                                tuple(normalize_text(str(cleaned_records[i].get(c, "")), True, True, True, True) for c in non_pk),
                                _raw_canon_tuple(cleaned_records[i]),
                                cleaned_records[i]["__source_line"],
                            ),
                        )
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
                        # 计算逐列差异清单（order-invariant）
                        col_diffs: dict[str, list[dict[str, Any]]] = {}
                        for c in non_pk:
                            vals = sorted({normalize_text(str(cleaned_records[i].get(c, "")), True, True, True, True) for i in idxs})
                            if len(vals) > 1:
                                col_diffs[c] = [
                                    {"value": str(cleaned_records[i].get(c, "")), "source_line_1based": cleaned_records[i]["__source_line"]}
                                    for i in idxs
                                ]
                        group_id = "conflict_" + hashlib.sha256("|".join(key_tuple).encode("utf-8")).hexdigest()[:8]
                        if conflict_policy == "quarantine_conflicts":
                            for i in idxs:
                                drop_indices.add(i)
                                dedup_conflict_quarantined_count += 1
                                quarantine_rows.append({
                                    "source_line_1based": cleaned_records[i]["__source_line"],
                                    "quarantine_reason": f"pk_conflict_group:{group_id}:{'|'.join(key_tuple)}",
                                    "raw_record_json": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                })
                                change_log.append({
                                    "source_line_1based": cleaned_records[i]["__source_line"],
                                    "column": "__row__",
                                    "action": "quarantine_pk_conflict",
                                    "reason": f"group={group_id}; diff_cols={sorted(col_diffs.keys())}",
                                    "old_value": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                    "new_value": None,
                                })
                            resolution = "quarantined_all_for_review"
                        elif conflict_policy == "keep_most_complete":
                            scored = sorted(
                                idxs,
                                key=lambda i: (
                                    -sum(1 for c in non_pk if str(cleaned_records[i].get(c, "")).strip() != ""),
                                    tuple(normalize_text(str(cleaned_records[i].get(c, "")), True, True, True, True) for c in non_pk),
                                    cleaned_records[i]["__source_line"],
                                ),
                            )
                            chosen = scored[0]
                            for i in idxs:
                                if i != chosen:
                                    drop_indices.add(i)
                                    dedup_removed_count += 1
                                    quarantine_rows.append({
                                        "source_line_1based": cleaned_records[i]["__source_line"],
                                        "quarantine_reason": f"pk_conflict_dropped_for_most_complete:{group_id}",
                                        "raw_record_json": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                    })
                                    change_log.append({
                                        "source_line_1based": cleaned_records[i]["__source_line"],
                                        "column": "__row__",
                                        "action": "dedup_pk_conflict_removed",
                                        "reason": f"group={group_id}; keep_most_complete_line_{cleaned_records[chosen]['__source_line']}",
                                        "old_value": json.dumps({c: cleaned_records[i].get(c, "") for c in headers}, ensure_ascii=False),
                                        "new_value": None,
                                    })
                            resolution = f"kept_most_complete_line_{cleaned_records[chosen]['__source_line']}"
                        else:
                            resolution = "flagged_all_kept"
                        duplicate_groups_report.append({
                            "group_id": group_id,
                            "primary_key": list(key_tuple),
                            "source_lines": src_lines,
                            "conflict": True,
                            "column_diffs": col_diffs,
                            "resolution": resolution,
                        })

                if drop_indices:
                    cleaned_records = [r for i, r in enumerate(cleaned_records) if i not in drop_indices]

        if order_invariant and cleaned_records:
            sort_cols = [c for c in (pk_cols or headers) if c in headers]
            cleaned_records.sort(key=lambda r: (make_dedup_key({c: str(r.get(c, "")) for c in headers}, sort_cols, norm_cfg), _raw_canon_tuple(r)))
        if order_invariant and quarantine_rows:
            quarantine_rows.sort(key=lambda q: (str(q["quarantine_reason"]), str(q["raw_record_json"])))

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
        "input_file": input_path.name,
        "input_sha256": input_sha256,
        "detected_encoding": used_encoding,
        "post_decode_audit": post_decode_audit,
        "post_decode_cell_repairs": dict(post_decode_cell_repairs),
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
        f"- 输入文件：`{input_path.name}`",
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
            diff_cols = f" | 差异列=`{sorted(g['column_diffs'].keys())}`" if g.get("column_diffs") else ""
            md_lines.append(f"- 主键 `{g['primary_key']}` | 行号 `{g['source_lines']}` | 冲突=`{g['conflict']}`{diff_cols} | 处置=`{g['resolution']}`")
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
        "input_file": input_path.name,
        "input_sha256": input_sha256,
        "rules_file": rules_path.name,
        "rules_sha256": sha256_file(rules_path),
        "replay_command": f"python3 {Path(__file__).name} --rules {rules_applied_path.name} --input {input_path.name} --out-dir ./output",
        "output_files": output_files,
        "row_conservation_ok": row_conservation_ok,
        "warnings": warnings,
    }
    manifest_path = out_dir / "run_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return {"quality_report": quality_report, "manifest": manifest, "out_dir": str(out_dir)}


def draft_rules_from_input(input_dir: Path, inspection: dict[str, Any], out_dir: Path) -> dict[str, Any]:
    """从 /input 中的 case.json、字典、工单与探查报告自动生成保守声明式 rules.json 草案。"""
    case_path = input_dir / "case.json"
    case_obj: dict[str, Any] = {}
    if case_path.exists():
        try:
            case_obj = json.loads(decode_bytes_with_report(case_path.read_bytes())["text"])
        except Exception:
            case_obj = {}

    tables = [f for f in inspection.get("files", []) if f.get("inspection", {}).get("kind") == "delimited_table"]
    if not tables:
        raise FileNotFoundError(f"输入目录未发现可自动清洗的 CSV/TSV/TXT 表格: {input_dir}")
    primary_file = tables[0]
    t_ins = primary_file["inspection"]

    # 合并字典（兼容 dictionary / data_dictionary / schema / fields 及目录内 *dict*.json）
    dict_obj: dict[str, Any] = (
        case_obj.get("dictionary")
        or case_obj.get("data_dictionary")
        or case_obj.get("schema")
        or ({ "fields": case_obj["fields"] } if isinstance(case_obj.get("fields"), (dict, list)) else {})
    )
    if not dict_obj:
        for f in inspection.get("files", []):
            if "dict" in f["relative_path"].lower() and f["extension"] == ".json":
                try:
                    dict_obj = json.loads(decode_bytes_with_report((input_dir / f["relative_path"]).read_bytes())["text"])
                    break
                except Exception:
                    pass

    columns_cfg: dict[str, Any] = {}
    header_map: dict[str, str] = {}
    pk_cols: list[str] = list(dict_obj.get("primary_key_columns") or case_obj.get("primary_key") or [])
    fields = dict_obj.get("fields") or []
    if isinstance(fields, dict):
        fields = [{"name": k, **v} if isinstance(v, dict) else {"name": k} for k, v in fields.items()]

    raw_headers = [h.strip().lstrip("\ufeff") for h in t_ins.get("headers_raw", [])]
    col_profile_by_name = {c["trimmed_header"]: c for c in t_ins.get("columns", [])}
    for fld in fields:
        if not isinstance(fld, dict) or not fld.get("name"):
            continue
        cname = str(fld["name"])
        for alias in fld.get("raw_aliases") or []:
            if alias in raw_headers:
                header_map[alias] = cname
        dtype = str(fld.get("data_type") or fld.get("type") or "").lower()
        has_num_clue = (
            dtype in ("float", "number", "numeric", "decimal", "int", "integer")
            or fld.get("physical_min") is not None
            or fld.get("physical_max") is not None
            or fld.get("unit") is not None
            or fld.get("target_unit") is not None
            or fld.get("unit_column") is not None
        )
        cc: dict[str, Any] = {
            "type": "decimal" if has_num_clue else ("date" if "date" in dtype else ("boolean" if "bool" in dtype else "string")),
        }
        if cc["type"] == "decimal":
            cc.update({
                "decimal_format": "auto",
                "parse_aggregate_expressions": True,
                "unit_conversion_strict": True,
                "outlier_action": "flag",
                "outlier_rationale": str(fld.get("qc_rationale") or "按字典物理上下限标记保留，不静默删除或填补"),
            })
            if fld.get("unit_column"):
                cc["unit_column"] = fld["unit_column"]
            if fld.get("target_unit") or fld.get("unit"):
                cc["target_unit"] = fld.get("target_unit") or fld.get("unit")
            if fld.get("physical_min") is not None:
                cc["physical_min"] = fld["physical_min"]
            if fld.get("physical_max") is not None:
                cc["physical_max"] = fld["physical_max"]
        if fld.get("allowed_values") is not None:
            cc["allowed_values"] = fld["allowed_values"]
        if fld.get("missing_codes") is not None:
            cc["missing_codes"] = fld["missing_codes"]
        if fld.get("semantic_role") == "primary_key" and cname not in pk_cols:
            pk_cols.append(cname)
        columns_cfg[cname] = cc

    # 对字典未覆盖的列做高缺失 <LOD 数值线索升级（即使 ≥50% 为 <LOD/ND/缺失，只要含任一数值/零值/删失不等式线索即升为 decimal）
    numeric_evidence_kinds = (
        "numeric_clean", "numeric_dirty", "numeric_with_unit", "true_zero",
        "true_zero_with_unit", "uncertainty_expr", "interval_expr", "range_expr",
        "mean_sd_expr", "censored_bound",
    )
    for cname, cprof in col_profile_by_name.items():
        if cname in columns_cfg:
            continue
        vk = cprof.get("value_kinds", {})
        if any(k.startswith("date:") for k in vk):
            columns_cfg[cname] = {"type": "date", "ambiguous_slash_order": "error", "output_format": "%Y-%m-%d"}
        elif sum(vk.get(k, 0) for k in numeric_evidence_kinds) > 0:
            columns_cfg[cname] = {
                "type": "decimal",
                "decimal_format": "auto",
                "parse_aggregate_expressions": True,
                "unit_conversion_strict": True,
                "outlier_action": "flag",
            }
        # 若纯文本列仅含“低于检出限”字样而无任何数值/字典/单位线索，保持 string（不误判为数值缺失）

    # 合并 case.json / 工单显式单位规则（保留默认 SI 规则）
    workorder = case_obj.get("cleaning_workorder") or case_obj.get("workorder") or {}
    unit_rules = dict(DEFAULT_STANDARD_UNIT_RULES)
    extra_units = case_obj.get("unit_conversions") or (workorder.get("unit_conversions") if isinstance(workorder, dict) else {}) or {}
    if isinstance(extra_units, dict):
        unit_rules.update(extra_units)

    return {
        "schema_version": "research-data-cleaning/rules/v1",
        "case_id": extract_case_id(case_obj) or "auto_case",
        "_review_notice": "本规则由 --auto 生成草案，请 Agent 务必对照 task.md / workorder / 数据字典逐条复核主键维度、单位规则与异常处置后再确认终稿。",
        "seed": 0,
        "input": {
            "path": primary_file["relative_path"],
            "encoding": "auto",
            "delimiter": "auto",
            "header_row_1based": "auto",
            "drop_preamble_rows": True,
            "drop_fully_blank_rows": True,
            "expected_sha256": primary_file["sha256"],
            "ragged_row_policy": "quarantine",
        },
        "output": {
            "dir": "output",
            "table_filename": "cleaned_table.csv",
            "quarantine_filename": "quarantine_rows.csv",
            "preserve_raw_columns": True,
        },
        "header_mapping": header_map,
        "global_cleaning": {
            "strip_whitespace": True,
            "strip_invisible_chars": True,
            "repair_cell_mojibake": True,
            "never_impute_missing": True,
        },
        "columns": columns_cfg,
        "unit_conversions": unit_rules,
        "deduplication": {
            "enabled": True,
            "primary_key": pk_cols,
            "order_invariant": True,
            "exact_row_policy": "keep_first",
            "key_conflict_policy": "quarantine_conflicts",
            "key_normalization": {
                "strip_whitespace": True,
                "collapse_internal_whitespace": True,
                "lowercase": True,
                "unicode_nfkc": True,
                "strip_punctuation": False,
            },
        },
    }


def run_auto_pipeline(input_dir: Path, work_dir: Path, out_dir: Path) -> int:
    """--auto 一键清洗：探查 -> 规则草案 -> 确定性清洗 -> 质量报告 -> result.json -> 独立核验。"""
    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    inspection = inspect_directory(input_dir)
    ins_path = work_dir / "inspection_report.json"
    ins_path.write_text(json.dumps(inspection, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    rules = draft_rules_from_input(input_dir, inspection, out_dir)
    rules_path = work_dir / "rules.json"
    rules_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    res = run_cleaning(rules_path, out_dir_override=out_dir, input_override=input_dir / rules["input"]["path"])
    qr = res["quality_report"]
    ra = qr["row_accounting"]

    # 组装严格保留原始 case_id 与全部 output_contract / required_outputs / output_fields 键的 result.json
    meta = inspection.get("case_metadata") or {}
    req_keys = extract_contract_keys(meta.get("output_contract"))
    auto_values: dict[str, Any] = {
        "case_id": meta.get("case_id") or qr.get("case_id"),
        "status": "completed" if (ra["quarantined_and_dedup_rows"] == 0 and not qr["warnings"]) else "completed_with_quarantines",
        "sources": [{"path": f["relative_path"], "sha256": f["sha256"], "size_bytes": f["size_bytes"]} for f in inspection.get("files", [])],
        "uncertainty": list(qr["warnings"]),
        "cleaned_table_path": "cleaned_table.csv",
        "quality_report_path": "quality_report.json",
        "quarantine_path": "quarantine_rows.csv",
        "change_records": {"event_count": qr["change_log_event_count"], "path": "change_log.jsonl"},
        "row_accounting": ra,
    }
    if ra["dedup_conflict_quarantined_rows"] > 0:
        auto_values["uncertainty"].append(f"存在主键冲突隔离行 {ra['dedup_conflict_quarantined_rows']} 条，详见 quarantine_rows.csv 与 quality_report.json")
    if ra["ragged_rows_seen"] > 0:
        auto_values["uncertainty"].append(f"存在列数错位隔离行 {ra['ragged_rows_seen']} 条")

    contract_coverage: dict[str, str] = {}
    result_obj: dict[str, Any] = {}
    for k in req_keys:
        if k in auto_values:
            result_obj[k] = auto_values[k]
            contract_coverage[k] = "present" if k in ("case_id", "status", "sources") else "auto_filled"
        else:
            result_obj[k] = None
            contract_coverage[k] = "unresolved"
    result_obj.update(auto_values)
    result_obj["contract_coverage"] = contract_coverage

    unresolved_keys = [k for k, st in contract_coverage.items() if st == "unresolved"]
    if unresolved_keys:
        result_obj["status"] = "partial"
        result_obj["uncertainty"].append(f"尚有未解析契约字段需结合工单回填: {unresolved_keys}")

    result_path = out_dir / "result.json"
    result_path.write_text(json.dumps(result_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 独立一致性对账（传入真实 input_dir 校验 SHA256，但不把绝对路径写入报告）
    from verify_consistency import verify_run  # noqa: E402
    case_json = input_dir / "case.json"
    ver = verify_run(
        out_dir,
        case_json=case_json if case_json.exists() else None,
        result_json=result_path,
        input_file=input_dir / rules["input"]["path"],
    )
    ver_path = out_dir / "verification_report.json"
    ver_path.write_text(json.dumps(ver, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(
        f"[auto] case_id={result_obj['case_id']} status={result_obj['status']} kept={ra['kept_cleaned_rows']} "
        f"quarantined={ra['quarantined_and_dedup_rows']} blank={ra['fully_blank_rows_dropped']} "
        f"unresolved_contract={len(unresolved_keys)} verify={ver['overall_passed']} ({ver['passed_count']}/{ver['check_count']})"
    )
    print("[auto] REVIEW_NOTICE: 请务必对照 task.md / workorder / 数据字典逐条复核 rules.json 草案与未解析字段后再确认终稿！")
    return 0 if (ra["row_conservation_ok"] and ver["overall_passed"]) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="科研数据清洗确定性执行流水线（支持 --auto 一键模式）")
    parser.add_argument("--auto", action="store_true", help="一键从 --input-dir 探查、生成 rules.json 草案、清洗、生成 result.json 并独立核验")
    parser.add_argument("--input-dir", default=None, help="--auto 模式下的只读输入目录（如 /input）")
    parser.add_argument("--work-dir", default="./work", help="--auto 模式下的工作目录（保存 inspection_report.json 与 rules.json）")
    parser.add_argument("--rules", default=None, help="声明式清洗规则 JSON 路径（非 --auto 模式必填）")
    parser.add_argument("--input", default=None, help="可选：覆盖规则中的 input.path")
    parser.add_argument("--out-dir", default=None, help="输出目录（--auto 模式默认 ./output）")
    args = parser.parse_args(argv)

    if args.auto:
        if not args.input_dir:
            parser.error("--auto 模式需要指定 --input-dir")
        return run_auto_pipeline(Path(args.input_dir), Path(args.work_dir), Path(args.out_dir or "./output"))

    if not args.rules:
        parser.error("非 --auto 模式需要指定 --rules")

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
