#!/usr/bin/env python3
"""双模式文本改图执行器：SVG 精确 XML 替换（非目标图形哈希零改动）+ 生图模型逐字保真提示词包 + 可选 PIL 叠字修补。"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from text_common import (
    atomic_write_json,
    atomic_write_text,
    canonical_svg_nontext_hash,
    collapse_ws,
    has_cjk,
    normalize_nfc,
    read_json_auto,
    read_text_auto,
)

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)

# 关键易错符号 -> Unicode 码位提示（用于生图模型逐字保真锁定）
CRITICAL_SYMBOLS = {
    "µ": "MICRO SIGN",
    "μ": "GREEK SMALL LETTER MU",
    "−": "MINUS SIGN",
    "±": "PLUS-MINUS SIGN",
    "°": "DEGREE SIGN",
    "℃": "DEGREE CELSIUS",
    "×": "MULTIPLICATION SIGN",
    "·": "MIDDLE DOT",
    "≤": "LESS-THAN OR EQUAL TO",
    "≥": "GREATER-THAN OR EQUAL TO",
    "≈": "ALMOST EQUAL TO",
    "≠": "NOT EQUAL TO",
    "→": "RIGHTWARDS ARROW",
    "α": "GREEK SMALL LETTER ALPHA",
    "β": "GREEK SMALL LETTER BETA",
    "γ": "GREEK SMALL LETTER GAMMA",
    "δ": "GREEK SMALL LETTER DELTA",
    "Δ": "GREEK CAPITAL LETTER DELTA",
    "²": "SUPERSCRIPT TWO",
    "³": "SUPERSCRIPT THREE",
    "⁻": "SUPERSCRIPT MINUS",
    "⁺": "SUPERSCRIPT PLUS",
    "₀": "SUBSCRIPT ZERO",
    "₁": "SUBSCRIPT ONE",
    "₂": "SUBSCRIPT TWO",
    "₃": "SUBSCRIPT THREE",
    "₄": "SUBSCRIPT FOUR",
}


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _svg_tag(name: str, use_ns: bool) -> str:
    return f"{{{SVG_NS}}}{name}" if use_ns else name


def _critical_symbol_notes(text: str) -> List[str]:
    notes: List[str] = []
    seen = set()
    for ch in text or "":
        if ch in CRITICAL_SYMBOLS and ch not in seen:
            seen.add(ch)
            notes.append(f"'{ch}' (U+{ord(ch):04X} {CRITICAL_SYMBOLS[ch]})")
    return notes


def _split_script_runs(text: str) -> List[Tuple[str, str]]:
    """将文本拆成 [('normal'|'sup'|'sub', segment), ...] 以便精确渲染上下标。"""
    runs: List[Tuple[str, str]] = []
    pos = 0
    for m in re.finditer(r"<\s*(sup|sub)\s*>(.*?)<\s*/\s*\1\s*>", text or "", flags=re.I | re.S):
        if m.start() > pos:
            runs.append(("normal", text[pos : m.start()]))
        runs.append((m.group(1).lower(), m.group(2)))
        pos = m.end()
    if pos < len(text or ""):
        runs.append(("normal", text[pos:]))
    return runs or [("normal", "")]


def _append_cjk_fallback(font_family: Optional[str], needs_cjk: bool) -> str:
    base = (font_family or "Arial, Helvetica, sans-serif").strip()
    if not needs_cjk:
        return base
    low = base.lower()
    if any(k in low for k in ("noto sans cjk", "source han", "microsoft yahei", "pingfang", "simhei", "wenquanyi")):
        return base
    return f"{base}, 'Noto Sans CJK SC', 'Source Han Sans SC', 'Microsoft YaHei', 'PingFang SC', sans-serif"


def apply_svg_edits(
    source_svg: Path,
    out_svg: Path,
    plan: Dict[str, Any],
    layout: Dict[str, Any],
) -> Dict[str, Any]:
    """对 SVG 执行精确 XML 文本替换，并校验非目标图形规范化结构哈希零变化。"""
    src_text, _, _ = read_text_auto(source_svg)
    pre_hash = canonical_svg_nontext_hash(src_text)
    root = ET.fromstring(src_text)
    use_ns = root.tag.startswith(f"{{{SVG_NS}}}")

    text_nodes = [e for e in root.iter() if _local_tag(e.tag) == "text"]
    layout_map = {item["id"]: item for item in layout.get("labels", [])}
    line_height = float((layout.get("parameters") or {}).get("line_height", 1.25))

    applied: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    ambiguous: List[Dict[str, Any]] = []
    used_nodes = set()

    for lbl in plan.get("labels", []):
        lid = lbl["id"]
        target_text = lbl.get("target_text") or ""
        if not target_text:
            skipped.append({"id": lid, "reason": "empty_target_text_or_unmapped"})
            continue

        # 1) 优先按 svg_id 精确匹配
        matched: Optional[ET.Element] = None
        svg_id = lbl.get("svg_id")
        if svg_id:
            cands = [
                n for n in text_nodes
                if id(n) not in used_nodes and (n.attrib.get("id") == svg_id or n.attrib.get("data-label-id") == svg_id)
            ]
            if len(cands) == 1:
                matched = cands[0]
            elif len(cands) > 1:
                ambiguous.append({"id": lid, "reason": f"duplicate_svg_id:{svg_id}"})
                continue

        # 2) 按 source_text 匹配
        if matched is None and lbl.get("source_text"):
            src_key = collapse_ws(normalize_nfc(lbl["source_text"]))
            cands = [
                n for n in text_nodes
                if id(n) not in used_nodes and collapse_ws(normalize_nfc("".join(n.itertext()))) == src_key
            ]
            if len(cands) == 1:
                matched = cands[0]
            elif len(cands) > 1:
                ambiguous.append({"id": lid, "reason": f"multiple_nodes_match_source_text:{lbl['source_text']}"})
                continue

        # 3) 按 anchor 最近邻匹配（仅在有明确 anchor 且唯一最接近 < 15px 时）
        if matched is None and isinstance(lbl.get("anchor"), (list, tuple)) and len(lbl["anchor"]) == 2:
            ax, ay = float(lbl["anchor"][0]), float(lbl["anchor"][1])
            scored: List[Tuple[float, ET.Element]] = []
            for n in text_nodes:
                if id(n) in used_nodes:
                    continue
                try:
                    nx = float(n.attrib.get("x", ""))
                    ny = float(n.attrib.get("y", ""))
                    d = ((nx - ax) ** 2 + (ny - ay) ** 2) ** 0.5
                    if d <= 15.0:
                        scored.append((d, n))
                except ValueError:
                    continue
            scored.sort(key=lambda t: t[0])
            if len(scored) == 1 or (len(scored) > 1 and scored[1][0] - scored[0][0] > 3.0):
                matched = scored[0][1]

        if matched is None:
            skipped.append({"id": lid, "reason": "no_matching_svg_text_node"})
            continue

        used_nodes.add(id(matched))
        linfo = layout_map.get(lid, {})
        line_specs = linfo.get("line_specs") or [
            {"text": target_text, "role": "primary", "font_size": float(lbl.get("font_size") or 12.0)}
        ]

        # 计算锚点坐标（如有避让位移则同步平移 x/y）
        disp = linfo.get("displacement") or [0.0, 0.0]
        try:
            orig_x = float(matched.attrib.get("x", "0"))
            orig_y = float(matched.attrib.get("y", "0"))
        except ValueError:
            orig_x, orig_y = 0.0, 0.0
        new_x = orig_x + float(disp[0])
        new_y = orig_y + float(disp[1])

        # 更新字体族（若含中文则追加常见 CJK 回退字体）与字号
        needs_cjk = has_cjk(target_text)
        base_ff = lbl.get("font_family") or matched.attrib.get("font-family")
        matched.attrib["font-family"] = _append_cjk_fallback(base_ff, needs_cjk)
        if lbl.get("color"):
            matched.attrib["fill"] = str(lbl["color"])
        prim_fs = float(linfo.get("font_size") or matched.attrib.get("font-size") or 12.0)
        matched.attrib["font-size"] = f"{prim_fs:g}"
        matched.attrib["x"] = f"{new_x:g}"
        matched.attrib["y"] = f"{new_y:g}"
        matched.attrib["data-label-id"] = lid
        if lbl.get("align") in ("start", "middle", "end"):
            matched.attrib["text-anchor"] = lbl["align"]
        elif lbl.get("align") == "left":
            matched.attrib["text-anchor"] = "start"
        elif lbl.get("align") == "right":
            matched.attrib["text-anchor"] = "end"
        elif lbl.get("align") == "center":
            matched.attrib["text-anchor"] = "middle"

        # 清空原文本和旧 tspan 后精确重建多行与上下标 tspan
        matched.text = None
        for child in list(matched):
            matched.remove(child)

        # 多行垂直居中微调：以原 y 为中心或首行基线
        total_lines = len(line_specs)
        prev_fs = prim_fs
        for lidx, spec in enumerate(line_specs):
            ltxt = spec["text"]
            lfs = float(spec.get("font_size") or prim_fs)
            if lidx == 0:
                dy_val = 0.0 if total_lines == 1 else -((total_lines - 1) * prim_fs * line_height) * 0.35
            else:
                gap = (lfs * 0.28) if spec.get("role") == "secondary" and line_specs[lidx - 1].get("role") == "primary" else 0.0
                dy_val = max(prev_fs, lfs) * line_height + gap
            runs = _split_script_runs(ltxt)
            first_run = True
            for rkind, rseg in runs:
                ts = ET.SubElement(matched, _svg_tag("tspan", use_ns))
                if first_run:
                    ts.attrib["x"] = f"{new_x:g}"
                    ts.attrib["dy"] = f"{dy_val:.2f}"
                    if lidx > 0:
                        ts.attrib["data-newline"] = "1"
                    first_run = False
                if rkind == "sup":
                    ts.attrib["baseline-shift"] = "super"
                    ts.attrib["font-size"] = f"{lfs * 0.72:.2f}"
                elif rkind == "sub":
                    ts.attrib["baseline-shift"] = "sub"
                    ts.attrib["font-size"] = f"{lfs * 0.72:.2f}"
                elif spec.get("role") == "secondary":
                    ts.attrib["font-size"] = f"{lfs:g}"
                else:
                    ts.attrib["font-size"] = f"{lfs:g}"
                ts.text = rseg
            prev_fs = lfs

        applied.append(
            {
                "id": lid,
                "svg_node_id": matched.attrib.get("id") or matched.attrib.get("data-label-id"),
                "target_text": target_text,
                "line_count": total_lines,
                "font_size": prim_fs,
                "secondary_font_size": linfo.get("secondary_font_size"),
                "displacement": disp,
            }
        )

    out_xml = ET.tostring(root, encoding="unicode", xml_declaration=False)
    if not out_xml.startswith("<?xml"):
        out_xml = '<?xml version="1.0" encoding="UTF-8"?>\n' + out_xml + "\n"
    post_hash = canonical_svg_nontext_hash(out_xml)
    hash_match = pre_hash == post_hash
    if not hash_match:
        raise RuntimeError(f"SVG 非目标图形结构哈希不一致！pre={pre_hash} post={post_hash}")

    atomic_write_text(out_svg, out_xml, encoding="utf-8")
    return {
        "mode": "svg",
        "source_svg": source_svg.name,
        "output_svg": out_svg.name,
        "nontext_hash_before": pre_hash,
        "nontext_hash_after": post_hash,
        "nontext_structure_unchanged": hash_match,
        "applied_count": len(applied),
        "applied": applied,
        "skipped": skipped,
        "ambiguous": ambiguous,
    }


def generate_prompt_pack(
    plan: Dict[str, Any],
    layout: Dict[str, Any],
    out_dir: Path,
    prefix: str = "edit_prompts",
) -> Dict[str, Any]:
    """生成用于生图/局部编辑模型的逐字保真提示词包（JSON + MD）。"""
    target_lang = plan.get("target_language", "unspecified")
    layout_map = {item["id"]: item for item in layout.get("labels", [])}
    primary_lang = (plan.get("language_policy") or {}).get("primary_language", "zh")

    entries: List[Dict[str, Any]] = []
    md_lines: List[str] = [
        f"# 生图/局部编辑逐字保真提示词包（`{plan.get('case_id')}`）",
        "",
        "## 硬性约束（必须原样传入生图/编辑模型）",
        f"- **目标输出语言**：仅限 **`{target_lang}`**（**严禁**因为任务提示词为中文就翻译要求保持英文的标签；**严禁**额外生成未要求的语言版本）。",
        "- **零删改、零意译**：逐字复制下方「目标准确文本」，禁止缩写、润色、自行翻译术语或删除任何科学限定语（如 `significant`、`approximate`、`in vitro`、`n = 5`、`p < 0.05`、`mean ± SD`、`(a.u.)`）。",
        "- **非目标图形 100% 冻结**：除下表列出的文字区域外，严禁改动原图的曲线、柱体、散点、误差棒、颜色、坐标轴刻度线、箭头/指示关系、图例图标、子图编号与背景纹理。",
        "- **排版要求**：严格遵循每条建议的换行边界与字号层级（双语为主语言在上略大、次语言在下略小，行距清晰，禁止重叠或遮挡数据区）。",
        "",
        "## 逐标签精确替换指令",
        "",
    ]

    for lbl in plan.get("labels", []):
        lid = lbl["id"]
        li = layout_map.get(lid, {})
        tgt = lbl.get("target_text") or ""
        sym_notes = _critical_symbol_notes(tgt)
        lines = li.get("lines") or ([tgt] if tgt else [])
        bbox = li.get("bbox") or lbl.get("bbox")
        disp = li.get("displacement") or [0.0, 0.0]

        entry = {
            "id": lid,
            "location": lbl.get("location", ""),
            "source_text": lbl.get("source_text", ""),
            "target_text_exact": tgt,
            "suggested_lines": lines,
            "primary_font_size": li.get("font_size"),
            "secondary_font_size": li.get("secondary_font_size"),
            "bilingual_primary_on_top": primary_lang if lbl.get("bilingual_mode") else None,
            "target_bbox_xywh": bbox,
            "displacement_xy": disp,
            "leader_line_needed": bool(li.get("leader_line_needed")),
            "critical_symbols_unicode": sym_notes,
            "resolution_status": lbl.get("resolution_status"),
            "do_not_translate_or_shorten": True,
        }
        entries.append(entry)

        md_lines.append(f"### 标签 `{lid}`（位置：{lbl.get('location') or '见原图'}）")
        md_lines.append(f"- 原文：`{lbl.get('source_text')}`")
        if tgt:
            md_lines.append(f"- **目标准确文本（逐字锁定）**：`{tgt.replace(chr(10), ' / ')}`")
            md_lines.append(f"- 推荐换行（`|` 表示换行，禁止在单位/数值/化学式内部断开）：`{' | '.join(lines)}`")
        else:
            md_lines.append("- **状态**：`UNMAPPED_GLOSSARY`（缺少给定文本或已确认对照表，禁止自行猜译！）")
        if li.get("font_size"):
            fs_txt = f"主字号 {li['font_size']}"
            if li.get("secondary_font_size"):
                fs_txt += f"，次字号 {li['secondary_font_size']}（主语言 `{primary_lang}` 在上，次语言在下）"
            md_lines.append(f"- 字号与层级：{fs_txt}")
        if bbox:
            md_lines.append(f"- 目标框 `[x, y, w, h]`：`{bbox}`（避让位移 `{disp}`）")
        if li.get("leader_line_needed"):
            md_lines.append("- 指示线提示：移动距离较大，若不改动原图箭头无法清晰指向，请加极细中性指引线并核查不遮挡数据。")
        if sym_notes:
            md_lines.append(f"- 关键符号码位核对：{', '.join(sym_notes)}")
        md_lines.append("")

    md_lines.extend(
        [
            "## 生图/编辑后强制回读核验清单",
            "1. 逐字核对输出图稿中每个标签是否与「目标准确文本」**100% 一致**（重点排查生图模型最易错的 `µM` vs `mM`、`−` vs `+`、`±` 丢失、`₂/²` 变普通数字、`p < 0.05` 截断、限定语删词）。",
            "2. 核对语言版本是否严格为 `" + target_lang + "`（目标 `en` 时图稿中绝对不能残存或新增中文！）。",
            "3. 将人工/视觉/OCR 逐字回读结果写入 `/app/work/observed_labels.json` 后，再运行 `audit_labels.py` 与 `verify_labels.py`。",
            "4. 若任意标签存在错字、符号缺失或遮挡，仅针对出错区域定向重绘，最多迭代 2–3 轮。",
            "",
        ]
    )

    pack = {
        "case_id": plan.get("case_id"),
        "target_language": target_lang,
        "do_not_generate_extra_languages": True,
        "font_requirements": plan.get("font_requirements") or {},
        "labels": entries,
    }
    json_path = out_dir / f"{prefix}.json"
    md_path = out_dir / f"{prefix}.md"
    atomic_write_json(json_path, pack)
    atomic_write_text(md_path, "\n".join(md_lines), encoding="utf-8")
    return {"prompt_json": json_path.name, "prompt_md": md_path.name, "label_count": len(entries)}


def _probe_system_fonts(needs_cjk: bool, user_font: Optional[str] = None) -> Optional[str]:
    """动态探测系统字体路径（兼容 Linux/Windows，不含任何个人路径硬编码）。"""
    candidates: List[str] = []
    if user_font and Path(user_font).is_file():
        return user_font
    if os.name == "nt":
        win_fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        if needs_cjk:
            candidates.extend(
                [
                    str(win_fonts / "msyh.ttc"),
                    str(win_fonts / "simhei.ttf"),
                    str(win_fonts / "simsun.ttc"),
                    str(win_fonts / "msjh.ttc"),
                ]
            )
        else:
            candidates.extend(
                [
                    str(win_fonts / "arial.ttf"),
                    str(win_fonts / "segoeui.ttf"),
                    str(win_fonts / "calibri.ttf"),
                    str(win_fonts / "msyh.ttc"),
                ]
            )
    else:
        linux_dirs = [
            "/usr/share/fonts",
            "/usr/local/share/fonts",
        ]
        names_cjk = ("NotoSansCJK", "NotoSansSC", "SourceHanSans", "WenQuanYi", "DroidSansFallback", "wqy-zenhei", "wqy-microhei")
        names_en = ("DejaVuSans.ttf", "LiberationSans-Regular.ttf", "NotoSans-Regular.ttf", "FreeSans.ttf")
        for d in linux_dirs:
            dp = Path(d)
            if not dp.is_dir():
                continue
            for p in dp.rglob("*"):
                if p.suffix.lower() not in (".ttf", ".otf", ".ttc"):
                    continue
                if needs_cjk and any(k.lower() in p.name.lower() for k in names_cjk):
                    candidates.append(str(p))
                elif not needs_cjk and p.name in names_en:
                    candidates.append(str(p))
    for c in candidates:
        if Path(c).is_file():
            return c
    return None


def _sample_border_bg_color(img: Any, box: Tuple[int, int, int, int]) -> Tuple[int, int, int]:
    """采样 erase_bbox 边框一圈像素的中位数作为背景填色。"""
    w, h = img.size
    x1, y1, x2, y2 = box
    rgb = img.convert("RGB")
    samples: List[Tuple[int, int, int]] = []
    for x in range(max(0, x1), min(w, x2), max(1, (x2 - x1) // 20)):
        if y1 - 1 >= 0:
            samples.append(rgb.getpixel((x, y1 - 1)))
        if y2 < h:
            samples.append(rgb.getpixel((x, y2)))
    for y in range(max(0, y1), min(h, y2), max(1, (y2 - y1) // 20)):
        if x1 - 1 >= 0:
            samples.append(rgb.getpixel((x1 - 1, y)))
        if x2 < w:
            samples.append(rgb.getpixel((x2, y)))
    if not samples:
        return (255, 255, 255)
    rs = sorted(s[0] for s in samples)
    gs = sorted(s[1] for s in samples)
    bs = sorted(s[2] for s in samples)
    mid = len(samples) // 2
    return (rs[mid], gs[mid], bs[mid])


def apply_raster_overlay(
    source_image: Path,
    out_image: Path,
    plan: Dict[str, Any],
    layout: Dict[str, Any],
    font_zh: Optional[str] = None,
    font_en: Optional[str] = None,
    bg_mode: str = "auto",
) -> Dict[str, Any]:
    """可选 PIL 精确叠字修补辅助（严格记录目标框外像素变化数）。"""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return {"mode": "raster_overlay", "status": "PIL_UNAVAILABLE", "warning": "未安装 Pillow/PIL，已回退为提示词包模式。"}

    orig = Image.open(source_image).convert("RGBA")
    edited = orig.copy()
    draw = ImageDraw.Draw(edited)
    w, h = edited.size
    layout_map = {item["id"]: item for item in layout.get("labels", [])}
    line_height = float((layout.get("parameters") or {}).get("line_height", 1.25))

    touched_boxes: List[Tuple[int, int, int, int]] = []
    applied: List[Dict[str, Any]] = []
    warnings: List[str] = []

    def _load_font(needs_cjk: bool, size_px: int) -> Any:
        fpath = _probe_system_fonts(needs_cjk, font_zh if needs_cjk else font_en)
        if fpath:
            return ImageFont.truetype(fpath, max(6, size_px)), Path(fpath).name
        warnings.append("PIL_CJK_FONT_MISSING" if needs_cjk else "PIL_LATIN_FONT_MISSING")
        return ImageFont.load_default(), "PIL_default"

    for lbl in plan.get("labels", []):
        lid = lbl["id"]
        tgt = lbl.get("target_text") or ""
        if not tgt:
            continue
        li = layout_map.get(lid, {})
        raw_erase = lbl.get("erase_bbox") or li.get("original_bbox") or lbl.get("bbox")
        raw_draw = li.get("bbox") or raw_erase
        if not raw_erase or len(raw_erase) != 4:
            warnings.append(f"skip_overlay_no_bbox:{lid}")
            continue

        ex, ey, ew, eh = (int(round(float(v))) for v in raw_erase)
        dx, dy, dw, dh = (int(round(float(v))) for v in raw_draw)
        ex1, ey1, ex2, ey2 = max(0, ex), max(0, ey), min(w, ex + ew), min(h, ey + eh)
        dx1, dy1, dx2, dy2 = max(0, dx), max(0, dy), min(w, dx + dw), min(h, dy + dh)

        if bg_mode != "none":
            fill_rgb = _sample_border_bg_color(orig, (ex1, ey1, ex2, ey2)) if bg_mode == "auto" else (255, 255, 255)
            draw.rectangle([ex1, ey1, ex2, ey2], fill=(*fill_rgb, 255))
            touched_boxes.append((ex1, ey1, ex2, ey2))
        touched_boxes.append((dx1, dy1, dx2, dy2))

        line_specs = li.get("line_specs") or [{"text": tgt, "role": "primary", "font_size": float(lbl.get("font_size") or 16)}]
        color = lbl.get("color") or "#111111"
        y_cur = dy1 + 2
        used_fonts = set()
        for spec in line_specs:
            ltxt = re.sub(r"</?(?:sup|sub)>", "", spec["text"], flags=re.I)
            lfs = int(round(float(spec.get("font_size") or 16)))
            fobj, fname = _load_font(has_cjk(ltxt), lfs)
            used_fonts.add(fname)
            draw.text((dx1 + 2, y_cur), ltxt, fill=color, font=fobj)
            y_cur += int(round(lfs * line_height))
        applied.append({"id": lid, "fonts": sorted(used_fonts), "bbox": [dx1, dy1, dx2 - dx1, dy2 - dy1]})

    edited.save(out_image)

    # 校验目标框外像素变化（零污染证明）
    opx = orig.load()
    epx = edited.load()
    outside_changed = 0
    outside_max_diff = 0
    for y in range(h):
        for x in range(w):
            in_box = False
            for (x1, y1, x2, y2) in touched_boxes:
                if x1 <= x <= x2 and y1 <= y <= y2:
                    in_box = True
                    break
            if in_box:
                continue
            a = opx[x, y]
            b = epx[x, y]
            diff = max(abs(a[c] - b[c]) for c in range(4))
            if diff > 0:
                outside_changed += 1
                if diff > outside_max_diff:
                    outside_max_diff = diff

    return {
        "mode": "raster_overlay",
        "status": "OK" if outside_changed == 0 else "OUTSIDE_PIXELS_CHANGED",
        "source_image": source_image.name,
        "output_image": out_image.name,
        "dimensions": [w, h],
        "applied_count": len(applied),
        "applied": applied,
        "outside_bbox_changed_pixels": outside_changed,
        "outside_bbox_max_diff": outside_max_diff,
        "warnings": sorted(set(warnings)),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="执行科研图稿文字修改（SVG 精确替换 / 位图提示词包 / 可选 PIL 叠字）")
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--layout", type=Path, required=True)
    parser.add_argument("--source-image", type=Path, default=None, help="原图路径（不传则自动从 plan + --input-dir 推断）")
    parser.add_argument("--input-dir", type=Path, default=Path("/input"))
    parser.add_argument("--out-image", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=Path("/app/output"))
    parser.add_argument("--mode", choices=("auto", "svg", "raster_overlay", "prompt_only"), default="auto")
    parser.add_argument("--font-zh", type=str, default=None)
    parser.add_argument("--font-en", type=str, default=None)
    parser.add_argument("--bg-mode", choices=("auto", "solid", "none"), default="auto")
    parser.add_argument("--prompt-out-prefix", type=str, default="edit_prompts")
    args = parser.parse_args(argv)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    plan, _, _ = read_json_auto(args.plan)
    layout, _, _ = read_json_auto(args.layout)

    # 定位原图
    src = args.source_image
    if src is None and plan.get("images"):
        cand_name = plan["images"][0].get("path")
        if cand_name:
            cand = args.input_dir / cand_name
            if cand.is_file():
                src = cand
            else:
                hits = list(args.input_dir.rglob(cand_name))
                if hits:
                    src = hits[0]

    mode = args.mode
    if mode == "auto":
        if src and src.suffix.lower() == ".svg":
            mode = "svg"
        else:
            mode = "prompt_only"

    report: Dict[str, Any] = {
        "case_id": plan.get("case_id"),
        "target_language": plan.get("target_language"),
        "requested_mode": args.mode,
        "executed_mode": mode,
    }

    # 无论何种模式，均可为位图输出提示词包
    if mode in ("prompt_only", "raster_overlay"):
        report["prompt_pack"] = generate_prompt_pack(plan, layout, args.out_dir, args.prompt_out_prefix)

    if mode == "svg":
        if not src or not src.is_file():
            raise FileNotFoundError(f"未找到源 SVG 文件：{src}")
        out_svg = args.out_image or (args.out_dir / "edited_figure.svg")
        report["svg_edit"] = apply_svg_edits(src, out_svg, plan, layout)
    elif mode == "raster_overlay":
        if not src or not src.is_file():
            raise FileNotFoundError(f"未找到源位图文件：{src}")
        out_img = args.out_image or (args.out_dir / f"edited_figure{src.suffix.lower() or '.png'}")
        report["raster_overlay"] = apply_raster_overlay(src, out_img, plan, layout, args.font_zh, args.font_en, args.bg_mode)
    else:
        report["note"] = "已生成逐字保真生图/局部重绘提示词包 edit_prompts.{json,md}；请调用运行环境的生图模型生成修改后位图，并逐字回读写入 observed_labels.json 后核验。"

    atomic_write_json(args.out_dir / "edit_report.json", report)
    print(json.dumps({"executed_mode": mode, "out_dir": str(args.out_dir.name)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
