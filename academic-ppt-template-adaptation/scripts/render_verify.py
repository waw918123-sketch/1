#!/usr/bin/env python3
"""导出渲染核验：优先 LibreOffice+pdftoppm 真实导出 PDF/PNG；缺失时诚实输出 SVG 版心覆盖图。"""

from __future__ import annotations

import argparse
import re
import shutil
import subprocess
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
    extract_placeholder_meta,
    get_xfrm_bbox,
    list_slides_in_order,
    read_xml_part,
    write_json,
    xml_escape,
)


def _count_pdf_pages(pdf_path: Path) -> Optional[int]:
    if shutil.which("pdfinfo"):
        proc = subprocess.run(["pdfinfo", str(pdf_path)], capture_output=True, text=True, timeout=15, check=False)
        if proc.returncode == 0:
            m = re.search(r"(?m)^Pages:\s*(\d+)", proc.stdout)
            if m:
                return int(m.group(1))
    # 纯标准库简易兜底统计 /Type /Page
    raw = pdf_path.read_bytes()
    hits = re.findall(rb"/Type\s*/Page(?![sA-Za-z])", raw)
    return len(hits) if hits else None


def _export_svg_fallback(pptx_path: Path, previews_dir: Path) -> Dict[str, Any]:
    """纯标准库生成逐页 SVG 版心/占位符/图片覆盖检查图与总览图。"""
    previews_dir.mkdir(parents=True, exist_ok=True)
    p_ns, a_ns = NS["p"], NS["a"]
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

    # 总览拼接图（每行 3 页）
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


def render_and_verify(pptx_path: Path, out_dir: Path) -> Dict[str, Any]:
    """执行渲染核验：无 LibreOffice 时诚实输出 unavailable_fallback_svg。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    previews_dir = out_dir / "previews"
    with zipfile.ZipFile(pptx_path, "r") as zf:
        pptx_slides = len(list_slides_in_order(zf))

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
            "page_count_match": None,
            "pdf_fonts": [],
            "svg_fallback": svg_info,
            "note": f"环境缺少 {', '.join(missing)}，未生成真实 PDF/PNG；已导出纯标准库 SVG 版心覆盖检查图，严禁视为真实渲染完成。",
        }

    # 真实 LibreOffice 转 PDF
    pdf_path = out_dir / f"{pptx_path.stem}.pdf"
    if pdf_path.exists():
        pdf_path.unlink()
    proc_lo = subprocess.run(
        [lo_bin, "--headless", "--convert-to", "pdf", "--outdir", str(out_dir), str(pptx_path)],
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
    png_files = sorted(previews_dir.glob("slide-*.png"))
    pdf_pages = _count_pdf_pages(pdf_path)

    pdf_fonts: List[str] = []
    if pdffonts_bin:
        pf = subprocess.run([pdffonts_bin, str(pdf_path)], capture_output=True, text=True, timeout=20, check=False)
        if pf.returncode == 0:
            for ln in pf.stdout.splitlines()[2:]:
                tok = ln.split()
                if tok:
                    pdf_fonts.append(tok[0])

    match = (pdf_pages == pptx_slides) and (len(png_files) == pptx_slides)
    status = "rendered_ok" if (proc_ppm.returncode == 0 and match) else "rendered_with_mismatch"
    return {
        "render_status": status,
        "real_pdf_png_rendered": True,
        "missing_tools": [],
        "pptx_slide_count": pptx_slides,
        "pdf_file": pdf_path.name,
        "pdf_page_count": pdf_pages,
        "png_pages": [f"previews/{p.name}" for p in png_files],
        "png_page_count": len(png_files),
        "page_count_match": match,
        "pdf_fonts": sorted(set(pdf_fonts)),
        "note": "已通过 LibreOffice + pdftoppm 实际导出 PDF/PNG 并核对页数。" if match else "导出页数与 pptx 页数不一致，请逐页排查！",
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="导出 PDF/PNG 并核验渲染一致性（缺失工具时诚实 SVG 回退）")
    parser.add_argument("--pptx", required=True, help="待渲染 .pptx 路径")
    parser.add_argument("--out-dir", required=True, help="输出目录（生成 PDF / previews/*.png 或 *.svg）")
    parser.add_argument("--report", required=True, help="输出 render_report.json 路径")
    args = parser.parse_args(argv)

    rep = render_and_verify(Path(args.pptx), Path(args.out_dir))
    write_json(args.report, rep)
    print(f"[render_verify] status={rep['render_status']}, pptx_slides={rep['pptx_slide_count']}, real={rep['real_pdf_png_rendered']}")
    return 0 if rep["render_status"] in ("rendered_ok", "unavailable_fallback_svg") else 1


if __name__ == "__main__":
    raise SystemExit(main())
