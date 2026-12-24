#!/usr/bin/env python3
"""中英混排与长标签确定性排版计算器：精确宽度估算、不可断词换行、双语堆叠、字号护栏、AABB 碰撞检测与避让。"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from text_common import (
    atomic_write_json,
    read_json_auto,
    read_text_auto,
    strip_markup_tags,
)

# 不可出现在行首的中文/全角标点（避头）与不可出现在行尾的标点（避尾）
NO_LINE_START = set("，。；：、！？）》】」』”’)]}.,;:!?%°")
NO_LINE_END = set("（《【「『“‘([{<≤≥=±≈")

# 原子不可断行正则（优先级从长到短）：
# 1. HTML <sup>/<sub> 片段
# 2. 统计学短语（p < 0.05、n = 5、R² = 0.94、mean ± SD、95% CI）
# 3. 科学计数法 + 可选单位（1.5 × 10⁻³ M）
# 4. 数值 + 可选空格 + 单位（10 µM、25 °C、3.2 kg·m⁻³、50%、(a.u.)）
# 5. 化学式/离子（CO₂、H₂O、Ca²⁺、SO₄²⁻、¹³C）
# 6. 常用不可拆双词拉丁限定语（in vitro、in vivo、ex vivo、in situ）
# 7. 带连字符科学词或普通英文连续词
NO_BREAK_PATTERN = re.compile(
    r"(?:<\s*(?:sup|sub)\s*>.*?<\s*/\s*(?:sup|sub)\s*>)"
    r"|(?:\b(?:mean|median)\s*(?:±|\+/-)\s*(?:SD|SEM|SE|IQR)\b)"
    r"|(?:\b95%\s*CI\b)"
    r"|(?:\b[pqrtzF]\s*[<>≤≥=]\s*[−\-]?\d+(?:\.\d+)?)"
    r"|(?:\bn\s*=\s*\d+)"
    r"|(?:\bR[²2]\s*=\s*\d+(?:\.\d+)?)"
    r"|(?:[−\-+]?\d+(?:\.\d+)?\s*[×xX]\s*10(?:[⁻−\-]?\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+|\^\{?[−\-]?\d+\}?)(?:\s*(?:µM|μM|mM|nM|M|mol·L⁻¹|kg·m⁻³|m·s⁻¹|mL|L|g|kg|Hz|Pa|s⁻¹))?)"
    r"|(?:[−\-+]?\d+(?:\.\d+)?\s*(?:kg·m⁻³|kg\s*m⁻³|mol·L⁻¹|mol\s*L⁻¹|mg·mL⁻¹|m·s⁻¹|W·m⁻²|°C|°F|℃|µM|μM|mM|nM|pM|fM|µmol|μmol|mmol|nmol|mol|µL|μL|mL|nL|L|µg|μg|mg|kg|ng|pg|g|µm|μm|nm|mm|cm|km|m|kHz|MHz|GHz|Hz|kPa|MPa|Pa|keV|MeV|eV|kDa|Da|mV|kV|V|µA|μA|mA|A|mW|kW|W|kJ|J|dB|ppm|ppb|rpm|bp|kb|min|ms|µs|μs|ns|h|s|K|%|s⁻¹))"
    r"|(?:\(\s*(?:a\.u\.|arb\.\s*units?|n\s*=\s*\d+|µM|μM|mM|nM|°C|%)\s*\))"
    r"|(?:±\s*\d+(?:\.\d+)?)"
    r"|(?:[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]*[A-Z][a-z]?(?:[₀₁₂₃₄₅₆₇₈₉]+)?(?:[A-Z][a-z]?[₀₁₂₃₄₅₆₇₈₉]*)*[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻]*)"
    r"|(?:\b(?:in\s+vitro|in\s+vivo|ex\s+vivo|in\s+situ|ex\s+situ|in\s+silico|not\s+significant)\b)"
    r"|(?:[A-Za-z0-9α-ωΑ-Ωμµ]+(?:[-'/·][A-Za-z0-9α-ωΑ-Ωμµ]+)*)",
    re.I,
)

SUP_SUB_CHARS = set("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎")
GREEK_MATH_WIDE = set("−±×÷→←↔≈≠≤≥°·αβγδεζηθικλμµνξοπρστυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ")


def char_width_em(ch: str) -> float:
    """按字符类别估算相对宽度（em）。"""
    code = ord(ch)
    if ch in SUP_SUB_CHARS:
        return 0.40
    if 0x3000 <= code <= 0x303F or 0x3400 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF or 0xFF00 <= code <= 0xFFEF:
        return 1.00
    if ch in (" ", "\u00a0"):
        return 0.28
    if ch in ("\u2009", "\u202f"):
        return 0.18
    if ch in "ilI|!.,:;'`":
        return 0.25
    if ch in "frtj()[]/\\-":
        return 0.34
    if ch in "mw":
        return 0.82
    if ch in "MW":
        return 0.86
    if ch.isupper():
        return 0.66
    if ch.islower():
        return 0.54
    if ch.isdigit():
        return 0.56
    if ch in "−±×→←≈≠≤≥":
        return 0.68
    if ch in GREEK_MATH_WIDE:
        return 0.62
    return 0.50


def measure_text_width(text: str, font_size: float, safety_factor: float = 1.06) -> float:
    """估算单行渲染像素/点宽（含 <sup>/<sub> 缩小系数与字体波动安全余量）。"""
    total_em = 0.0
    pos = 0
    for m in re.finditer(r"<\s*(sup|sub)\s*>(.*?)<\s*/\s*\1\s*>", text or "", flags=re.I | re.S):
        for ch in text[pos : m.start()]:
            total_em += char_width_em(ch)
        for ch in m.group(2):
            total_em += char_width_em(ch) * 0.72
        pos = m.end()
    for ch in (text or "")[pos:]:
        total_em += char_width_em(ch)
    return total_em * font_size * safety_factor


def tokenize_no_break(text: str) -> List[str]:
    """将文本切分为尊重科学原子单元与中文逐字换行的 token 序列。"""
    tokens: List[str] = []
    # 只将真实空白与普通字间切分，保留化学式/单位/统计短语整体
    # 先识别连续不可断原子，未覆盖区间逐字（CJK）或按空白切分
    pos = 0
    s = text or ""
    for m in NO_BREAK_PATTERN.finditer(s):
        # 必须过滤掉单个纯英文普通字母误吃进原子时的情况——其实无害
        gap = s[pos : m.start()]
        for ch in gap:
            tokens.append(ch)
        span = m.group(0)
        # 如果匹配到的是一串纯 CJK，不会匹配 NO_BREAK_PATTERN；如果是化学式正则误匹配单字母大写后无数字也不影响
        tokens.append(span)
        pos = m.end()
    for ch in s[pos:]:
        tokens.append(ch)
    return tokens


def wrap_line_smart(
    text: str,
    max_width: float,
    font_size: float,
    safety_factor: float = 1.06,
) -> Tuple[List[str], List[str]]:
    """按 max_width 智能换行，严禁截断，返回 (lines, warnings)。"""
    warnings: List[str] = []
    if not text:
        return [], warnings
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out_lines: List[str] = []

    for raw in raw_lines:
        raw_s = raw.strip()
        if not raw_s:
            continue
        if measure_text_width(raw_s, font_size, safety_factor) <= max_width:
            out_lines.append(raw_s)
            continue

        tokens = tokenize_no_break(raw_s)
        cur = ""
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            # 行首跳过普通空格
            if not cur and tok.isspace():
                i += 1
                continue
            cand = cur + tok
            if measure_text_width(cand.rstrip(), font_size, safety_factor) <= max_width:
                cur = cand
                i += 1
                continue

            if not cur:
                # 单个不可断原子自身已超宽：绝不强拆数字+单位或化学式！宁可整块保留并标记 overflow_atom
                out_lines.append(tok.strip())
                warnings.append(f"atomic_token_exceeds_box_width:{strip_markup_tags(tok.strip())}")
                i += 1
                continue

            # 避头规则：如果下一 token 是避头标点，优先随上一行尾部或拉上一 token 下来
            if tok and tok[0] in NO_LINE_START:
                out_lines.append((cur + tok).rstrip())
                cur = ""
                i += 1
                continue

            # 避尾规则：如果当前行末字符是避尾左括号，把该字符挪到下一行
            trimmed = cur.rstrip()
            if trimmed and trimmed[-1] in NO_LINE_END and len(trimmed) > 1:
                moved = trimmed[-1]
                out_lines.append(trimmed[:-1].rstrip())
                cur = moved + tok
            else:
                out_lines.append(trimmed)
                cur = "" if tok.isspace() else tok
            i += 1
        if cur.strip():
            out_lines.append(cur.strip())

    return out_lines, warnings


def normalize_bbox(raw_bbox: Any, anchor: Any = None, default_w: float = 160.0, default_h: float = 48.0) -> Tuple[List[float], bool]:
    """统一将 bbox 转为 [x, y, w, h]，并返回 (bbox_xywh, was_estimated)。"""
    if isinstance(raw_bbox, dict):
        if "width" in raw_bbox or "w" in raw_bbox:
            x = float(raw_bbox.get("x", 0))
            y = float(raw_bbox.get("y", 0))
            w = float(raw_bbox.get("width", raw_bbox.get("w", default_w)))
            h = float(raw_bbox.get("height", raw_bbox.get("h", default_h)))
            return [x, y, max(w, 1.0), max(h, 1.0)], False
        if "x2" in raw_bbox and "y2" in raw_bbox:
            x1 = float(raw_bbox.get("x1", raw_bbox.get("x", 0)))
            y1 = float(raw_bbox.get("y1", raw_bbox.get("y", 0)))
            x2 = float(raw_bbox["x2"])
            y2 = float(raw_bbox["y2"])
            return [min(x1, x2), min(y1, y2), max(abs(x2 - x1), 1.0), max(abs(y2 - y1), 1.0)], False
    if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4:
        a, b, c, d = (float(v) for v in raw_bbox)
        return [a, b, max(c, 1.0), max(d, 1.0)], False
    if isinstance(anchor, (list, tuple)) and len(anchor) == 2:
        ax, ay = float(anchor[0]), float(anchor[1])
        return [ax - default_w / 2.0, ay - default_h / 2.0, default_w, default_h], True
    if isinstance(anchor, dict) and "x" in anchor and "y" in anchor:
        ax, ay = float(anchor["x"]), float(anchor["y"])
        return [ax - default_w / 2.0, ay - default_h / 2.0, default_w, default_h], True
    return [0.0, 0.0, default_w, default_h], True


def xywh_to_xyxy(b: Sequence[float]) -> Tuple[float, float, float, float]:
    return (b[0], b[1], b[0] + b[2], b[1] + b[3])


def rects_overlap(a: Sequence[float], b: Sequence[float], margin: float = 0.0) -> bool:
    ax1, ay1, ax2, ay2 = xywh_to_xyxy(a)
    bx1, by1, bx2, by2 = xywh_to_xyxy(b)
    return not (ax2 + margin <= bx1 or bx2 + margin <= ax1 or ay2 + margin <= by1 or by2 + margin <= ay1)


def is_out_of_bounds(box: Sequence[float], canvas_w: Optional[float], canvas_h: Optional[float]) -> bool:
    if canvas_w is None or canvas_h is None:
        return False
    x1, y1, x2, y2 = xywh_to_xyxy(box)
    return x1 < -0.5 or y1 < -0.5 or x2 > canvas_w + 0.5 or y2 > canvas_h + 0.5


def compute_label_layout(
    label: Dict[str, Any],
    default_font_size: float,
    min_font_size: float,
    max_scale_down: float,
    line_height: float,
    secondary_scale: float,
    bilingual_gap_ratio: float,
    safety_factor: float,
) -> Dict[str, Any]:
    """为单个标签计算单语或双语堆叠换行与渲染尺寸，绝不截断文字。"""
    target_text = label.get("target_text") or ""
    bilingual = bool(label.get("bilingual_mode")) and bool(label.get("secondary_text"))
    base_fs = float(label.get("font_size") or default_font_size)
    floor_fs = max(min_font_size, round(base_fs * max_scale_down, 2))
    # 若原始字号已小于 min_font_size，以 min_font_size 为下限提示需放大
    if base_fs < min_font_size:
        floor_fs = min_font_size

    box, box_estimated = normalize_bbox(label.get("bbox"), label.get("anchor"))
    bx, by, bw, bh = box
    # 若只有 anchor 且没有显式 bbox，采用合理的自动初始宽度
    if box_estimated:
        bw = max(bw, 220.0)
        bh = max(bh, base_fs * (4.0 if bilingual else 2.4))
        box = [bx, by, bw, bh]

    warnings: List[str] = []
    if not target_text:
        return {
            "id": label["id"],
            "lines": [],
            "line_specs": [],
            "font_size": base_fs,
            "secondary_font_size": None,
            "required_width": 0.0,
            "required_height": 0.0,
            "original_bbox": [round(v, 2) for v in box],
            "bbox": [round(v, 2) for v in box],
            "box_estimated": box_estimated,
            "overflow": False,
            "scale_ratio": 1.0,
            "suggested_bbox": None,
            "displacement": [0.0, 0.0],
            "displacement_distance": 0.0,
            "leader_line_needed": False,
            "warnings": ["empty_target_text"],
            "status": "EMPTY",
        }

    # 逐档尝试字号（从 base_fs 降到 floor_fs，每次降 0.5）
    candidates: List[float] = []
    fs = base_fs
    while fs >= floor_fs - 1e-6:
        candidates.append(round(max(fs, floor_fs), 2))
        if abs(fs - floor_fs) < 1e-6:
            break
        fs = round(fs - 0.5, 2)
    if not candidates:
        candidates = [floor_fs]

    chosen: Optional[Dict[str, Any]] = None
    best_attempt: Optional[Dict[str, Any]] = None

    for try_fs in candidates:
        sec_fs = round(max(min_font_size * 0.9, try_fs * secondary_scale), 2) if bilingual else None
        if sec_fs is not None and sec_fs < min_font_size:
            sec_fs = min_font_size

        wrap_w = max(bw - 4.0, 12.0)
        if bilingual:
            p_lines, p_warn = wrap_line_smart(label.get("primary_text") or "", wrap_w, try_fs, safety_factor)
            s_lines, s_warn = wrap_line_smart(label.get("secondary_text") or "", wrap_w, sec_fs or try_fs, safety_factor)
            all_warn = p_warn + s_warn
            line_specs: List[Dict[str, Any]] = []
            y_cursor = 0.0
            max_lw = 0.0
            for ln in p_lines:
                lw = measure_text_width(ln, try_fs, safety_factor)
                max_lw = max(max_lw, lw)
                line_specs.append({"text": ln, "role": "primary", "font_size": try_fs, "width": round(lw, 2), "y_offset": round(y_cursor, 2)})
                y_cursor += try_fs * line_height
            if p_lines and s_lines:
                y_cursor += (sec_fs or try_fs) * bilingual_gap_ratio
            for ln in s_lines:
                lw = measure_text_width(ln, sec_fs or try_fs, safety_factor)
                max_lw = max(max_lw, lw)
                line_specs.append({"text": ln, "role": "secondary", "font_size": sec_fs, "width": round(lw, 2), "y_offset": round(y_cursor, 2)})
                y_cursor += (sec_fs or try_fs) * line_height
            req_h = y_cursor
            lines_plain = p_lines + s_lines
        else:
            p_lines, all_warn = wrap_line_smart(target_text, wrap_w, try_fs, safety_factor)
            line_specs = []
            y_cursor = 0.0
            max_lw = 0.0
            for ln in p_lines:
                lw = measure_text_width(ln, try_fs, safety_factor)
                max_lw = max(max_lw, lw)
                line_specs.append({"text": ln, "role": "primary", "font_size": try_fs, "width": round(lw, 2), "y_offset": round(y_cursor, 2)})
                y_cursor += try_fs * line_height
            req_h = y_cursor
            lines_plain = p_lines

        fits_w = max_lw <= bw + 0.5
        fits_h = req_h <= bh + 0.5
        attempt = {
            "try_fs": try_fs,
            "sec_fs": sec_fs,
            "lines": lines_plain,
            "line_specs": line_specs,
            "req_w": max_lw,
            "req_h": req_h,
            "fits": fits_w and fits_h and not any(w.startswith("atomic_token_exceeds") for w in all_warn),
            "warnings": all_warn,
        }
        best_attempt = attempt
        if attempt["fits"]:
            chosen = attempt
            break

    res = chosen or best_attempt
    assert res is not None
    warnings.extend(res["warnings"])

    scale_ratio = round(res["try_fs"] / base_fs, 3) if base_fs > 0 else 1.0
    if scale_ratio < 1.0:
        warnings.append(f"font_scaled_down:{base_fs}->{res['try_fs']}")
    if res["try_fs"] < min_font_size:
        warnings.append(f"font_below_min_floor:{res['try_fs']}<{min_font_size}")

    overflow = not res["fits"]
    suggested_bbox = None
    # 使用实际渲染占据的紧凑框做碰撞检测（若超出原框，使用实际所需尺寸以便精确检测碰撞！）
    eff_w = max(bw, res["req_w"] + 4.0) if not box_estimated else max(res["req_w"] + 6.0, 20.0)
    eff_h = max(bh, res["req_h"] + 2.0) if not box_estimated else max(res["req_h"] + 4.0, 12.0)
    align = str(label.get("align") or "center").lower()
    if align in ("start", "left"):
        eff_x = bx
    elif align in ("end", "right"):
        eff_x = bx + bw - eff_w
    else:
        eff_x = bx + (bw - eff_w) / 2.0
    eff_y = by + (bh - eff_h) / 2.0 if box_estimated else by
    eff_box = [eff_x, eff_y, eff_w, eff_h]

    if overflow:
        warnings.append("OVERFLOW_NEEDS_BOX_EXPANSION")
        suggested_bbox = [round(eff_x, 2), round(eff_y, 2), round(res["req_w"] + 8.0, 2), round(res["req_h"] + 6.0, 2)]

    return {
        "id": label["id"],
        "lines": res["lines"],
        "line_specs": res["line_specs"],
        "font_size": res["try_fs"],
        "secondary_font_size": res["sec_fs"],
        "required_width": round(res["req_w"], 2),
        "required_height": round(res["req_h"], 2),
        "original_bbox": [round(v, 2) for v in box],
        "bbox": [round(v, 2) for v in eff_box],
        "box_estimated": box_estimated,
        "overflow": overflow,
        "scale_ratio": scale_ratio,
        "suggested_bbox": suggested_bbox,
        "displacement": [0.0, 0.0],
        "displacement_distance": 0.0,
        "leader_line_needed": False,
        "warnings": sorted(set(warnings)),
        "status": "OVERFLOW" if overflow else "OK",
    }


def _extract_svg_protected_regions(svg_path: Path, canvas_w: float, canvas_h: float) -> List[Dict[str, Any]]:
    """可选：从 SVG 提取非文本主要几何图形包围盒（自动忽略全画布背景矩形）。"""
    regions: List[Dict[str, Any]] = []
    txt, _, _ = read_text_auto(svg_path)
    root = ET.fromstring(txt)
    canvas_area = max(canvas_w * canvas_h, 1.0)
    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1] if "}" in elem.tag else elem.tag
        try:
            if tag == "rect":
                x = float(elem.attrib.get("x", 0))
                y = float(elem.attrib.get("y", 0))
                w = float(elem.attrib.get("width", 0))
                h = float(elem.attrib.get("height", 0))
                if w * h > 0 and (w * h) / canvas_area < 0.75:
                    regions.append({"name": elem.attrib.get("id") or "svg_rect", "bbox": [x, y, w, h]})
            elif tag == "circle":
                cx = float(elem.attrib.get("cx", 0))
                cy = float(elem.attrib.get("cy", 0))
                r = float(elem.attrib.get("r", 0))
                if r > 0:
                    regions.append({"name": elem.attrib.get("id") or "svg_circle", "bbox": [cx - r, cy - r, 2 * r, 2 * r]})
        except ValueError:
            continue
    return regions


def detect_all_collisions(
    items: List[Dict[str, Any]],
    protected_regions: List[Dict[str, Any]],
    canvas_w: Optional[float],
    canvas_h: Optional[float],
    margin: float,
) -> Dict[str, Any]:
    pair_collisions: List[Dict[str, Any]] = []
    protected_overlaps: List[Dict[str, Any]] = []
    oob_ids: List[str] = []

    for i in range(len(items)):
        bi = items[i]["bbox"]
        if is_out_of_bounds(bi, canvas_w, canvas_h):
            oob_ids.append(items[i]["id"])
        for j in range(i + 1, len(items)):
            bj = items[j]["bbox"]
            if rects_overlap(bi, bj, margin=margin):
                pair_collisions.append({"a": items[i]["id"], "b": items[j]["id"]})
        for preg in protected_regions:
            pbox, _ = normalize_bbox(preg.get("bbox"))
            if rects_overlap(bi, pbox, margin=margin):
                protected_overlaps.append({"label": items[i]["id"], "region": preg.get("name", "protected")})

    return {
        "collision_count": len(pair_collisions),
        "collisions": pair_collisions,
        "protected_overlap_count": len(protected_overlaps),
        "protected_overlaps": protected_overlaps,
        "out_of_bounds_count": len(oob_ids),
        "out_of_bounds_ids": oob_ids,
    }


def resolve_collisions(
    items: List[Dict[str, Any]],
    protected_regions: List[Dict[str, Any]],
    canvas_w: Optional[float],
    canvas_h: Optional[float],
    margin: float,
    max_shift_radius: float = 120.0,
) -> List[Dict[str, Any]]:
    """确定性最小位移 8 方向避让求解器（绝不越界、尽量远离受保护区域与其他标签）。"""
    dirs = [(0, -1), (0, 1), (1, 0), (-1, 0), (1, -1), (-1, -1), (1, 1), (-1, 1)]
    placed: List[List[float]] = []

    def _conflicts_with(box: List[float], existing: List[List[float]]) -> int:
        cnt = 0
        if is_out_of_bounds(box, canvas_w, canvas_h):
            cnt += 10
        for e in existing:
            if rects_overlap(box, e, margin=margin):
                cnt += 2
        for preg in protected_regions:
            pbox, _ = normalize_bbox(preg.get("bbox"))
            if rects_overlap(box, pbox, margin=margin):
                cnt += 3
        return cnt

    # 先按原始顺序占位，后出现者若冲突则寻找最小位移
    for idx, it in enumerate(items):
        orig = list(it["bbox"])
        score0 = _conflicts_with(orig, placed)
        if score0 == 0:
            placed.append(orig)
            continue

        best_box = orig
        best_score = score0
        best_dist = 0.0
        # 步长从 4px 递增到 max_shift_radius
        step = max(4.0, round(it["font_size"] * 0.4, 1))
        radius = step
        found_clean = False
        while radius <= max_shift_radius:
            for dx, dy in dirs:
                cand = [orig[0] + dx * radius, orig[1] + dy * radius, orig[2], orig[3]]
                # 限制在画布内再评分
                sc = _conflicts_with(cand, placed)
                # 也要尽量不撞上后面尚未移动的标签的原始框
                for k in range(idx + 1, len(items)):
                    if rects_overlap(cand, items[k]["bbox"], margin=margin):
                        sc += 1
                dist = math.hypot(dx * radius, dy * radius)
                if sc < best_score or (sc == best_score and dist < best_dist):
                    best_score = sc
                    best_box = cand
                    best_dist = dist
                if sc == 0:
                    found_clean = True
                    break
            if found_clean:
                break
            radius += step

        shift_x = round(best_box[0] - orig[0], 2)
        shift_y = round(best_box[1] - orig[1], 2)
        dist_final = round(math.hypot(shift_x, shift_y), 2)
        it["bbox"] = [round(v, 2) for v in best_box]
        it["displacement"] = [shift_x, shift_y]
        it["displacement_distance"] = dist_final
        if dist_final >= max(12.0, it["font_size"] * 0.8):
            it["leader_line_needed"] = True
            it["warnings"] = sorted(set(it["warnings"] + ["LEADER_LINE_RECOMMENDED"]))
        if best_score > 0:
            it["warnings"] = sorted(set(it["warnings"] + ["UNRESOLVED_COLLISION_OR_OOB"]))
        placed.append(best_box)

    return items


def build_layout_report(
    plan: Dict[str, Any],
    default_font_size: Optional[float] = None,
    min_font_size: Optional[float] = None,
    max_scale_down: float = 0.75,
    line_height: float = 1.25,
    secondary_scale: float = 0.85,
    bilingual_gap_ratio: float = 0.28,
    safety_factor: float = 1.06,
    margin: float = 2.0,
    canvas_width: Optional[float] = None,
    canvas_height: Optional[float] = None,
    apply_avoidance: bool = False,
    protected_svg: Optional[Path] = None,
) -> Dict[str, Any]:
    canvas = plan.get("canvas") or {}
    cw = float(canvas_width) if canvas_width is not None else (float(canvas["width"]) if canvas.get("width") else None)
    ch = float(canvas_height) if canvas_height is not None else (float(canvas["height"]) if canvas.get("height") else None)
    unit = canvas.get("unit", "px")

    font_req = plan.get("font_requirements") or {}
    if default_font_size is None:
        default_font_size = float(font_req.get("base_font_size") or font_req.get("font_size") or (14.0 if unit == "px" else 12.0))
    if min_font_size is None:
        min_font_size = float(font_req.get("min_font_size") or (9.0 if unit == "px" else 7.0))

    protected_regions = list(plan.get("protected_regions") or [])
    if protected_svg and protected_svg.is_file() and cw and ch:
        protected_regions.extend(_extract_svg_protected_regions(protected_svg, cw, ch))

    items = [
        compute_label_layout(
            label=lbl,
            default_font_size=default_font_size,
            min_font_size=min_font_size,
            max_scale_down=max_scale_down,
            line_height=line_height,
            secondary_scale=secondary_scale,
            bilingual_gap_ratio=bilingual_gap_ratio,
            safety_factor=safety_factor,
        )
        for lbl in plan.get("labels", [])
    ]

    before_stats = detect_all_collisions(items, protected_regions, cw, ch, margin)
    if apply_avoidance and (
        before_stats["collision_count"] > 0
        or before_stats["protected_overlap_count"] > 0
        or before_stats["out_of_bounds_count"] > 0
    ):
        items = resolve_collisions(items, protected_regions, cw, ch, margin)
    after_stats = detect_all_collisions(items, protected_regions, cw, ch, margin)

    # 同步逐标签碰撞/越界状态
    coll_ids = set()
    for pair in after_stats["collisions"]:
        coll_ids.add(pair["a"])
        coll_ids.add(pair["b"])
    prot_ids = {p["label"] for p in after_stats["protected_overlaps"]}
    oob_set = set(after_stats["out_of_bounds_ids"])

    overflow_ids: List[str] = []
    for it in items:
        it["in_collision"] = it["id"] in coll_ids
        it["overlaps_protected"] = it["id"] in prot_ids
        it["out_of_bounds"] = it["id"] in oob_set
        if it["overflow"]:
            overflow_ids.append(it["id"])
        if it["in_collision"] or it["overlaps_protected"] or it["out_of_bounds"] or it["overflow"]:
            it["status"] = "NEEDS_ADJUSTMENT"

    ok = (
        after_stats["collision_count"] == 0
        and after_stats["protected_overlap_count"] == 0
        and after_stats["out_of_bounds_count"] == 0
        and not overflow_ids
    )

    return {
        "case_id": plan.get("case_id", "unknown_case"),
        "target_language": plan.get("target_language", "unspecified"),
        "canvas": {"width": cw, "height": ch, "unit": unit},
        "parameters": {
            "default_font_size": default_font_size,
            "min_font_size": min_font_size,
            "max_scale_down": max_scale_down,
            "line_height": line_height,
            "secondary_scale": secondary_scale,
            "bilingual_gap_ratio": bilingual_gap_ratio,
            "safety_factor": safety_factor,
            "margin": margin,
            "apply_avoidance": apply_avoidance,
        },
        "protected_regions_count": len(protected_regions),
        "before_avoidance": before_stats,
        "after_avoidance": after_stats,
        "overflow_count": len(overflow_ids),
        "overflow_ids": overflow_ids,
        "collision_count": after_stats["collision_count"],
        "protected_overlap_count": after_stats["protected_overlap_count"],
        "out_of_bounds_count": after_stats["out_of_bounds_count"],
        "layout_ok": ok,
        "labels": items,
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="中英双语科研标签确定性排版与碰撞避让引擎")
    parser.add_argument("--plan", type=Path, required=True, help="label_plan.json 路径")
    parser.add_argument("--out", type=Path, required=True, help="输出 layout_report.json 路径")
    parser.add_argument("--default-font-size", type=float, default=None)
    parser.add_argument("--min-font-size", type=float, default=None)
    parser.add_argument("--max-scale-down", type=float, default=0.75)
    parser.add_argument("--line-height", type=float, default=1.25)
    parser.add_argument("--secondary-scale", type=float, default=0.85)
    parser.add_argument("--bilingual-gap-ratio", type=float, default=0.28)
    parser.add_argument("--safety-factor", type=float, default=1.06)
    parser.add_argument("--margin", type=float, default=2.0)
    parser.add_argument("--canvas-width", type=float, default=None)
    parser.add_argument("--canvas-height", type=float, default=None)
    parser.add_argument("--protected-svg", type=Path, default=None, help="可选：从 SVG 提取非文本几何保护区")
    parser.add_argument("--apply-avoidance", action="store_true", help="启用自动避让位移")
    args = parser.parse_args(argv)

    plan, _, _ = read_json_auto(args.plan)
    report = build_layout_report(
        plan=plan,
        default_font_size=args.default_font_size,
        min_font_size=args.min_font_size,
        max_scale_down=args.max_scale_down,
        line_height=args.line_height,
        secondary_scale=args.secondary_scale,
        bilingual_gap_ratio=args.bilingual_gap_ratio,
        safety_factor=args.safety_factor,
        margin=args.margin,
        canvas_width=args.canvas_width,
        canvas_height=args.canvas_height,
        apply_avoidance=args.apply_avoidance,
        protected_svg=args.protected_svg,
    )
    atomic_write_json(args.out, report)
    print(
        json.dumps(
            {
                "layout_ok": report["layout_ok"],
                "collision_count": report["collision_count"],
                "protected_overlap_count": report["protected_overlap_count"],
                "out_of_bounds_count": report["out_of_bounds_count"],
                "overflow_count": report["overflow_count"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
