#!/usr/bin/env python3
"""导出渲染核验：优先 LibreOffice+pdftoppm 真实导出 PDF/PNG、pdffonts 替换告警、PIL 空白/裁剪检测与 slides_overview.png 合成。"""

from __future__ import annotations

import argparse
import importlib.util
import math
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from template_common import (  # noqa: E402
    EMU_PER_INCH,
    NS,
    extract_placeholder_meta,
    get_xfrm_bbox,
    list_slides_in_order,
    read_json,
    read_xml_part,
    write_json,
    xml_escape,
)


def _natural_page_key(path: Path) -> int:
    m = re.search(r"(\d+)$", path.stem)
    return int(m.group(1)) if m else 0


def _count_pdf_pages(pdf_path: Path) -> Optional[int]:
    if shutil.which("pdfinfo"):
        proc = subprocess.run(["pdfinfo", str(pdf_path)], capture_output=True, text=True, timeout=15, check=False)
        if proc.returncode == 0:
            m = re.search(r"(?m)^Pages:\s*(\d+)", proc.stdout)
            if m:
                return int(m.group(1))
    if importlib.util.find_spec("pypdf") is not None:
        try:
            from pypdf import PdfReader  # type: ignore

            return len(PdfReader(str(pdf_path)).pages)
        except Exception:
            pass
    raw = pdf_path.read_bytes()
    hits = re.findall(rb"/Type\s*/Page(?![sA-Za-z])", raw)
    return len(hits) if hits else None


def _parse_pdffonts(pdf_path: Path, pdffonts_bin: str) -> List[Dict[str, str]]:
    """解析 pdffonts 输出，提取字体名、类型、嵌入与子集状态。"""
    entries: List[Dict[str, str]] = []
    pf = subprocess.run([pdffonts_bin, str(pdf_path)], capture_output=True, text=True, timeout=20, check=False)
    if pf.returncode != 0:
        return entries
    for ln in pf.stdout.splitlines()[2:]:
        parts = ln.split()
        if len(parts) < 5:
            continue
        # 去掉子集前缀 ABCDEF+
        raw_name = parts[0]
        clean_name = re.sub(r"^[A-Z]{6}\+", "", raw_name)
        entries.append(
            {
                "raw_name": raw_name,
                "name": clean_name,
                "type": parts[1] if len(parts) > 1 else "",
                "emb": next((tok for tok in parts[2:] if tok in ("yes", "no")), "unknown"),
            }
        )
    return entries


def _check_font_substitutions(
    pdf_font_entries: Sequence[Dict[str, str]],
    expected_fonts: Sequence[str],
) -> List[Dict[str, str]]:
    """比对预期字体与 PDF 实际使用字体，生成字体替换/未嵌入告警。"""
    warnings: List[Dict[str, str]] = []
    if not pdf_font_entries:
        return warnings
    norm = lambda s: re.sub(r"[\s_\-,]+", "", (s or "").lower())
    pdf_norms = [norm(e["name"]) for e in pdf_font_entries]

    for exp in expected_fonts:
        ef = (exp or "").strip()
        if not ef:
            continue
        en = norm(ef)
        # 常见等义别名映射
        aliases = {en}
        if "microsoftyahei" in en:
            aliases.update({"msyh", "yahei"})
        if "notosanscjk" in en:
            aliases.update({"notosanscjksc", "sourcehansanssc", "sourcehansans"})
        if "wenquanyi" in en:
            aliases.update({"wqyzenhei", "wqymicrohei"})
        if not any(any(a in pn or pn in a for a in aliases if len(a) >= 4) for pn in pdf_norms):
            warnings.append(
                {
                    "code": "PDF_FONT_SUBSTITUTED",
                    "expected_font": ef,
                    "actual_pdf_fonts": ", ".join(sorted({e["name"] for e in pdf_font_entries})[:8]),
                    "message": f"期望字体 {ef} 未出现在导出 PDF 字体表中，LibreOffice 可能已执行替代字体渲染",
                }
            )
    for e in pdf_font_entries:
        if e.get("type", "").lower().startswith("type3"):
            warnings.append(
                {
                    "code": "PDF_TYPE3_FONT",
                    "expected_font": e["name"],
                    "actual_pdf_fonts": e["name"],
                    "message": f"导出 PDF 含 Type 3 位图/路径字体 {e['name']}，存在清晰度或乱码风险",
                }
            )
        if e.get("emb") == "no":
            warnings.append(
                {
                    "code": "PDF_FONT_NOT_EMBEDDED",
                    "expected_font": e["name"],
                    "actual_pdf_fonts": e["name"],
                    "message": f"导出 PDF 字体 {e['name']} 未嵌入，跨设备查看可能发生回退",
                }
            )
    return warnings


def inspect_rendered_pngs(
    png_paths: Sequence[Path],
    expected_aspect: Optional[float] = None,
) -> Dict[str, Any]:
    """用 PIL 检测导出 PNG 是否存在空白页、比例失配或异常边缘裁剪。"""
    if importlib.util.find_spec("PIL") is None or not png_paths:
        return {"checked": False, "blank_pages": [], "clip_warnings": [], "aspect_warnings": [], "page_stats": []}

    from PIL import Image, ImageStat  # type: ignore

    blank_pages: List[int] = []
    clip_warnings: List[Dict[str, Any]] = []
    aspect_warnings: List[Dict[str, Any]] = []
    page_stats: List[Dict[str, Any]] = []

    for idx, p in enumerate(png_paths, start=1):
        with Image.open(p) as raw_im:
            im = raw_im.convert("RGB")
            w, h = im.size
            stat = ImageStat.Stat(im)
            mean_std = sum(stat.stddev) / 3.0
            is_blank = mean_std < 3.0

            # 估算背景色（取四角像素均值）
            corners = [im.getpixel((0, 0)), im.getpixel((w - 1, 0)), im.getpixel((0, h - 1)), im.getpixel((w - 1, h - 1))]
            bg = tuple(sum(c[ch] for c in corners) / 4.0 for ch in range(3))

            # 抽样检查四边 2px 内是否存在与背景显著不同的非均匀内容（防正文贴边/裁剪）
            clipped_edges: List[str] = []
            if not is_blank and w >= 40 and h >= 40:
                def _edge_stats(coords: Sequence[tuple[int, int]]) -> tuple[float, float]:
                    vals = [im.getpixel((x, y)) for x, y in coords]
                    diffs = sum(1 for px in vals if sum(abs(px[c] - bg[c]) for c in range(3)) > 65)
                    frac = diffs / max(1, len(vals))
                    # 若整条边几乎纯色（如顶部装饰条），方差很低，不判为内容裁剪
                    luminances = [0.299 * px[0] + 0.587 * px[1] + 0.114 * px[2] for px in vals]
                    avg_l = sum(luminances) / len(luminances)
                    var_l = sum((lv - avg_l) ** 2 for lv in luminances) / len(luminances)
                    return frac, math.sqrt(var_l)

                step_x = max(1, w // 120)
                step_y = max(1, h // 90)
                edges = {
                    "top": [(x, 1) for x in range(0, w, step_x)],
                    "bottom": [(x, h - 2) for x in range(0, w, step_x)],
                    "left": [(1, y) for y in range(0, h, step_y)],
                    "right": [(w - 2, y) for y in range(0, h, step_y)],
                }
                for ename, coords in edges.items():
                    frac, std_l = _edge_stats(coords)
                    if frac > 0.25 and std_l > 18.0:
                        clipped_edges.append(ename)

            if is_blank:
                blank_pages.append(idx)
            if clipped_edges:
                clip_warnings.append({"slide": idx, "edges": clipped_edges, "file": p.name})
            if expected_aspect and h > 0:
                ratio = w / h
                if abs(ratio / expected_aspect - 1.0) > 0.02:
                    aspect_warnings.append({"slide": idx, "actual_ratio": round(ratio, 3), "expected_ratio": round(expected_aspect, 3)})

            page_stats.append(
                {
                    "slide": idx,
                    "file": p.name,
                    "size": [w, h],
                    "mean_stddev": round(mean_std, 2),
                    "is_blank": is_blank,
                    "clipped_edges": clipped_edges,
                }
            )

    return {
        "checked": True,
        "blank_pages": blank_pages,
        "clip_warnings": clip_warnings,
        "aspect_warnings": aspect_warnings,
        "page_stats": page_stats,
    }


def build_slides_overview_png(
    png_paths: Sequence[Path],
    out_path: Path,
    cols: int = 3,
    thumb_w: int = 480,
    flagged_slides: Optional[set[int]] = None,
) -> Optional[Path]:
    """用 PIL 将全册 PNG 合成带页码角标与异常红框的 slides_overview.png 网格总览图。"""
    if importlib.util.find_spec("PIL") is None or not png_paths:
        return None
    from PIL import Image, ImageDraw  # type: ignore

    flagged = flagged_slides or set()
    with Image.open(png_paths[0]) as first:
        aspect = first.height / max(1, first.width)
    thumb_h = max(120, int(round(thumb_w * aspect)))
    n = len(png_paths)
    ncols = min(cols, max(1, n))
    nrows = (n + ncols - 1) // ncols
    gap = 18
    header_h = 44
    canvas_w = ncols * thumb_w + (ncols + 1) * gap
    canvas_h = header_h + nrows * thumb_h + (nrows + 1) * gap

    sheet = Image.new("RGB", (canvas_w, canvas_h), (241, 245, 249))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle([0, 0, canvas_w, header_h], fill=(15, 23, 42))
    draw.text((gap, 14), f"Slides Overview ({n} pages) - Visual QA Grid", fill=(248, 250, 252))

    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
    for i, p in enumerate(png_paths):
        s_num = i + 1
        r, c = divmod(i, ncols)
        x0 = gap + c * (thumb_w + gap)
        y0 = header_h + gap + r * (thumb_h + gap)
        with Image.open(p) as im:
            thumb = im.convert("RGB").resize((thumb_w, thumb_h), resample)
        sheet.paste(thumb, (x0, y0))
        border_col = (220, 38, 38) if s_num in flagged else (148, 163, 184)
        draw.rectangle([x0, y0, x0 + thumb_w, y0 + thumb_h], outline=border_col, width=3 if s_num in flagged else 1)
        badge_col = (220, 38, 38) if s_num in flagged else (15, 23, 42)
        draw.rectangle([x0 + 6, y0 + 6, x0 + 62, y0 + 26], fill=badge_col)
        draw.text((x0 + 12, y0 + 10), f"#{s_num:02d}{' !' if s_num in flagged else ''}", fill=(255, 255, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out_path, format="PNG")
    return out_path


def _export_svg_fallback(pptx_path: Path, previews_dir: Path) -> Dict[str, Any]:
    """纯标准库生成逐页 SVG 版心/占位符/图片覆盖检查图与总览图。"""
    previews_dir.mkdir(parents=True, exist_ok=True)
    p_ns = NS["p"]
    svg_files: List[str] = []
    thumbs: List[str] = []

    with zipfile.ZipFile(pptx_path, "r") as zf:
        pres = read_xml_part(zf, "ppt/presentation.xml")
        sld_sz = pres.find(f"{{{p_ns}}}sldSz") if pres is not None else None
        cx = int(sld_sz.attrib.get("cx", 12192000)) if sld_sz is not None else 12192000
        cy = int(sld_sz.attrib.get("cy", 6858000)) if sld_sz is not None else 6858000
        vb_w = 960
        vb_h = int(round(vb_w * cy / cx))
        sx = vb_w / cx
        sy = vb_h / cy

        ordered = list_slides_in_order(zf)
        for item in ordered:
            s_num = item["index"]
            root = read_xml_part(zf, item["part"]) if item["exists"] else None
            elems: List[str] = [
                f'<rect x="0" y="0" width="{vb_w}" height="{vb_h}" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="2"/>',
                f'<rect x="0" y="0" width="{vb_w}" height="8" fill="#0B2545"/>',
                f'<rect x="{0.6*EMU_PER_INCH*sx:.1f}" y="{0.4*EMU_PER_INCH*sy:.1f}" '
                f'width="{vb_w - 1.2*EMU_PER_INCH*sx:.1f}" height="{vb_h - 0.8*EMU_PER_INCH*sy:.1f}" '
                f'fill="none" stroke="#94A3B8" stroke-dasharray="5,4" stroke-width="1"/>',
            ]
            if root is not None:
                sp_tree = root.find(f".//{{{p_ns}}}cSld/{{{p_ns}}}spTree")
                if sp_tree is not None:
                    for sp in sp_tree.findall(f"{{{p_ns}}}sp"):
                        meta = extract_placeholder_meta(sp)
                        bb = meta["bbox"]
                        if not bb:
                            continue
                        x, y, w, h = bb["x"] * sx, bb["y"] * sy, bb["cx"] * sx, bb["cy"] * sy
                        is_title = meta["ph_type"] in ("ctrTitle", "title") or meta["name"].lower().startswith("title")
                        stroke = "#0B2545" if is_title else "#3B82F6"
                        fill = "rgba(11,37,69,0.06)" if is_title else "rgba(59,130,246,0.05)"
                        elems.append(
                            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
                            f'fill="{fill}" stroke="{stroke}" stroke-width="1"/>'
                        )
                        label = (meta["text"] or meta["name"] or meta["ph_type"]).splitlines()[0][:36]
                        elems.append(
                            f'<text x="{x+6:.1f}" y="{y+16:.1f}" font-family="sans-serif" font-size="11" fill="#1E293B">'
                            f'{xml_escape(label)}</text>'
                        )
                    for pic in sp_tree.findall(f"{{{p_ns}}}pic"):
                        bb = get_xfrm_bbox(pic)
                        if not bb:
                            continue
                        x, y, w, h = bb["x"] * sx, bb["y"] * sy, bb["cx"] * sx, bb["cy"] * sy
                        elems.append(
                            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
                            f'fill="rgba(16,185,129,0.10)" stroke="#059669" stroke-width="1.5"/>'
                        )
                        elems.append(
                            f'<line x1="{x:.1f}" y1="{y:.1f}" x2="{x+w:.1f}" y2="{y+h:.1f}" stroke="#059669" stroke-width="0.8"/>'
                        )
                        elems.append(
                            f'<text x="{x+w/2:.1f}" y="{y+h/2:.1f}" text-anchor="middle" font-family="sans-serif" '
                            f'font-size="12" fill="#065F46">IMAGE {bb["cx"]/EMU_PER_INCH:.2f}×{bb["cy"]/EMU_PER_INCH:.2f} in</text>'
                        )
                    for gf in sp_tree.findall(f"{{{p_ns}}}graphicFrame"):
                        xf = gf.find(f"./{{{p_ns}}}xfrm")
                        if xf is None:
                            continue
                        off, ext = xf.find(f"{{{NS['a']}}}off"), xf.find(f"{{{NS['a']}}}ext")
                        if off is None or ext is None:
                            continue
                        x, y = int(off.attrib["x"]) * sx, int(off.attrib["y"]) * sy
                        w, h = int(ext.attrib["cx"]) * sx, int(ext.attrib["cy"]) * sy
                        elems.append(
                            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
                            f'fill="rgba(245,158,11,0.09)" stroke="#D97706" stroke-width="1.2"/>'
                        )
                        elems.append(
                            f'<text x="{x+w/2:.1f}" y="{y+h/2:.1f}" text-anchor="middle" font-family="sans-serif" '
                            f'font-size="12" fill="#92400E">TABLE</text>'
                        )
            elems.append(
                f'<text x="{vb_w-12}" y="{vb_h-10}" text-anchor="end" font-family="sans-serif" font-size="10" fill="#64748B">'
                f'SVG wireframe fallback · Slide {s_num}/{len(ordered)}</text>'
            )
            inner = "".join(elems)
            svg_path = previews_dir / f"slide_{s_num:02d}.svg"
            svg_path.write_text(
                f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb_w} {vb_h}" width="{vb_w}" height="{vb_h}">{inner}</svg>\n',
                encoding="utf-8",
            )
            svg_files.append(f"previews/{svg_path.name}")
            thumbs.append(inner)

    cols = min(3, max(1, len(thumbs)))
    rows = (len(thumbs) + cols - 1) // cols
    tw, th, gap = 320, int(round(320 * vb_h / vb_w)), 16
    ow = cols * tw + (cols + 1) * gap
    oh = rows * th + (rows + 1) * gap + 32
    tiles = [
        f'<rect x="0" y="0" width="{ow}" height="{oh}" fill="#F8FAFC"/>',
        f'<text x="{gap}" y="22" font-family="sans-serif" font-size="14" fill="#0F172A">'
        f'Layout Wireframe Overview (SVG fallback, NOT LibreOffice render) · {len(thumbs)} slides</text>',
    ]
    for i, inner in enumerate(thumbs):
        r, c = divmod(i, cols)
        tx = gap + c * (tw + gap)
        ty = 32 + gap + r * (th + gap)
        scale = tw / vb_w
        tiles.append(f'<g transform="translate({tx},{ty}) scale({scale:.5f})">{inner}</g>')
    overview_path = previews_dir / "deck_overview.svg"
    overview_path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {ow} {oh}" width="{ow}" height="{oh}">{"".join(tiles)}</svg>\n',
        encoding="utf-8",
    )
    return {
        "svg_pages": svg_files,
        "overview_svg": "previews/deck_overview.svg",
        "slide_count_svg": len(svg_files),
    }


def render_and_verify(
    pptx_path: Path,
    out_dir: Path,
    manifest: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """执行渲染核验：无 LibreOffice 时诚实输出 unavailable_fallback_svg。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    previews_dir = out_dir / "previews"
    p_ns = NS["p"]
    with zipfile.ZipFile(pptx_path, "r") as zf:
        pptx_slides = len(list_slides_in_order(zf))
        pres = read_xml_part(zf, "ppt/presentation.xml")
        sld_sz = pres.find(f"{{{p_ns}}}sldSz") if pres is not None else None
        cx = int(sld_sz.attrib.get("cx", 12192000)) if sld_sz is not None else 12192000
        cy = int(sld_sz.attrib.get("cy", 6858000)) if sld_sz is not None else 6858000
        expected_aspect = cx / max(1, cy)

    expected_fonts = sorted(set((manifest.get("fonts_used") or {}).values())) if manifest else []

    lo_bin = shutil.which("libreoffice") or shutil.which("soffice")
    ppm_bin = shutil.which("pdftoppm")
    pdffonts_bin = shutil.which("pdffonts")

    if not lo_bin or not ppm_bin:
        missing = []
        if not lo_bin:
            missing.append("libreoffice/soffice")
        if not ppm_bin:
            missing.append("pdftoppm")
        svg_info = _export_svg_fallback(pptx_path, previews_dir)
        return {
            "render_status": "unavailable_fallback_svg",
            "real_pdf_png_rendered": False,
            "missing_tools": missing,
            "pptx_slide_count": pptx_slides,
            "pdf_file": None,
            "pdf_page_count": None,
            "png_pages": [],
            "png_page_count": 0,
            "overview_png": None,
            "page_count_match": None,
            "pdf_fonts": [],
            "font_substitution_warnings": [],
            "pil_qa": {"checked": False, "blank_pages": [], "clip_warnings": [], "aspect_warnings": []},
            "svg_fallback": svg_info,
            "note": f"环境缺少 {', '.join(missing)}，未生成真实 PDF/PNG；已导出纯标准库 SVG 版心覆盖检查图，严禁视为真实渲染完成。",
        }

    # 真实 LibreOffice 转 PDF（使用独立 UserProfile 避免容器锁冲突）
    pdf_path = out_dir / f"{pptx_path.stem}.pdf"
    if pdf_path.exists():
        pdf_path.unlink()
    with tempfile.TemporaryDirectory(prefix="lo_profile_") as lo_prof:
        proc_lo = subprocess.run(
            [
                lo_bin,
                f"-env:UserInstallation={Path(lo_prof).as_uri()}",
                "--headless",
                "--convert-to",
                "pdf",
                "--outdir",
                str(out_dir),
                str(pptx_path),
            ],
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    if proc_lo.returncode != 0 or not pdf_path.is_file():
        svg_info = _export_svg_fallback(pptx_path, previews_dir)
        return {
            "render_status": "render_failed_fallback_svg",
            "real_pdf_png_rendered": False,
            "missing_tools": [],
            "error": (proc_lo.stderr or proc_lo.stdout or "LibreOffice conversion failed")[:600],
            "pptx_slide_count": pptx_slides,
            "overview_png": None,
            "svg_fallback": svg_info,
        }

    previews_dir.mkdir(parents=True, exist_ok=True)
    for old_png in previews_dir.glob("slide-*.png"):
        old_png.unlink()
    prefix = previews_dir / "slide"
    proc_ppm = subprocess.run(
        [ppm_bin, "-png", "-r", "120", str(pdf_path), str(prefix)],
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    png_files = sorted(previews_dir.glob("slide-*.png"), key=_natural_page_key)
    pdf_pages = _count_pdf_pages(pdf_path)

    pdf_font_entries = _parse_pdffonts(pdf_path, pdffonts_bin) if pdffonts_bin else []
    font_sub_warns = _check_font_substitutions(pdf_font_entries, expected_fonts)

    pil_qa = inspect_rendered_pngs(png_files, expected_aspect=expected_aspect)
    flagged = set(pil_qa.get("blank_pages") or []) | {w["slide"] for w in pil_qa.get("clip_warnings") or []}
    overview_png_path = build_slides_overview_png(
        png_files, previews_dir / "slides_overview.png", cols=3, flagged_slides=flagged
    )

    match = (pdf_pages == pptx_slides) and (len(png_files) == pptx_slides)
    status = "rendered_ok" if (proc_ppm.returncode == 0 and match) else "rendered_with_mismatch"
    if status == "rendered_ok" and pil_qa.get("blank_pages"):
        status = "rendered_with_blank_pages"
    return {
        "render_status": status,
        "real_pdf_png_rendered": True,
        "missing_tools": [],
        "pptx_slide_count": pptx_slides,
        "pdf_file": pdf_path.name,
        "pdf_page_count": pdf_pages,
        "png_pages": [f"previews/{p.name}" for p in png_files],
        "png_page_count": len(png_files),
        "overview_png": f"previews/{overview_png_path.name}" if overview_png_path else None,
        "page_count_match": match,
        "pdf_fonts": sorted({e["name"] for e in pdf_font_entries}),
        "pdf_font_details": pdf_font_entries,
        "font_substitution_warnings": font_sub_warns,
        "pil_qa": pil_qa,
        "note": (
            "已通过 LibreOffice + pdftoppm 实际导出 PDF/PNG、合成 slides_overview.png 并完成页数与图像质检。"
            if status == "rendered_ok"
            else "导出存在页数不一致或空白页异常，请查看 slides_overview.png 与 pil_qa 明细！"
        ),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="导出 PDF/PNG 并核验渲染一致性（缺失工具时诚实 SVG 回退）")
    parser.add_argument("--pptx", required=True, help="待渲染 .pptx 路径")
    parser.add_argument("--out-dir", required=True, help="输出目录（生成 PDF / previews/*.png 或 *.svg）")
    parser.add_argument("--report", required=True, help="输出 render_report.json 路径")
    parser.add_argument("--manifest", help="可选：adaptation_manifest.json 路径，用于核对字体替换告警")
    args = parser.parse_args(argv)

    manifest = read_json(args.manifest) if args.manifest and Path(args.manifest).is_file() else None
    rep = render_and_verify(Path(args.pptx), Path(args.out_dir), manifest=manifest)
    write_json(args.report, rep)
    print(
        f"[render_verify] status={rep['render_status']}, pptx_slides={rep['pptx_slide_count']}, "
        f"real={rep['real_pdf_png_rendered']}, font_warns={len(rep.get('font_substitution_warnings') or [])}"
    )
    return 0 if rep["render_status"] in ("rendered_ok", "unavailable_fallback_svg") else 1


if __name__ == "__main__":
    raise SystemExit(main())
