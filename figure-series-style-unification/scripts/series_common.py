#!/usr/bin/env python3
"""系列图素材与风格统一公共工具库（纯 Python 3 标准库，兼容可选 PIL/matplotlib 增强）。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
import re
import shutil
import struct
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".gif"}
VECTOR_EXTENSIONS = {".svg"}
RASTER_EMBED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
STYLE_DOC_EXTENSIONS = {".json", ".yaml", ".yml", ".toml", ".md", ".txt", ".csv"}
TEXT_READ_EXTENSIONS = {".json", ".md", ".txt", ".csv", ".tsv", ".svg", ".yaml", ".yml", ".toml"}

FORBIDDEN_COLORMAPS = ("jet", "rainbow", "hsv", "gist_rainbow", "nipy_spectral", "spectral")
FORBIDDEN_EFFECTS = ("3d_bevel", "heavy_drop_shadow", "lens_flare", "watermark", "neon_glow")

DEFAULT_STYLE_CORE: dict[str, Any] = {
    "palette": {
        "primary": "#0072b2",
        "secondary": "#009e73",
        "accent": "#d55e00",
        "highlight": "#e69f00",
        "neutral": "#64748b",
        "alert": "#cc79a7",
        "background": "#ffffff",
        "surface": "#f8fafc",
        "border": "#cbd5e1",
        "text_primary": "#0f172a",
        "text_secondary": "#475569",
        "edge": "#334155",
    },
    "typography": {
        "font_family_latin": "Arial, Helvetica, sans-serif",
        "font_family_cjk": "Noto Sans CJK SC, Microsoft YaHei, PingFang SC, SimHei, sans-serif",
        "font_stack": "Arial, Helvetica, Noto Sans CJK SC, Microsoft YaHei, PingFang SC, sans-serif",
        "font_sizes": {
            "title": 20,
            "subtitle": 13,
            "node_label": 12,
            "node_sublabel": 10,
            "edge_label": 10,
            "legend": 10,
            "annotation": 10,
        },
        "min_font_size": 9,
        "font_weight_title": "bold",
        "font_weight_body": "normal",
    },
    "strokes": {
        "frame": 1.5,
        "node": 1.6,
        "edge": 1.8,
        "accent_edge": 2.4,
        "divider": 1.0,
        "icon": 1.8,
    },
    "corner_radius": {
        "panel": 12,
        "node": 8,
        "badge": 4,
    },
    "arrow": {
        "style": "triangle",
        "size": 8,
        "head_width": 6,
    },
    "canvas_rules": {
        "default_width": 1200,
        "default_height": 680,
        "margin": 48,
        "grid_unit": 8,
        "min_node_gap": 36,
        "node_padding": 14,
        "preferred_dpi": 300,
    },
    "icon_style": "flat_outline_rounded_consistent_stroke",
    "forbidden_colormaps": list(FORBIDDEN_COLORMAPS),
    "forbidden_effects": list(FORBIDDEN_EFFECTS),
}

LOCKED_STYLE_KEYS = (
    "palette",
    "typography",
    "strokes",
    "corner_radius",
    "arrow",
    "canvas_rules",
    "icon_style",
    "forbidden_colormaps",
    "forbidden_effects",
)

CSS_NAMED_COLORS = {
    "white": "#ffffff",
    "black": "#000000",
    "red": "#ff0000",
    "green": "#008000",
    "blue": "#0000ff",
    "gray": "#808080",
    "grey": "#808080",
    "orange": "#ffa500",
    "yellow": "#ffff00",
    "purple": "#800080",
    "cyan": "#00ffff",
    "magenta": "#ff00ff",
    "silver": "#c0c0c0",
    "navy": "#000080",
    "teal": "#008080",
    "maroon": "#800000",
    "olive": "#808000",
    "lime": "#00ff00",
    "aqua": "#00ffff",
    "fuchsia": "#ff00ff",
}

HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
RGB_RE = re.compile(r"^rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})(?:\s*,\s*[\d.]+)?\s*\)$", re.IGNORECASE)
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")
SHAPE_TAGS = {"rect", "circle", "ellipse", "polygon", "polyline", "path", "line"}
ASSET_DIR_HINTS = {"asset", "assets", "icon", "icons", "material", "materials", "sprite", "sprites", "element", "elements", "symbol", "symbols"}
REF_DIR_HINTS = {"ref", "refs", "reference", "references", "style", "styles", "anchor", "anchors", "palette", "brand"}
REF_NAME_HINTS = ("ref", "reference", "style", "anchor", "palette", "template_style", "参考", "风格", "锚点")
FIG_DIR_HINTS = {"fig", "figs", "figure", "figures", "panel", "panels", "series", "chart", "charts", "diagram", "diagrams", "input_figures", "raw_figs", "raw"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_text_safe(path: Path) -> tuple[str, dict[str, Any]]:
    """安全读取文本文件，自动识别 UTF-8/UTF-16/GB18030 并记录异常字符。"""
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        candidates = ["utf-8-sig"]
    elif raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        candidates = ["utf-16"]
    else:
        candidates = ["utf-8", "gb18030", "utf-16-le", "utf-16-be"]

    for enc in candidates:
        try:
            text = raw.decode(enc)
            return text, {"encoding": enc, "had_replacement": "\ufffd" in text, "bytes": len(raw)}
        except UnicodeDecodeError:
            continue

    text = raw.decode("utf-8", errors="replace")
    return text, {"encoding": "utf-8-replace", "had_replacement": True, "bytes": len(raw)}


def read_json(path: Path) -> Any:
    text, meta = read_text_safe(path)
    data = json.loads(text)
    if meta.get("had_replacement"):
        raise ValueError(f"JSON 文件包含损坏编码字符: {path.name}")
    return data


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    path.write_text(content, encoding="utf-8", newline="\n")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def canonical_json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_hash(data: Any) -> str:
    return hashlib.sha256(canonical_json(data).encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def compute_input_manifest(input_dir: Path) -> dict[str, Any]:
    """只读计算输入目录文件指纹，仅使用相对 POSIX 路径，避免记录宿主机绝对路径。"""
    files: dict[str, dict[str, Any]] = {}
    symlinks: list[str] = []
    if input_dir.exists() and input_dir.is_dir():
        for entry in sorted(input_dir.rglob("*"), key=lambda p: p.as_posix()):
            if "__pycache__" in entry.parts:
                continue
            rel = entry.relative_to(input_dir).as_posix()
            if entry.is_symlink():
                symlinks.append(rel)
                continue
            if entry.is_file():
                files[rel] = {
                    "size_bytes": entry.stat().st_size,
                    "sha256": sha256_file(entry),
                }
    return {
        "file_count": len(files),
        "symlinks": symlinks,
        "files": files,
        "manifest_sha256": canonical_hash(files),
    }


def _looks_like_case_dict(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    keys = set(obj.keys())
    return bool(keys & {"case_id", "output_contract", "figures", "series", "panels", "assets", "materials", "style_rules"})


def _is_path_in_hints(rel_posix: str, dir_hints: set[str]) -> bool:
    parts = [p.lower() for p in Path(rel_posix).parts[:-1]]
    return any(p in dir_hints for p in parts)


def discover_input_layout(input_dir: Path, manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """递归扫描输入目录，自动识别 case.json、task.md、参考图、已有系列图与可用素材（不写死固定文件名）。"""
    mf = manifest or compute_input_manifest(input_dir)
    all_rels = sorted(mf.get("files", {}).keys())

    # 1. 自动识别 case JSON
    case_candidates: list[tuple[int, int, str, dict[str, Any]]] = []
    for rel in all_rels:
        p = Path(rel)
        if p.suffix.lower() != ".json":
            continue
        name_low = p.name.lower()
        depth = len(p.parts) - 1
        priority = 0 if name_low == "case.json" else (1 if "case" in name_low else 2)
        if priority == 2 and depth > 2:
            continue
        try:
            data = read_json(input_dir / rel)
        except Exception:  # noqa: BLE001
            continue
        if priority == 0 or (priority in (1, 2) and _looks_like_case_dict(data)):
            case_candidates.append((priority, depth, rel, data if isinstance(data, dict) else {}))

    case_candidates.sort(key=lambda t: (t[0], t[1], t[2]))
    case_rel = case_candidates[0][2] if case_candidates else None
    case_data = case_candidates[0][3] if case_candidates else {}

    # 2. 自动识别 task.md / 说明文档
    task_candidates: list[tuple[int, int, str]] = []
    for rel in all_rels:
        p = Path(rel)
        if p.suffix.lower() != ".md":
            continue
        name_low = p.name.lower()
        depth = len(p.parts) - 1
        if name_low == "task.md":
            task_candidates.append((0, depth, rel))
        elif "task" in name_low or "prompt" in name_low or "brief" in name_low:
            task_candidates.append((1, depth, rel))
        elif name_low.startswith("readme"):
            task_candidates.append((2, depth, rel))
    task_candidates.sort()
    task_rel = task_candidates[0][2] if task_candidates else None

    def _norm_ref(val: str) -> str:
        return Path(str(val).replace("\\", "/")).as_posix().lstrip("./")

    # 收集 case.json 中显式引用的路径
    explicit_asset_rels: set[str] = set()
    for raw_a in (case_data.get("assets") or case_data.get("materials") or case_data.get("objects") or []):
        if isinstance(raw_a, dict):
            ap = raw_a.get("path") or raw_a.get("file") or raw_a.get("source")
            if ap:
                explicit_asset_rels.add(_norm_ref(str(ap)))
        elif isinstance(raw_a, str):
            explicit_asset_rels.add(_norm_ref(raw_a))

    explicit_fig_rels: set[str] = set()
    for raw_f in (case_data.get("figures") or case_data.get("series") or case_data.get("panels") or []):
        if isinstance(raw_f, dict):
            fp = raw_f.get("source_file") or raw_f.get("file") or raw_f.get("path")
            if fp:
                explicit_fig_rels.add(_norm_ref(str(fp)))

    explicit_ref_rels: set[str] = set()
    ref_field = case_data.get("reference_images") or case_data.get("style_references") or case_data.get("reference_image")
    if isinstance(ref_field, str):
        explicit_ref_rels.add(_norm_ref(ref_field))
    elif isinstance(ref_field, list):
        for r in ref_field:
            if isinstance(r, str):
                explicit_ref_rels.add(_norm_ref(r))
            elif isinstance(r, dict):
                rp = r.get("path") or r.get("file") or r.get("source")
                if rp:
                    explicit_ref_rels.add(_norm_ref(str(rp)))
    ref_style_obj = case_data.get("style_rules") or case_data.get("reference_style") or case_data.get("style") or {}
    if isinstance(ref_style_obj, dict):
        for rk in ("reference_image", "anchor_image", "style_reference"):
            rv = ref_style_obj.get(rk)
            if isinstance(rv, str) and rv.strip():
                explicit_ref_rels.add(_norm_ref(rv))

    # 3. 分类其他文件
    reference_images: list[str] = []
    existing_svgs: list[str] = []
    existing_rasters: list[str] = []
    asset_files: list[str] = []
    style_docs: list[str] = []

    for rel in all_rels:
        if rel == case_rel or rel == task_rel:
            continue
        p = Path(rel)
        ext = p.suffix.lower()
        norm_rel = p.as_posix()
        stem_low = p.stem.lower()
        is_in_ref_dir = _is_path_in_hints(norm_rel, REF_DIR_HINTS)
        is_in_asset_dir = _is_path_in_hints(norm_rel, ASSET_DIR_HINTS)
        is_in_fig_dir = _is_path_in_hints(norm_rel, FIG_DIR_HINTS)
        name_looks_ref = any(tok in stem_low for tok in REF_NAME_HINTS)

        if ext in VECTOR_EXTENSIONS:
            if norm_rel in explicit_fig_rels:
                existing_svgs.append(norm_rel)
            elif norm_rel in explicit_asset_rels or (is_in_asset_dir and not is_in_fig_dir):
                asset_files.append(norm_rel)
            else:
                existing_svgs.append(norm_rel)
        elif ext in IMAGE_EXTENSIONS:
            if norm_rel in explicit_ref_rels or is_in_ref_dir or (name_looks_ref and not is_in_asset_dir):
                reference_images.append(norm_rel)
            elif norm_rel in explicit_fig_rels:
                existing_rasters.append(norm_rel)
            elif norm_rel in explicit_asset_rels or (is_in_asset_dir and not is_in_fig_dir):
                asset_files.append(norm_rel)
            else:
                existing_rasters.append(norm_rel)
        elif ext in STYLE_DOC_EXTENSIONS:
            style_docs.append(norm_rel)

    return {
        "case_rel": case_rel,
        "case_data": case_data,
        "task_rel": task_rel,
        "reference_images": sorted(dict.fromkeys(reference_images)),
        "existing_svgs": sorted(dict.fromkeys(existing_svgs)),
        "existing_rasters": sorted(dict.fromkeys(existing_rasters)),
        "asset_files": sorted(dict.fromkeys(asset_files)),
        "style_docs": sorted(dict.fromkeys(style_docs)),
        "manifest": mf,
    }


def normalize_color(value: str | None) -> str | None:
    if not value:
        return None
    s = value.strip().lower()
    if s in ("none", "transparent", "inherit", "currentcolor"):
        return None
    if s.startswith("url("):
        return None
    if s in CSS_NAMED_COLORS:
        return CSS_NAMED_COLORS[s]
    m_hex = HEX_RE.match(s)
    if m_hex:
        h = m_hex.group(1)
        if len(h) == 3:
            h = "".join(ch * 2 for ch in h)
        elif len(h) == 8:
            h = h[:6]
        return f"#{h.lower()}"
    m_rgb = RGB_RE.match(s)
    if m_rgb:
        r, g, b = (max(0, min(255, int(m_rgb.group(i)))) for i in (1, 2, 3))
        return f"#{r:02x}{g:02x}{b:02x}"
    return None


def hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    norm = normalize_color(hex_color)
    if not norm:
        raise ValueError(f"非法颜色值: {hex_color}")
    return int(norm[1:3], 16), int(norm[3:5], 16), int(norm[5:7], 16)


def rgb_to_hex(r: int, g: int, b: int) -> str:
    return f"#{max(0, min(255, int(r))):02x}{max(0, min(255, int(g))):02x}{max(0, min(255, int(b))):02x}"


def rgb_saturation(r: int, g: int, b: int) -> float:
    mx, mn = max(r, g, b), min(r, g, b)
    if mx == 0:
        return 0.0
    return (mx - mn) / mx


def color_distance(hex_a: str, hex_b: str) -> float:
    """加权 RGB 距离（近似人眼亮度敏感度）。"""
    r1, g1, b1 = hex_to_rgb(hex_a)
    r2, g2, b2 = hex_to_rgb(hex_b)
    rm = (r1 + r2) / 2.0
    dr, dg, db = r1 - r2, g1 - g2, b1 - b2
    return math.sqrt((2.0 + rm / 256.0) * dr * dr + 4.0 * dg * dg + (2.0 + (255.0 - rm) / 256.0) * db * db)


def nearest_color(target_hex: str, candidates: list[str]) -> str:
    if not candidates:
        return target_hex
    return min(candidates, key=lambda c: color_distance(target_hex, c))


def relative_luminance(hex_color: str) -> float:
    def _lin(ch: int) -> float:
        c = ch / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = hex_to_rgb(hex_color)
    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(color_a: str, color_b: str) -> float:
    la = relative_luminance(color_a)
    lb = relative_luminance(color_b)
    hi, lo = max(la, lb), min(la, lb)
    return round((hi + 0.05) / (lo + 0.05), 2)


def is_rainbow_like_name(name: str) -> bool:
    low = name.strip().lower()
    return any(tok in low for tok in FORBIDDEN_COLORMAPS)


def build_series_color_remap(source_colors: list[str], palette: dict[str, str]) -> dict[str, str]:
    """构建跨系列图确定性颜色映射表，将同一原始颜色在所有图稿中稳定映射到同一锁定角色色。"""
    approved = extract_palette_from_hex_map(palette)
    bg = normalize_color(palette.get("background")) or "#ffffff"
    surface = normalize_color(palette.get("surface")) or "#f8fafc"
    border = normalize_color(palette.get("border")) or "#cbd5e1"
    neutral = normalize_color(palette.get("neutral")) or "#64748b"
    edge = normalize_color(palette.get("edge")) or "#334155"
    text_primary = normalize_color(palette.get("text_primary")) or "#0f172a"

    chromatic_roles = [
        normalize_color(palette.get(r))
        for r in ("primary", "secondary", "accent", "highlight", "alert")
    ]
    chromatic_pool = [c for c in dict.fromkeys(chromatic_roles) if c]

    remap: dict[str, str] = {}
    for raw in sorted(set(source_colors)):
        norm = normalize_color(raw)
        if not norm:
            continue
        if norm in approved:
            remap[norm] = norm
            continue
        r, g, b = hex_to_rgb(norm)
        lum = relative_luminance(norm)
        sat = rgb_saturation(r, g, b)

        if sat < 0.14:
            if lum >= 0.90:
                remap[norm] = bg
            elif lum >= 0.72:
                remap[norm] = surface
            elif lum >= 0.45:
                remap[norm] = border
            elif lum >= 0.18:
                remap[norm] = neutral
            elif lum >= 0.06:
                remap[norm] = edge
            else:
                remap[norm] = text_primary
        elif chromatic_pool:
            remap[norm] = nearest_color(norm, chromatic_pool)
        else:
            remap[norm] = nearest_color(norm, sorted(approved))
    return remap


def compute_rules_sha256(style_cfg: dict[str, Any]) -> str:
    core = {k: style_cfg.get(k) for k in LOCKED_STYLE_KEYS}
    return canonical_hash(core)


def validate_style_core(style_cfg: dict[str, Any]) -> list[str]:
    """校验样式规范核心合法性与可读性底线。"""
    errors: list[str] = []
    palette = style_cfg.get("palette")
    if not isinstance(palette, dict) or not palette:
        errors.append("palette 必须为非空对象")
        palette = {}

    palette_name = str(style_cfg.get("palette_name", ""))
    if palette_name and is_rainbow_like_name(palette_name):
        errors.append(f"禁用彩虹色板: {palette_name}")

    for role, val in palette.items():
        if not isinstance(val, str) or normalize_color(val) is None:
            errors.append(f"palette.{role} 不是有效 hex/rgb 颜色: {val!r}")

    if "text_primary" in palette and "background" in palette:
        try:
            cr = contrast_ratio(palette["text_primary"], palette["background"])
            if cr < 4.5:
                errors.append(f"主文本与背景对比度不足 ({cr} < 4.5)")
        except ValueError:
            pass

    typo = style_cfg.get("typography", {})
    if not isinstance(typo, dict):
        errors.append("typography 必须为对象")
    else:
        if not str(typo.get("font_stack", "")).strip():
            errors.append("typography.font_stack 不能为空")
        min_fs = typo.get("min_font_size", 0)
        if not isinstance(min_fs, (int, float)) or min_fs < 7:
            errors.append(f"typography.min_font_size 过小或非法: {min_fs!r}")
        for k, sz in (typo.get("font_sizes") or {}).items():
            if not isinstance(sz, (int, float)) or sz < min_fs:
                errors.append(f"typography.font_sizes.{k}={sz} 小于 min_font_size={min_fs}")

    strokes = style_cfg.get("strokes", {})
    if not isinstance(strokes, dict) or not strokes:
        errors.append("strokes 必须为非空对象")
    else:
        for k, w in strokes.items():
            if not isinstance(w, (int, float)) or w <= 0:
                errors.append(f"strokes.{k} 必须为正数: {w!r}")

    canvas = style_cfg.get("canvas_rules", {})
    if isinstance(canvas, dict):
        if canvas.get("margin", 0) < 16:
            errors.append("canvas_rules.margin 不应小于 16")
        if canvas.get("grid_unit", 0) <= 0:
            errors.append("canvas_rules.grid_unit 必须大于 0")
    else:
        errors.append("canvas_rules 必须为对象")

    return errors


def infer_orientation(width: float | None, height: float | None) -> str:
    if not width or not height or width <= 0 or height <= 0:
        return "unknown"
    ratio = width / height
    if ratio > 1.08:
        return "landscape"
    if ratio < 0.92:
        return "portrait"
    return "square"


def inspect_png_header(path: Path) -> dict[str, Any]:
    """纯标准库解析 PNG IHDR 与 pHYs 元数据，不依赖 Pillow。"""
    data = path.read_bytes()
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"不是有效 PNG 文件: {path.name}")
    ihdr_len = struct.unpack(">I", data[8:12])[0]
    if data[12:16] != b"IHDR" or ihdr_len < 13:
        raise ValueError(f"PNG IHDR 块损坏: {path.name}")
    width, height, bit_depth, color_type = struct.unpack(">IIBB", data[16:26])
    dpi_x: float | None = None
    dpi_y: float | None = None

    pos = 8
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        chunk_start = pos + 8
        chunk_end = chunk_start + length
        if chunk_end + 4 > len(data):
            break
        if ctype == b"pHYs" and length == 9:
            ppu_x, ppu_y, unit = struct.unpack(">IIB", data[chunk_start:chunk_end])
            if unit == 1:
                dpi_x = round(ppu_x * 0.0254, 1)
                dpi_y = round(ppu_y * 0.0254, 1)
            break
        if ctype == b"IEND":
            break
        pos = chunk_end + 4

    return {
        "format": "png",
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "color_type": color_type,
        "dpi_x": dpi_x,
        "dpi_y": dpi_y,
        "orientation": infer_orientation(width, height),
        "aspect_ratio": round(width / height, 4) if height else None,
        "size_bytes": len(data),
    }


def _parse_style_attr(style_str: str | None) -> dict[str, str]:
    result: dict[str, str] = {}
    if not style_str:
        return result
    for part in style_str.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            result[k.strip().lower()] = v.strip()
    return result


def _parse_float(val: str | None) -> float | None:
    if val is None:
        return None
    m = NUM_RE.search(str(val))
    return float(m.group(0)) if m else None


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[1] if "}" in tag else tag


def _has_svg_primitive(elem: ET.Element) -> bool:
    for sub in elem.iter():
        if _strip_ns(sub.tag) in SHAPE_TAGS:
            return True
    return False


def parse_svg_metrics(path: Path) -> dict[str, Any]:
    """解析 SVG 几何、配色、字体、描边、圆角、节点、连线、真实嵌入素材及文本标签。"""
    text, enc_meta = read_text_safe(path)
    root = ET.fromstring(text)

    width = _parse_float(root.attrib.get("width"))
    height = _parse_float(root.attrib.get("height"))
    vb_raw = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    viewbox = None
    if vb_raw:
        nums = [float(x) for x in NUM_RE.findall(vb_raw)]
        if len(nums) == 4:
            viewbox = nums
            width = width or nums[2]
            height = height or nums[3]

    colors: set[str] = set()
    font_families: set[str] = set()
    font_sizes: set[float] = set()
    stroke_widths: set[float] = set()
    corner_radii: set[float] = set()
    marker_ids: list[str] = []
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    assets_used: dict[str, int] = {}
    embedded_assets: dict[str, dict[str, int]] = {}
    texts: list[str] = []
    shape_count = 0
    content_shape_count = 0

    def _walk(elem: ET.Element, inherited_asset_id: str, inside_non_content: bool) -> None:
        nonlocal shape_count, content_shape_count
        tag = _strip_ns(elem.tag)
        attrib = elem.attrib
        inline = _parse_style_attr(attrib.get("style"))
        is_non_content = (
            inside_non_content
            or attrib.get("data-forge-added") == "true"
            or bool(attrib.get("data-asset-embedded"))
            or tag in ("defs", "marker")
        )

        if tag in SHAPE_TAGS:
            shape_count += 1
            if not is_non_content:
                content_shape_count += 1
        if tag == "marker" and attrib.get("id"):
            marker_ids.append(attrib["id"])

        for attr_name in ("fill", "stroke", "stop-color"):
            cval = inline.get(attr_name) or attrib.get(attr_name)
            norm = normalize_color(cval)
            if norm:
                colors.add(norm)

        ff = inline.get("font-family") or attrib.get("font-family")
        if ff:
            font_families.add(" ".join(ff.replace("'", "").replace('"', "").split()))

        fs = _parse_float(inline.get("font-size") or attrib.get("font-size"))
        if fs is not None:
            font_sizes.add(round(fs, 2))

        sw = _parse_float(inline.get("stroke-width") or attrib.get("stroke-width"))
        if sw is not None and sw > 0:
            stroke_widths.add(round(sw, 2))

        if tag == "rect":
            rx = _parse_float(attrib.get("rx"))
            if rx is not None and rx > 0:
                corner_radii.add(round(rx, 2))

        if tag == "text":
            joined = "".join(elem.itertext()).strip()
            if joined:
                texts.append(" ".join(joined.split()))

        elem_asset_id = attrib.get("data-asset-id", "")
        embed_kind = attrib.get("data-asset-embedded", "")
        if embed_kind and (elem_asset_id or inherited_asset_id):
            target_aid = elem_asset_id or inherited_asset_id
            bucket = embedded_assets.setdefault(target_aid, {"svg": 0, "raster_data_uri": 0, "fallback": 0, "empty": 0})
            if embed_kind == "svg":
                if _has_svg_primitive(elem):
                    bucket["svg"] += 1
                else:
                    bucket["empty"] += 1
            elif embed_kind == "raster_data_uri":
                href = attrib.get("href") or attrib.get("{http://www.w3.org/1999/xlink}href") or ""
                if href.startswith("data:image/"):
                    bucket["raster_data_uri"] += 1
                else:
                    bucket["empty"] += 1
            elif embed_kind.startswith("fallback"):
                bucket["fallback"] += 1
            else:
                bucket["empty"] += 1

        node_id = attrib.get("data-node-id")
        next_asset_id = inherited_asset_id
        if node_id:
            if elem_asset_id:
                assets_used[elem_asset_id] = assets_used.get(elem_asset_id, 0) + 1
                next_asset_id = elem_asset_id
            nodes.append(
                {
                    "id": node_id,
                    "asset_id": elem_asset_id,
                    "label": attrib.get("data-label", ""),
                    "unit": attrib.get("data-unit", ""),
                }
            )
        elif elem_asset_id and not embed_kind and elem_asset_id != inherited_asset_id:
            assets_used[elem_asset_id] = assets_used.get(elem_asset_id, 0) + 1
            next_asset_id = elem_asset_id

        edge_id = attrib.get("data-edge-id")
        if edge_id:
            edges.append(
                {
                    "id": edge_id,
                    "from": attrib.get("data-from", ""),
                    "to": attrib.get("data-to", ""),
                    "label": attrib.get("data-label", ""),
                }
            )

        for child in elem:
            _walk(child, next_asset_id, is_non_content)

    _walk(root, "", False)

    declared_orient = root.attrib.get("data-orientation")
    orientation = declared_orient or infer_orientation(width, height)

    return {
        "format": "svg",
        "encoding": enc_meta["encoding"],
        "width": width,
        "height": height,
        "viewBox": viewbox,
        "orientation": orientation,
        "data_figure_id": root.attrib.get("data-figure-id"),
        "data_rules_sha256": root.attrib.get("data-rules-sha256"),
        "data_operation_mode": root.attrib.get("data-operation-mode"),
        "data_rewrite_mode": root.attrib.get("data-rewrite-mode"),
        "data_source_svg": root.attrib.get("data-source-svg"),
        "shape_count": shape_count,
        "content_shape_count": content_shape_count,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes,
        "edges": edges,
        "assets_used": assets_used,
        "embedded_assets": embedded_assets,
        "colors": sorted(colors),
        "font_families": sorted(font_families),
        "font_sizes": sorted(font_sizes),
        "stroke_widths": sorted(stroke_widths),
        "corner_radii": sorted(corner_radii),
        "marker_ids": sorted(set(marker_ids)),
        "texts": texts,
    }


def _default_for_hint(hint: Any) -> Any:
    if isinstance(hint, list):
        return []
    if isinstance(hint, dict):
        if hint.get("type") == "array":
            return []
        if hint.get("type") == "object":
            return {}
        if hint.get("type") == "boolean":
            return False
        if hint.get("type") in ("integer", "number"):
            return None
        if hint.get("type") == "string":
            return ""
        return {}
    if isinstance(hint, bool):
        return False
    if isinstance(hint, str):
        low = hint.lower()
        if low in ("list", "array", "paths"):
            return []
        if low in ("dict", "object", "map"):
            return {}
        if low in ("bool", "boolean"):
            return False
        return ""
    return None


def extract_output_contract_keys(case_data: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """解析 case.json 的 output_contract，返回 (默认骨架, 必填字段列表, 必填文件列表)。"""
    contract = case_data.get("output_contract")
    defaults: dict[str, Any] = {}
    required_fields: list[str] = []
    required_files: list[str] = []

    if isinstance(contract, list):
        for item in contract:
            if isinstance(item, str):
                defaults[item] = None
                required_fields.append(item)
    elif isinstance(contract, dict):
        meta_keys = {
            "required_fields",
            "required",
            "required_files",
            "files",
            "artifacts",
            "outputs",
            "fields",
            "properties",
            "description",
            "notes",
            "version",
        }
        for k, v in contract.items():
            if k in ("required_fields", "required") and isinstance(v, list):
                for name in v:
                    if isinstance(name, str):
                        required_fields.append(name)
                        defaults.setdefault(name, None)
            elif k == "required_files" and isinstance(v, list):
                for f in v:
                    if isinstance(f, str):
                        required_files.append(f)
                defaults[k] = list(required_files)
            elif k in ("files", "artifacts", "outputs") and isinstance(v, list):
                defaults[k] = list(v)
                required_fields.append(k)
                for f in v:
                    if isinstance(f, str) and ("/" in f or "." in Path(f).name):
                        required_files.append(f)
            elif k in ("fields", "properties") and isinstance(v, dict):
                for fname, fdesc in v.items():
                    required_fields.append(fname)
                    defaults.setdefault(fname, _default_for_hint(fdesc))
            elif k not in meta_keys:
                required_fields.append(k)
                defaults.setdefault(k, _default_for_hint(v))

    uniq_fields = list(dict.fromkeys(required_fields))
    uniq_files = list(dict.fromkeys(required_files))
    return defaults, uniq_fields, uniq_files


def infer_contract_paths(case_data: dict[str, Any]) -> dict[str, str]:
    """从 output_contract.required_files 推断自定义目录/文件路径（未指定时回退默认约定）。"""
    _, _, req_files = extract_output_contract_keys(case_data)
    paths = {
        "style_config": "style_config.json",
        "asset_mapping": "asset_mapping.json",
        "prompts_json": "prompts_pack.json",
        "prompts_md": "prompts_pack.md",
        "verification_report": "verification_report.json",
        "style_audit_json": "style_audit.json",
        "style_audit_md": "style_audit.md",
        "raster_audit": "raster_audit.json",
        "render_manifest": "render_manifest.json",
        "contact_sheet": "series_contact_sheet.png",
        "palette_swatch": "palette_swatch.png",
        "figures_dir": "figures",
    }
    fig_parents: list[str] = []
    for rf in req_files:
        norm = Path(rf).as_posix().lstrip("./")
        name_low = Path(norm).name.lower()
        if "style_config" in name_low and name_low.endswith(".json"):
            paths["style_config"] = norm
        elif "asset_mapping" in name_low and name_low.endswith(".json"):
            paths["asset_mapping"] = norm
        elif "prompt" in name_low and name_low.endswith(".json"):
            paths["prompts_json"] = norm
        elif "prompt" in name_low and name_low.endswith(".md"):
            paths["prompts_md"] = norm
        elif "verification" in name_low and name_low.endswith(".json"):
            paths["verification_report"] = norm
        elif "style_audit" in name_low and name_low.endswith(".json"):
            paths["style_audit_json"] = norm
        elif "style_audit" in name_low and name_low.endswith(".md"):
            paths["style_audit_md"] = norm
        elif "raster_audit" in name_low and name_low.endswith(".json"):
            paths["raster_audit"] = norm
        elif "render_manifest" in name_low and name_low.endswith(".json"):
            paths["render_manifest"] = norm
        elif "contact_sheet" in name_low and name_low.endswith(".png"):
            paths["contact_sheet"] = norm
        elif "palette_swatch" in name_low and name_low.endswith(".png"):
            paths["palette_swatch"] = norm
        elif name_low.endswith(".svg"):
            parent = Path(norm).parent.as_posix()
            if parent and parent != ".":
                fig_parents.append(parent)
    if fig_parents:
        # 取最常见的 SVG 输出目录
        paths["figures_dir"] = max(set(fig_parents), key=fig_parents.count)
    return paths


def init_result_contract(
    case_data: dict[str, Any],
    status: str = "partial",
    summary: str = "已完成输入探查，尚未完成最终生成与独立核验。",
    uncertainty: list[str] | None = None,
) -> dict[str, Any]:
    """初始化保留原 case_id 和全部 output_contract 键的诚实 result.json。"""
    case_id = case_data.get("case_id") or case_data.get("id") or "unknown-case"
    defaults, req_fields, req_files = extract_output_contract_keys(case_data)
    result: dict[str, Any] = dict(defaults)
    result.update(
        {
            "case_id": case_id,
            "status": status,
            "summary": summary,
            "generated_at": utc_now_iso(),
            "output_contract_fields": req_fields,
            "required_files": req_files,
            "figures": result.get("figures") if isinstance(result.get("figures"), list) else [],
            "generated_files": result.get("generated_files") if isinstance(result.get("generated_files"), list) else [],
            "uncertainty": list(uncertainty or []),
            "degradations": result.get("degradations") if isinstance(result.get("degradations"), list) else [],
            "sources": result.get("sources") if isinstance(result.get("sources"), list) else [],
        }
    )
    for k, val in defaults.items():
        if k not in result:
            result[k] = val
    return result


def detect_renderers() -> dict[str, Any]:
    """探测当前运行环境可用的渲染与像素采样后端。"""
    return {
        "python_pil": importlib.util.find_spec("PIL") is not None,
        "python_cairosvg": importlib.util.find_spec("cairosvg") is not None,
        "python_matplotlib": importlib.util.find_spec("matplotlib") is not None,
        "cli_rsvg_convert": shutil.which("rsvg-convert") is not None,
        "cli_inkscape": shutil.which("inkscape") is not None,
    }


def extract_palette_from_hex_map(palette: dict[str, str]) -> set[str]:
    out: set[str] = set()
    for val in palette.values():
        norm = normalize_color(val)
        if norm:
            out.add(norm)
    return out


def find_cjk_font_path() -> str | None:
    """探测系统可用中英文无衬线字体路径，避免 PIL/matplotlib 中文渲染成方框。"""
    candidates = [
        # Windows
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/msyhbd.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
        "C:/Windows/Fonts/Deng.ttf",
        # Linux
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "/usr/share/fonts/truetype/droid/DroidSansFallbackFull.ttf",
        # macOS
        "/System/Library/Fonts/PingFang.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
        # Fallback Latin
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for p in candidates:
        if Path(p).is_file():
            return p
    return None
