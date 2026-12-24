#!/usr/bin/env python3
"""系列图素材与风格统一公共工具库（纯 Python 3 标准库）。"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import shutil
import struct
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".gif"}
VECTOR_EXTENSIONS = {".svg"}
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
}

HEX_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
RGB_RE = re.compile(r"^rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)$", re.IGNORECASE)
NUM_RE = re.compile(r"-?\d+(?:\.\d+)?")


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


def parse_svg_metrics(path: Path) -> dict[str, Any]:
    """解析 SVG 几何、配色、字体、描边、圆角、节点、连线、素材引用及文本标签。"""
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
    texts: list[str] = []
    shape_count = 0

    for elem in root.iter():
        tag = _strip_ns(elem.tag)
        attrib = elem.attrib
        inline = _parse_style_attr(attrib.get("style"))

        if tag in ("rect", "circle", "ellipse", "polygon", "polyline", "path", "line"):
            shape_count += 1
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
            if rx is not None:
                corner_radii.add(round(rx, 2))

        if tag == "text":
            joined = "".join(elem.itertext()).strip()
            if joined:
                texts.append(" ".join(joined.split()))

        node_id = attrib.get("data-node-id")
        if node_id:
            asset_id = attrib.get("data-asset-id", "")
            label = attrib.get("data-label", "")
            unit = attrib.get("data-unit", "")
            if asset_id:
                assets_used[asset_id] = assets_used.get(asset_id, 0) + 1
            nodes.append(
                {
                    "id": node_id,
                    "asset_id": asset_id,
                    "label": label,
                    "unit": unit,
                }
            )
        elif attrib.get("data-asset-id"):
            aid = attrib["data-asset-id"]
            assets_used[aid] = assets_used.get(aid, 0) + 1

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
        "shape_count": shape_count,
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes,
        "edges": edges,
        "assets_used": assets_used,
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
        meta_keys = {"required_fields", "required", "required_files", "fields", "properties", "description", "notes", "version"}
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
            elif k in ("fields", "properties") and isinstance(v, dict):
                for fname, fdesc in v.items():
                    required_fields.append(fname)
                    defaults.setdefault(fname, _default_for_hint(fdesc))
            elif k not in meta_keys:
                required_fields.append(k)
                defaults.setdefault(k, _default_for_hint(v))
            else:
                if k == "description" or k == "notes":
                    continue
                if k == "version":
                    continue

    # 去重保序
    seen: set[str] = set()
    uniq_fields = []
    for k in required_fields:
        if k not in seen:
            seen.add(k)
            uniq_fields.append(k)
    return defaults, uniq_fields, required_files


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
    # 确保全部 contract 键均存在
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
