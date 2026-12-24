#!/usr/bin/env python3
"""输入探查与标签修正计划生成脚本：记录只读 SHA-256、语言护栏、科学 token 审查、早落盘 partial result.json。"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from text_common import (
    IMAGE_EXTS,
    TABLE_EXTS,
    atomic_write_json,
    build_safe_result_json,
    compare_scientific_tokens,
    detect_case_language,
    detect_confusables,
    detect_invisible_chars,
    detect_text_language,
    extract_scientific_tokens,
    has_cjk,
    normalize_lang_code,
    normalize_nfc,
    read_image_info,
    read_json_auto,
    read_text_auto,
    snapshot_input_hashes,
    strip_markup_tags,
)


def estimate_text_width_em(text: str) -> float:
    """粗略估算文本行宽（单位 em），用于探查阶段预警超长标签。"""
    plain = strip_markup_tags(text or "")
    lines = plain.replace("\r\n", "\n").split("\n")
    best = 0.0
    for line in lines:
        w = 0.0
        for ch in line:
            code = ord(ch)
            if 0x3000 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF or 0xFF00 <= code <= 0xFFEF:
                w += 1.00
            elif ch in "iIl|!.,:;":
                w += 0.28
            elif ch in "mwMW":
                w += 0.84
            elif ch.isupper():
                w += 0.66
            elif ch.isdigit():
                w += 0.56
            elif ch.isspace():
                w += 0.28
            else:
                w += 0.55
        if w > best:
            best = w
    return round(best, 2)


def _local_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def extract_svg_overview(svg_path: Path) -> Dict[str, Any]:
    """抽取 SVG 现有 <text> 节点概览。"""
    txt, _, _ = read_text_auto(svg_path)
    root = ET.fromstring(txt)
    texts: List[Dict[str, Any]] = []
    for elem in root.iter():
        if _local_tag(elem.tag) == "text":
            full = "".join(elem.itertext())
            texts.append(
                {
                    "id": elem.attrib.get("id") or elem.attrib.get("data-label-id"),
                    "text": full,
                    "x": elem.attrib.get("x"),
                    "y": elem.attrib.get("y"),
                    "font_size": elem.attrib.get("font-size"),
                    "text_anchor": elem.attrib.get("text-anchor"),
                    "transform": elem.attrib.get("transform"),
                }
            )
    return {"text_node_count": len(texts), "text_nodes": texts}


def _load_glossary_file(path: Path) -> Tuple[Dict[str, Dict[str, str]], List[str]]:
    """支持 JSON/CSV/TSV 形式的中英对照表。"""
    warns: List[str] = []
    glossary: Dict[str, Dict[str, str]] = {}
    ext = path.suffix.lower()
    if ext == ".json":
        data, _, ws = read_json_auto(path)
        warns.extend(ws)
        if isinstance(data, dict):
            # 可能是 {"glossary": [...]} 或 {"term_en": "term_zh"}
            if "entries" in data and isinstance(data["entries"], list):
                items = data["entries"]
            elif "glossary" in data and isinstance(data["glossary"], (list, dict)):
                sub = data["glossary"]
                if isinstance(sub, list):
                    items = sub
                else:
                    for k, v in sub.items():
                        glossary[normalize_nfc(str(k))] = {"en": normalize_nfc(str(k)), "zh": normalize_nfc(str(v))}
                    return glossary, warns
            else:
                for k, v in data.items():
                    if isinstance(v, str):
                        glossary[normalize_nfc(str(k))] = {"en": normalize_nfc(str(k)), "zh": normalize_nfc(v)}
                    elif isinstance(v, dict):
                        glossary[normalize_nfc(str(k))] = {
                            "en": normalize_nfc(str(v.get("en", k))),
                            "zh": normalize_nfc(str(v.get("zh", ""))),
                        }
                return glossary, warns
        elif isinstance(data, list):
            items = data
        else:
            return glossary, warns

        for row in items:
            if isinstance(row, dict):
                en = normalize_nfc(str(row.get("en") or row.get("english") or row.get("source") or ""))
                zh = normalize_nfc(str(row.get("zh") or row.get("chinese") or row.get("cn") or row.get("target") or ""))
                key = en or zh
                if key:
                    glossary[key] = {"en": en, "zh": zh}
                    if zh and zh != key:
                        glossary[zh] = {"en": en, "zh": zh}
        return glossary, warns

    if ext in (".csv", ".tsv"):
        text, _, ws = read_text_auto(path)
        warns.extend(ws)
        delim = "\t" if ext == ".tsv" else ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        for row in reader:
            en = normalize_nfc(str(row.get("en") or row.get("english") or row.get("EN") or row.get("source") or "").strip())
            zh = normalize_nfc(str(row.get("zh") or row.get("chinese") or row.get("ZH") or row.get("CN") or row.get("target") or "").strip())
            key = en or zh
            if key:
                glossary[key] = {"en": en, "zh": zh}
                if zh and zh != key:
                    glossary[zh] = {"en": en, "zh": zh}
        return glossary, warns

    return glossary, warns


def _merge_case_glossary(case_data: Dict[str, Any], input_dir: Optional[Path]) -> Tuple[Dict[str, Dict[str, str]], List[str]]:
    glossary: Dict[str, Dict[str, str]] = {}
    warns: List[str] = []

    raw_g = case_data.get("glossary") or case_data.get("terminology") or case_data.get("bilingual_glossary") or case_data.get("term_map")
    if isinstance(raw_g, dict):
        for k, v in raw_g.items():
            ks = normalize_nfc(str(k))
            if isinstance(v, str):
                entry = {"en": ks, "zh": normalize_nfc(v)}
                glossary[ks] = entry
                if entry["zh"]:
                    glossary[entry["zh"]] = entry
            elif isinstance(v, dict):
                entry = {
                    "en": normalize_nfc(str(v.get("en", ks))),
                    "zh": normalize_nfc(str(v.get("zh", ""))),
                }
                if entry["en"]:
                    glossary[entry["en"]] = entry
                if entry["zh"]:
                    glossary[entry["zh"]] = entry
    elif isinstance(raw_g, list):
        for item in raw_g:
            if isinstance(item, dict):
                en = normalize_nfc(str(item.get("en") or item.get("english") or ""))
                zh = normalize_nfc(str(item.get("zh") or item.get("chinese") or item.get("cn") or ""))
                if en:
                    glossary[en] = {"en": en, "zh": zh}
                if zh:
                    glossary[zh] = {"en": en, "zh": zh}

    # 支持外部引用的对照表文件
    g_path = case_data.get("glossary_file") or case_data.get("glossary_path")
    if g_path and input_dir:
        cand = (input_dir / str(g_path)) if not Path(str(g_path)).is_absolute() else Path(str(g_path))
        if cand.is_file():
            ext_g, ws = _load_glossary_file(cand)
            warns.extend(ws)
            glossary.update(ext_g)
        else:
            warns.append(f"glossary_file_not_found:{g_path}")
    elif input_dir and input_dir.is_dir():
        for p in sorted(input_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in TABLE_EXTS and "glossary" in p.name.lower():
                ext_g, ws = _load_glossary_file(p)
                warns.extend(ws)
                glossary.update(ext_g)

    return glossary, warns


def _extract_raw_labels(case_data: Dict[str, Any], input_dir: Optional[Path]) -> Tuple[List[Dict[str, Any]], List[str]]:
    warns: List[str] = []
    for key in ("labels", "target_labels", "label_edits", "replacements", "corrections", "annotations", "text_items", "items"):
        val = case_data.get(key)
        if isinstance(val, list) and val:
            return [x for x in val if isinstance(x, dict)], warns

    lbl_file = case_data.get("labels_file") or case_data.get("labels_path")
    if lbl_file and input_dir:
        cand = (input_dir / str(lbl_file)) if not Path(str(lbl_file)).is_absolute() else Path(str(lbl_file))
        if cand.is_file():
            if cand.suffix.lower() == ".json":
                data, _, ws = read_json_auto(cand)
                warns.extend(ws)
                if isinstance(data, list):
                    return [x for x in data if isinstance(x, dict)], warns
                if isinstance(data, dict):
                    return _extract_raw_labels(data, None)[0], warns
            elif cand.suffix.lower() in (".csv", ".tsv"):
                text, _, ws = read_text_auto(cand)
                warns.extend(ws)
                delim = "\t" if cand.suffix.lower() == ".tsv" else ","
                rows = list(csv.DictReader(io.StringIO(text), delimiter=delim))
                return [dict(r) for r in rows], warns
        else:
            warns.append(f"labels_file_not_found:{lbl_file}")

    if input_dir and input_dir.is_dir():
        for p in sorted(input_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in TABLE_EXTS and "label" in p.name.lower():
                if p.suffix.lower() == ".json":
                    data, _, ws = read_json_auto(p)
                    warns.extend(ws)
                    if isinstance(data, list):
                        return [x for x in data if isinstance(x, dict)], warns
                    if isinstance(data, dict):
                        sub = data.get("labels") or data.get("items") or []
                        if isinstance(sub, list) and sub:
                            return [x for x in sub if isinstance(x, dict)], warns
                else:
                    text, _, ws = read_text_auto(p)
                    warns.extend(ws)
                    delim = "\t" if p.suffix.lower() == ".tsv" else ","
                    rows = list(csv.DictReader(io.StringIO(text), delimiter=delim))
                    if rows:
                        return [dict(r) for r in rows], warns

    return [], warns


def _resolve_target_text(
    item: Dict[str, Any],
    target_language: str,
    glossary: Dict[str, Dict[str, str]],
    primary_language: str,
) -> Tuple[str, str, str, str, List[str]]:
    """
    依据目标语言与已确认对照表解析逐字准确的目标准确文本。
    返回 (target_text, primary_text, secondary_text, resolution_status, warnings)
    """
    warns: List[str] = []
    source_text = normalize_nfc(str(item.get("source_text") or item.get("original_text") or item.get("source") or item.get("old_text") or ""))
    explicit_target = item.get("target_text") or item.get("corrected_text") or item.get("replacement") or item.get("new_text")
    en_text = item.get("en") or item.get("english") or item.get("target_en")
    zh_text = item.get("zh") or item.get("chinese") or item.get("target_zh")
    bi_text = item.get("bilingual") or item.get("target_bilingual")

    if explicit_target is not None and str(explicit_target).strip() != "":
        t = normalize_nfc(str(explicit_target))
        if "\n" in t and target_language == "bilingual":
            parts = [p.strip() for p in t.split("\n") if p.strip()]
            return t, parts[0], "\n".join(parts[1:]) if len(parts) > 1 else "", "EXPLICIT_TARGET", warns
        # 即使给出 explicit_target，若双语且同时提供 zh/en，也保留 primary/secondary 方便层级字号计算
        if target_language == "bilingual" and zh_text and en_text:
            p = normalize_nfc(str(zh_text if primary_language == "zh" else en_text))
            s = normalize_nfc(str(en_text if primary_language == "zh" else zh_text))
            return t, p, s, "EXPLICIT_TARGET", warns
        return t, t, "", "EXPLICIT_TARGET", warns

    # 尝试依据已确认对照表查找缺失的 en/zh 映射（严禁自行猜译）
    g_entry = glossary.get(source_text)
    if not g_entry and item.get("glossary_key"):
        g_entry = glossary.get(normalize_nfc(str(item["glossary_key"])))

    if target_language == "en":
        if en_text:
            t = normalize_nfc(str(en_text))
            return t, t, "", "EXPLICIT_EN", warns
        if g_entry and g_entry.get("en"):
            t = normalize_nfc(g_entry["en"])
            return t, t, "", "GLOSSARY_EN", warns
        if source_text and not has_cjk(source_text):
            warns.append("no_en_override_using_source_text")
            return source_text, source_text, "", "KEEP_SOURCE_EN", warns
        return "", "", "", "UNMAPPED_GLOSSARY", ["missing_en_glossary_mapping"]

    if target_language == "zh":
        if zh_text:
            t = normalize_nfc(str(zh_text))
            return t, t, "", "EXPLICIT_ZH", warns
        if g_entry and g_entry.get("zh"):
            t = normalize_nfc(g_entry["zh"])
            return t, t, "", "GLOSSARY_ZH", warns
        if source_text and has_cjk(source_text):
            warns.append("no_zh_override_using_source_text")
            return source_text, source_text, "", "KEEP_SOURCE_ZH", warns
        return "", "", "", "UNMAPPED_GLOSSARY", ["missing_zh_glossary_mapping"]

    if target_language == "bilingual":
        if bi_text:
            t = normalize_nfc(str(bi_text))
            parts = [p.strip() for p in t.split("\n") if p.strip()]
            return t, parts[0], "\n".join(parts[1:]) if len(parts) > 1 else "", "EXPLICIT_BILINGUAL", warns
        en_val = normalize_nfc(str(en_text)) if en_text else (normalize_nfc(g_entry["en"]) if g_entry and g_entry.get("en") else "")
        zh_val = normalize_nfc(str(zh_text)) if zh_text else (normalize_nfc(g_entry["zh"]) if g_entry and g_entry.get("zh") else "")
        if not en_val and source_text and not has_cjk(source_text):
            en_val = source_text
        if not zh_val and source_text and has_cjk(source_text):
            zh_val = source_text
        if en_val and zh_val:
            if primary_language == "en":
                return f"{en_val}\n{zh_val}", en_val, zh_val, "GLOSSARY_OR_EXPLICIT_BILINGUAL", warns
            return f"{zh_val}\n{en_val}", zh_val, en_val, "GLOSSARY_OR_EXPLICIT_BILINGUAL", warns
        missing = []
        if not zh_val:
            missing.append("zh")
        if not en_val:
            missing.append("en")
        return "", zh_val, en_val, "UNMAPPED_GLOSSARY", [f"missing_bilingual_mapping:{','.join(missing)}"]

    # 未指定目标语言时保守保留原文本并报警
    return source_text, source_text, "", "LANGUAGE_UNSPECIFIED", ["target_language_unspecified"]


def inspect_case(
    input_dir: Path,
    case_json: Optional[Path],
    task_md: Optional[Path],
    work_dir: Path,
    out_plan: Path,
    manifest_out: Optional[Path],
    init_result: Optional[Path],
) -> Dict[str, Any]:
    work_dir.mkdir(parents=True, exist_ok=True)
    manifest = snapshot_input_hashes(input_dir)
    if manifest_out:
        atomic_write_json(manifest_out, manifest)

    # 读取 case.json 与 task.md
    if case_json is None:
        cand = input_dir / "case.json"
        case_json = cand if cand.is_file() else None
    if task_md is None:
        cand = input_dir / "task.md"
        task_md = cand if cand.is_file() else None

    case_data: Dict[str, Any] = {}
    io_warnings: List[str] = []
    if case_json and case_json.is_file():
        case_data, enc, ws = read_json_auto(case_json)
        if not isinstance(case_data, dict):
            case_data = {"raw_case": case_data}
        io_warnings.extend([f"case.json:{w}" for w in ws])
    else:
        io_warnings.append("case_json_not_found")

    task_text = ""
    if task_md and task_md.is_file():
        task_text, enc, ws = read_text_auto(task_md)
        io_warnings.extend([f"task.md:{w}" for w in ws])

    # 语言版本硬护栏
    lang_info = detect_case_language(case_data, task_text)
    target_language = lang_info["target_language"]
    primary_language = normalize_lang_code(case_data.get("primary_language")) or (
        "en" if str(case_data.get("bilingual_order", "")).lower().startswith("en") else "zh"
    )
    if primary_language not in ("zh", "en"):
        primary_language = "zh"

    # 发现图像文件
    images: List[Dict[str, Any]] = []
    svg_overview: Optional[Dict[str, Any]] = None
    explicit_img = case_data.get("source_image") or case_data.get("image_path") or case_data.get("image") or case_data.get("input_image")
    seen_img_names = set()
    if explicit_img:
        cand = Path(str(explicit_img)) if Path(str(explicit_img)).is_absolute() else (input_dir / str(explicit_img))
        if cand.is_file():
            info = read_image_info(cand)
            info["is_primary"] = True
            images.append(info)
            seen_img_names.add(cand.resolve())
            if info["kind"] == "svg":
                svg_overview = extract_svg_overview(cand)
        else:
            io_warnings.append(f"declared_source_image_not_found:{explicit_img}")

    if input_dir.is_dir():
        for p in sorted(input_dir.rglob("*")):
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS and p.resolve() not in seen_img_names:
                info = read_image_info(p)
                info["is_primary"] = not images
                images.append(info)
                seen_img_names.add(p.resolve())
                if info["kind"] == "svg" and svg_overview is None:
                    svg_overview = extract_svg_overview(p)

    # 对照表与目标标签
    glossary, g_warns = _merge_case_glossary(case_data, input_dir)
    io_warnings.extend(g_warns)
    raw_labels, l_warns = _extract_raw_labels(case_data, input_dir)
    io_warnings.extend(l_warns)

    # 检查未映射的必须术语（若 case 显式声明 required_glossary_terms）
    missing_terms: List[str] = []
    for req in case_data.get("required_glossary_terms", []) or []:
        rk = normalize_nfc(str(req))
        entry = glossary.get(rk)
        if not entry or not entry.get("en") or not entry.get("zh"):
            missing_terms.append(rk)

    uncertainty: List[str] = list(lang_info.get("warnings", []))
    if missing_terms:
        uncertainty.append(f"UNMAPPED_GLOSSARY_REQUIRED_TERMS:{missing_terms}")

    planned_labels: List[Dict[str, Any]] = []
    unmapped_ids: List[str] = []
    language_violations_in_plan: List[str] = []

    for idx, item in enumerate(raw_labels, start=1):
        lid = str(item.get("id") or item.get("label_id") or f"L{idx:02d}")
        source_text = normalize_nfc(str(item.get("source_text") or item.get("original_text") or item.get("source") or item.get("old_text") or ""))
        target_text, primary_text, secondary_text, res_status, res_warns = _resolve_target_text(
            item, target_language, glossary, primary_language
        )

        # 语言一致性预检：例如目标为 en，绝不允许混入中文！
        tgt_lang_detected = detect_text_language(target_text) if target_text else "unknown"
        if target_language == "en" and has_cjk(target_text):
            language_violations_in_plan.append(f"{lid}:target_contains_cjk_under_en_policy")
        if res_status == "UNMAPPED_GLOSSARY":
            unmapped_ids.append(lid)
            uncertainty.append(f"UNMAPPED_GLOSSARY:{lid}:{source_text}")

        # 隐形/混淆字符提示（不自动篡改）
        invis_src = detect_invisible_chars(source_text)
        invis_tgt = detect_invisible_chars(target_text)
        conf_src = detect_confusables(source_text)
        conf_tgt = detect_confusables(target_text)

        # 科学 token 提取与源->目标差异比对（用于区分预期修正 vs 意外遗漏限定语）
        intended_correction = bool(item.get("intended_correction") or item.get("allow_token_change"))
        token_cmp = compare_scientific_tokens(source_text, target_text) if (source_text and target_text) else None
        plan_flags: List[str] = list(res_warns)
        if token_cmp and not token_cmp["ok"]:
            if not intended_correction:
                if token_cmp["diffs"].get("qualifiers", {}).get("missing"):
                    plan_flags.append("QUALIFIER_DROPPED_WARNING")
                if token_cmp["diffs"].get("units"):
                    plan_flags.append("UNIT_CHANGED_CHECK")
                if token_cmp["diffs"].get("numbers"):
                    plan_flags.append("NUMBER_CHANGED_CHECK")
                if token_cmp["diffs"].get("operators"):
                    plan_flags.append("OPERATOR_CHANGED_CHECK")
                if token_cmp["diffs"].get("scripts"):
                    plan_flags.append("SCRIPT_CHANGED_CHECK")
            else:
                plan_flags.append("INTENDED_CORRECTION")

        # 若非刻意删除科学限定语且目标确实丢失英文/中文限定语，记录不确定性提示
        if "QUALIFIER_DROPPED_WARNING" in plan_flags:
            uncertainty.append(f"QUALIFIER_DROPPED_WARNING:{lid}")

        planned_labels.append(
            {
                "id": lid,
                "location": item.get("location") or item.get("object") or item.get("target_object") or "",
                "svg_id": item.get("svg_id") or item.get("node_id"),
                "bbox": item.get("bbox"),
                "erase_bbox": item.get("erase_bbox"),
                "anchor": item.get("anchor"),
                "font_size": item.get("font_size"),
                "font_family": item.get("font_family"),
                "color": item.get("color") or item.get("fill"),
                "align": item.get("align") or item.get("text_anchor") or "center",
                "rotation": item.get("rotation", 0),
                "source_text": source_text,
                "target_text": target_text,
                "primary_text": primary_text,
                "secondary_text": secondary_text,
                "bilingual_mode": target_language == "bilingual" and bool(secondary_text),
                "resolution_status": res_status,
                "intended_correction": intended_correction,
                "target_language_detected": tgt_lang_detected,
                "estimated_width_em": estimate_text_width_em(target_text),
                "scientific_tokens_source": extract_scientific_tokens(source_text),
                "scientific_tokens_target": extract_scientific_tokens(target_text),
                "token_diff_from_source": token_cmp["diffs"] if token_cmp else {},
                "invisible_chars_source": invis_src,
                "invisible_chars_target": invis_tgt,
                "confusables_source": conf_src,
                "confusables_target": conf_tgt,
                "flags": plan_flags,
            }
        )

    if language_violations_in_plan:
        uncertainty.append(f"LANGUAGE_VIOLATIONS_IN_PLAN:{language_violations_in_plan}")

    font_requirements = case_data.get("font_requirements") or case_data.get("fonts") or {}
    protected_regions = case_data.get("protected_regions") or case_data.get("keep_clear_regions") or []

    canvas = None
    if images:
        pimg = images[0]
        if pimg.get("width") and pimg.get("height"):
            canvas = {
                "width": float(pimg["width"]),
                "height": float(pimg["height"]),
                "unit": pimg.get("unit", "px"),
                "kind": pimg.get("kind", "raster"),
                "image_name": pimg.get("path"),
            }
    if not canvas and isinstance(case_data.get("canvas"), dict):
        canvas = case_data["canvas"]

    plan = {
        "case_id": case_data.get("case_id", case_data.get("id", "unknown_case")),
        "target_language": target_language,
        "language_policy": {
            **lang_info,
            "primary_language": primary_language,
            "do_not_generate_extra_languages": True,
            "required_language_only": target_language,
        },
        "font_requirements": font_requirements,
        "canvas": canvas,
        "images": images,
        "svg_overview": svg_overview,
        "protected_regions": protected_regions,
        "glossary_count": len(glossary),
        "glossary": glossary,
        "missing_required_glossary_terms": missing_terms,
        "unmapped_label_ids": unmapped_ids,
        "language_violations_in_plan": language_violations_in_plan,
        "label_count": len(planned_labels),
        "labels": planned_labels,
        "io_warnings": io_warnings,
        "uncertainty": uncertainty,
        "task_excerpt_note": "task.md 已读取用于指令与语言约束核查；未将提问语言视为目标输出语言。",
    }

    atomic_write_json(out_plan, plan)

    if init_result:
        init_obj = build_safe_result_json(
            case_data=case_data,
            status="partial",
            target_language=target_language,
            artifacts={"label_plan": str(out_plan.name)},
            uncertainty=uncertainty,
            limitations=[
                "当前为探查阶段初始化的 partial result.json，尚未执行改图、视觉回读与独立核验。"
            ],
            extra={
                "label_count": len(planned_labels),
                "unmapped_label_ids": unmapped_ids,
            },
        )
        atomic_write_json(init_result, init_obj)

    return plan


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="探查科研图稿标签修改输入并生成 label_plan.json")
    parser.add_argument("--input-dir", type=Path, required=True, help="输入目录（只读）")
    parser.add_argument("--case-json", type=Path, default=None, help="可选：显式指定 case.json")
    parser.add_argument("--task-md", type=Path, default=None, help="可选：显式指定 task.md")
    parser.add_argument("--work-dir", type=Path, default=Path("/app/work"), help="工作目录")
    parser.add_argument("--out", type=Path, default=Path("/app/work/label_plan.json"), help="输出 label_plan.json")
    parser.add_argument("--manifest", type=Path, default=None, help="可选：输出 input_manifest.json")
    parser.add_argument("--init-result", type=Path, default=None, help="可选：立即落盘 partial result.json")
    args = parser.parse_args(argv)

    plan = inspect_case(
        input_dir=args.input_dir,
        case_json=args.case_json,
        task_md=args.task_md,
        work_dir=args.work_dir,
        out_plan=args.out,
        manifest_out=args.manifest or (args.work_dir / "input_manifest.json"),
        init_result=args.init_result,
    )
    print(
        json.dumps(
            {
                "case_id": plan["case_id"],
                "target_language": plan["target_language"],
                "language_source": plan["language_policy"]["source"],
                "label_count": plan["label_count"],
                "unmapped_label_ids": plan["unmapped_label_ids"],
                "language_violations_in_plan": plan["language_violations_in_plan"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
