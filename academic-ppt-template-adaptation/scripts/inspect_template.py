#!/usr/bin/env python3
"""深度解析目标 .pptx 模板 OpenXML 结构，生成 template_profile.json 与诚实 partial result.json。"""

from __future__ import annotations

import argparse
import sys
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from template_common import (  # noqa: E402
    EMU_PER_INCH,
    NS,
    REL_TYPE_LAYOUT,
    REL_TYPE_MASTER,
    REL_TYPE_NOTES_MASTER,
    REL_TYPE_THEME,
    apply_clr_map_override,
    check_font_availability,
    discover_installed_fonts,
    extract_bg_hex,
    extract_placeholder_meta,
    extract_shape_def_style,
    get_xfrm_bbox,
    init_result_skeleton,
    list_slides_in_order,
    parse_clr_map,
    parse_master_tx_styles,
    parse_rels,
    parse_theme_info,
    probe_environment,
    read_xml_part,
    select_font_pair,
    sha256_bytes,
    sha256_file,
    write_json,
)


def _aspect_label(cx: int, cy: int) -> str:
    if cy <= 0:
        return "unknown"
    ratio = cx / cy
    if abs(ratio - 16 / 9) < 0.05:
        return "16:9"
    if abs(ratio - 4 / 3) < 0.05:
        return "4:3"
    if abs(ratio - 16 / 10) < 0.05:
        return "16:10"
    return f"{ratio:.2f}:1"


def _match_master_ph(
    master_phs: List[Dict[str, Any]], ph_type: str, ph_idx: Optional[str]
) -> Optional[Dict[str, Any]]:
    if ph_idx is not None:
        for m in master_phs:
            if m.get("ph_idx") == ph_idx:
                return m
    if ph_type:
        for m in master_phs:
            if m.get("ph_type") == ph_type:
                return m
    if ph_type in ("ctrTitle", "title"):
        for m in master_phs:
            if m.get("ph_type") in ("ctrTitle", "title"):
                return m
    return None


def _is_full_canvas_bg(bb: Dict[str, int], cx: int, cy: int) -> bool:
    if cx <= 0 or cy <= 0:
        return False
    return (bb["cx"] * bb["cy"]) >= 0.78 * (cx * cy)


def _extract_reserved_regions(sp_tree: Optional[Any], cx: int, cy: int, scope: str) -> List[Dict[str, Any]]:
    """提取母版或版式上的非占位符固定装饰/Logo/页眉页脚条区域（排除全屏背景底板）。"""
    if sp_tree is None:
        return []
    p_ns = NS["p"]
    regions: List[Dict[str, Any]] = []
    for sp in sp_tree.findall(f"{{{p_ns}}}sp"):
        meta = extract_placeholder_meta(sp)
        if meta["is_ph"] or not meta["bbox"]:
            continue
        if _is_full_canvas_bg(meta["bbox"], cx, cy):
            continue
        regions.append(
            {
                "kind": f"{scope}_shape",
                "name": meta["name"],
                "bbox": meta["bbox"],
                "text": meta["text"],
            }
        )
    for pic in sp_tree.findall(f"{{{p_ns}}}pic"):
        c_nv = pic.find(f"./{{{p_ns}}}nvPicPr/{{{p_ns}}}cNvPr")
        bb = get_xfrm_bbox(pic)
        if not bb or _is_full_canvas_bg(bb, cx, cy):
            continue
        regions.append(
            {
                "kind": f"{scope}_image_logo",
                "name": c_nv.attrib.get("name", "") if c_nv is not None else "logo",
                "bbox": bb,
            }
        )
    return regions


def _classify_layout_role(name: str, ltype: str, phs: List[Dict[str, Any]]) -> str:
    low = (name or "").lower()
    lt = (ltype or "").lower()
    types = [p.get("ph_type", "") for p in phs]
    if "vert" in lt or "vertical" in low or "竖排" in low:
        return "vertical"
    if "ctrTitle" in types or "cover" in low or "title slide" in low or "封面" in low or lt == "title":
        return "cover"
    if "sec" in lt or "section" in low or "章节" in low:
        return "section"
    if lt == "titleonly" or "title only" in low:
        return "title_only"
    if lt in ("twoobj", "twotxtwocontent", "objtx", "txoverobj") or "two" in low or "双栏" in low or "comparison" in low:
        return "two_content"
    body_like = [t for t in types if t in ("body", "obj", "pic", "chart", "tbl")]
    if len(body_like) >= 2:
        return "two_content"
    if lt == "blank" or "blank" in low or "空白" in low:
        return "blank"
    if len(body_like) == 1 or "title" in types:
        return "content"
    return "other"


def inspect_template(template_path: Path) -> Dict[str, Any]:
    """解析目标 .pptx 模板全部母版、版式、占位符继承、主题与字体可用性。"""
    if not template_path.is_file():
        raise FileNotFoundError(f"模板文件不存在: {template_path}")

    p_ns = NS["p"]
    env = probe_environment()
    font_method, installed_tokens = discover_installed_fonts()
    tpl_sha = sha256_file(template_path)

    with zipfile.ZipFile(template_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise ValueError(f"模板 ZIP 损坏，问题条目: {bad}")

        pres = read_xml_part(zf, "ppt/presentation.xml")
        if pres is None:
            raise ValueError("缺少 ppt/presentation.xml，不是有效的 .pptx 文件")

        sld_sz = pres.find(f"{{{p_ns}}}sldSz")
        cx = int(sld_sz.attrib.get("cx", 12192000)) if sld_sz is not None else 12192000
        cy = int(sld_sz.attrib.get("cy", 6858000)) if sld_sz is not None else 6858000
        pres_rels = parse_rels(zf, "ppt/presentation.xml")
        pres_rel_map = {r["id"]: r for r in pres_rels}

        notes_master_part = next(
            (r["resolved"] for r in pres_rels if r["type"] == REL_TYPE_NOTES_MASTER and not r["external"]),
            None,
        )

        # 解析母版
        master_parts: List[str] = []
        master_id_lst = pres.find(f"{{{p_ns}}}sldMasterIdLst")
        if master_id_lst is not None:
            for mid in master_id_lst.findall(f"{{{p_ns}}}sldMasterId"):
                rid = mid.attrib.get(f"{{{NS['r']}}}id", "")
                if rid in pres_rel_map and not pres_rel_map[rid]["external"]:
                    master_parts.append(pres_rel_map[rid]["resolved"])
        if not master_parts:
            master_parts = sorted(
                n for n in zf.namelist() if n.startswith("ppt/slideMasters/") and n.endswith(".xml") and "/_rels/" not in n
            )

        masters: List[Dict[str, Any]] = []
        layouts: List[Dict[str, Any]] = []
        themes: Dict[str, Dict[str, Any]] = {}
        part_hashes: Dict[str, str] = {}

        for m_part in master_parts:
            if m_part not in zf.namelist():
                continue
            part_hashes[m_part] = sha256_bytes(zf.read(m_part))
            m_root = read_xml_part(zf, m_part)
            m_rels = parse_rels(zf, m_part)
            theme_part = next((r["resolved"] for r in m_rels if r["type"] == REL_TYPE_THEME and not r["external"]), None)
            if theme_part and theme_part in zf.namelist() and theme_part not in themes:
                part_hashes[theme_part] = sha256_bytes(zf.read(theme_part))
                themes[theme_part] = parse_theme_info(zf, theme_part)

            theme_info = themes.get(theme_part or "", {"colors": {}, "fonts": {"major": {}, "minor": {}}})
            t_colors = theme_info.get("colors", {})
            clr_map = parse_clr_map(m_root)
            tx_styles = parse_master_tx_styles(m_root, t_colors, clr_map)
            m_bg = extract_bg_hex(m_root, t_colors, clr_map) or t_colors.get(clr_map.get("bg1", "lt1"), "#FFFFFF")

            # 提取母版占位符与非占位符固定保留区（Logo/横条/页脚背景）
            m_phs: List[Dict[str, Any]] = []
            sp_tree = m_root.find(f".//{{{p_ns}}}cSld/{{{p_ns}}}spTree") if m_root is not None else None
            reserved_regions = _extract_reserved_regions(sp_tree, cx, cy, "master")
            if sp_tree is not None:
                for sp in sp_tree.findall(f"{{{p_ns}}}sp"):
                    meta = extract_placeholder_meta(sp)
                    style = extract_shape_def_style(sp, t_colors, clr_map)
                    if meta["is_ph"]:
                        st_key = "title" if meta["ph_type"] in ("ctrTitle", "title") else ("body" if meta["ph_type"] in ("body", "obj", "subTitle") else "other")
                        base_st = tx_styles.get(st_key, {})
                        m_phs.append(
                            {
                                "ph_type": meta["ph_type"],
                                "ph_idx": meta["ph_idx"],
                                "name": meta["name"],
                                "bbox": meta["bbox"],
                                "font_pt": style["font_pt"] or base_st.get("font_pt"),
                                "color": style["color"] or base_st.get("color"),
                            }
                        )

            layout_parts = [r["resolved"] for r in m_rels if r["type"] == REL_TYPE_LAYOUT and not r["external"]]
            masters.append(
                {
                    "part": m_part,
                    "theme_part": theme_part,
                    "clr_map": clr_map,
                    "bg_hex": m_bg,
                    "tx_styles": tx_styles,
                    "placeholders": m_phs,
                    "reserved_regions": reserved_regions,
                    "layout_parts": layout_parts,
                }
            )

            # 解析版式并沿 master 继承 bbox/字号/颜色
            for l_part in layout_parts:
                if l_part not in zf.namelist():
                    continue
                part_hashes[l_part] = sha256_bytes(zf.read(l_part))
                l_root = read_xml_part(zf, l_part)
                if l_root is None:
                    continue
                c_sld = l_root.find(f"{{{p_ns}}}cSld")
                l_name = c_sld.attrib.get("name", Path(l_part).stem) if c_sld is not None else Path(l_part).stem
                l_type = l_root.attrib.get("type", "")
                l_clr_map = apply_clr_map_override(l_root, clr_map)
                l_bg = extract_bg_hex(l_root, t_colors, l_clr_map) or m_bg
                l_sp_tree = l_root.find(f".//{{{p_ns}}}cSld/{{{p_ns}}}spTree")
                l_reserved = _extract_reserved_regions(l_sp_tree, cx, cy, "layout")
                l_phs: List[Dict[str, Any]] = []
                if l_sp_tree is not None:
                    for sp in l_sp_tree.findall(f"{{{p_ns}}}sp"):
                        meta = extract_placeholder_meta(sp)
                        if not meta["is_ph"]:
                            continue
                        style = extract_shape_def_style(sp, t_colors, l_clr_map)
                        inherited = _match_master_ph(m_phs, meta["ph_type"], meta["ph_idx"])
                        bbox = meta["bbox"] or (inherited.get("bbox") if inherited else None)
                        st_key = "title" if meta["ph_type"] in ("ctrTitle", "title") else ("body" if meta["ph_type"] in ("body", "obj", "subTitle") else "other")
                        base_st = tx_styles.get(st_key, {})
                        font_pt = style["font_pt"] or (inherited.get("font_pt") if inherited else None) or base_st.get("font_pt")
                        color = style["color"] or (inherited.get("color") if inherited else None) or base_st.get("color")
                        l_phs.append(
                            {
                                "ph_type": meta["ph_type"],
                                "ph_idx": meta["ph_idx"],
                                "name": meta["name"],
                                "bbox": bbox,
                                "bbox_inherited_from_master": meta["bbox"] is None and bbox is not None,
                                "font_pt": font_pt,
                                "color": color,
                                "latin": style["latin"],
                                "ea": style["ea"],
                            }
                        )
                # 补齐母版有但版式未显式覆盖的页脚/页码占位符信息（用于安全继承判断）
                existing_types = {p["ph_type"] for p in l_phs}
                inherited_footer_slots = [
                    mp for mp in m_phs if mp["ph_type"] in ("ftr", "sldNum", "dt") and mp["ph_type"] not in existing_types
                ]
                layouts.append(
                    {
                        "part": l_part,
                        "master_part": m_part,
                        "name": l_name,
                        "type": l_type,
                        "role": _classify_layout_role(l_name, l_type, l_phs),
                        "bg_hex": l_bg,
                        "clr_map": l_clr_map,
                        "placeholders": l_phs,
                        "inherited_footer_slots": inherited_footer_slots,
                        "reserved_regions": l_reserved,
                    }
                )

        existing_slides = list_slides_in_order(zf)

    # 汇总字体缺失检查
    unique_fonts: List[str] = []
    for t in themes.values():
        for grp in ("major", "minor"):
            for script in ("latin", "ea"):
                fam = (t.get("fonts", {}).get(grp, {}).get(script) or "").strip()
                if fam and fam not in unique_fonts:
                    unique_fonts.append(fam)
    font_audit = [check_font_availability(f, font_method, installed_tokens) for f in unique_fonts]

    primary_theme = next(iter(themes.values()), {"name": "", "colors": {}, "fonts": {"major": {}, "minor": {}}})
    high_risk_fonts = [fa["family"] for fa in font_audit if fa.get("fallback_risk") == "high"]
    recommended_fonts = select_font_pair(
        primary_theme.get("fonts", {"major": {}, "minor": {}}),
        method=font_method,
        installed_tokens=installed_tokens,
        substitute_missing=True,
    )

    profile: Dict[str, Any] = {
        "template_file": template_path.name,
        "template_sha256": tpl_sha,
        "canvas": {
            "cx_emu": cx,
            "cy_emu": cy,
            "width_in": round(cx / EMU_PER_INCH, 3),
            "height_in": round(cy / EMU_PER_INCH, 3),
            "aspect_ratio": _aspect_label(cx, cy),
        },
        "notes_master_part": notes_master_part,
        "existing_slide_count": len(existing_slides),
        "primary_theme": primary_theme,
        "themes": themes,
        "masters": masters,
        "layouts": layouts,
        "part_hashes": part_hashes,
        "font_audit": font_audit,
        "high_risk_missing_fonts": high_risk_fonts,
        "recommended_fonts": recommended_fonts,
        "environment": env,
    }
    return profile


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="探测目标 .pptx 模板结构与字体环境")
    parser.add_argument("--template", required=True, help="目标 .pptx 模板路径")
    parser.add_argument("--out", required=True, help="输出 template_profile.json 路径")
    parser.add_argument("--case-json", help="可选：/input/case.json 路径，用于初始化 partial result.json")
    parser.add_argument("--init-result", help="可选：尽早落盘诚实 partial result.json 的输出路径")
    args = parser.parse_args(argv)

    if args.init_result:
        init_result_skeleton(args.case_json, args.init_result, status="partial")

    profile = inspect_template(Path(args.template))
    write_json(args.out, profile)
    print(
        f"[inspect_template] ok: canvas={profile['canvas']['aspect_ratio']} "
        f"({profile['canvas']['width_in']}x{profile['canvas']['height_in']} in), "
        f"masters={len(profile['masters'])}, layouts={len(profile['layouts'])}, "
        f"missing_fonts={profile['high_risk_missing_fonts']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
