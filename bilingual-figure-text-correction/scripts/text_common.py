#!/usr/bin/env python3
"""公共文本/编码/Unicode/科学 token/只读哈希与 result.json 辅助工具（纯标准库）。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import struct
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ---------- 文件编码与读写 ----------

ENCODINGS_TRY = ("utf-8-sig", "utf-8", "utf-16", "utf-16-le", "utf-16-be", "gb18030")

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".bmp", ".gif", ".svg"}
RASTER_EXTS = IMAGE_EXTS - {".svg"}
TABLE_EXTS = {".json", ".csv", ".tsv"}


def read_text_auto(path: Path) -> Tuple[str, str, List[str]]:
    """自动探测 UTF-8/UTF-16/GB18030 读取文本，返回 (text, encoding, warnings)。"""
    raw = path.read_bytes()
    warnings: List[str] = []
    if not raw:
        return "", "utf-8", warnings

    # 优先依据 BOM 判定
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig", warnings
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16", warnings

    # 无 BOM 的 UTF-16 启发式检测
    if len(raw) >= 4 and len(raw) % 2 == 0:
        null_even = sum(1 for i in range(0, min(len(raw), 200), 2) if raw[i] == 0)
        null_odd = sum(1 for i in range(1, min(len(raw), 200), 2) if raw[i] == 0)
        sample_pairs = min(len(raw), 200) // 2
        if sample_pairs > 0:
            if null_odd > sample_pairs * 0.4 and null_even < sample_pairs * 0.1:
                try:
                    return raw.decode("utf-16-le"), "utf-16-le", warnings
                except UnicodeDecodeError:
                    pass
            if null_even > sample_pairs * 0.4 and null_odd < sample_pairs * 0.1:
                try:
                    return raw.decode("utf-16-be"), "utf-16-be", warnings
                except UnicodeDecodeError:
                    pass

    for enc in ("utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            if "\ufffd" in text:
                warnings.append(f"decoded_with_replacement_char:{enc}")
            return text, enc, warnings
        except UnicodeDecodeError:
            continue

    text = raw.decode("utf-8", errors="replace")
    warnings.append("fallback_utf8_replace")
    return text, "utf-8(replace)", warnings


def read_json_auto(path: Path) -> Tuple[Any, str, List[str]]:
    text, enc, warns = read_text_auto(path)
    return json.loads(text), enc, warns


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding=encoding, newline="\n")
    os.replace(tmp, path)


def atomic_write_json(path: Path, data: Any) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text, encoding="utf-8")


# ---------- 只读 SHA-256 输入指纹 ----------


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot_input_hashes(input_dir: Path) -> Dict[str, Any]:
    """对输入目录执行只读 SHA-256 快照（按相对 POSIX 路径排序）。"""
    files: List[Dict[str, Any]] = []
    if input_dir.is_dir():
        for p in sorted(input_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(input_dir).as_posix()
                files.append(
                    {
                        "rel_path": rel,
                        "size_bytes": p.stat().st_size,
                        "sha256": sha256_file(p),
                    }
                )
    return {
        "input_dir_name": input_dir.name,
        "file_count": len(files),
        "files": files,
    }


def verify_input_hashes(input_dir: Path, manifest: Dict[str, Any]) -> Dict[str, Any]:
    """对比当前输入目录与快照清单，拦截任何新增/删除/篡改。"""
    expected = {item["rel_path"]: item["sha256"] for item in manifest.get("files", [])}
    current_snap = snapshot_input_hashes(input_dir)
    actual = {item["rel_path"]: item["sha256"] for item in current_snap["files"]}

    modified = [k for k in sorted(expected) if k in actual and expected[k] != actual[k]]
    missing = [k for k in sorted(expected) if k not in actual]
    added = [k for k in sorted(actual) if k not in expected]
    ok = not (modified or missing or added)
    return {
        "ok": ok,
        "checked_files": len(expected),
        "modified": modified,
        "missing": missing,
        "added": added,
    }


# ---------- 纯标准库图像元数据探测 ----------


def _parse_svg_length(val: Optional[str]) -> Optional[float]:
    if not val:
        return None
    m = re.match(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(px|pt|mm|cm|in|em|%)?\s*$", str(val))
    if not m:
        return None
    num = float(m.group(1))
    unit = m.group(2) or "px"
    scale = {"px": 1.0, "pt": 96.0 / 72.0, "mm": 96.0 / 25.4, "cm": 96.0 / 2.54, "in": 96.0}
    if unit in scale:
        return num * scale[unit]
    return num


def read_image_info(path: Path) -> Dict[str, Any]:
    """纯标准库读取 PNG/JPEG/GIF/BMP/SVG 尺寸与格式信息。"""
    ext = path.suffix.lower()
    info: Dict[str, Any] = {
        "path": path.name,
        "ext": ext,
        "size_bytes": path.stat().st_size,
        "width": None,
        "height": None,
        "unit": "px",
        "kind": "svg" if ext == ".svg" else "raster",
    }
    try:
        if ext == ".svg":
            txt, enc, _ = read_text_auto(path)
            info["encoding"] = enc
            root = ET.fromstring(txt)
            vb = root.attrib.get("viewBox") or root.attrib.get("viewbox")
            if vb:
                parts = re.split(r"[,\s]+", vb.strip())
                if len(parts) == 4:
                    info["viewBox"] = [float(x) for x in parts]
                    info["width"] = float(parts[2])
                    info["height"] = float(parts[3])
                    info["unit"] = "svg_user"
            if info["width"] is None:
                info["width"] = _parse_svg_length(root.attrib.get("width"))
            if info["height"] is None:
                info["height"] = _parse_svg_length(root.attrib.get("height"))
            return info

        data = path.read_bytes()
        if ext == ".png" and len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", data[16:24])
            info["width"], info["height"] = int(w), int(h)
            info["bit_depth"] = data[24] if len(data) > 24 else None
        elif ext == ".gif" and len(data) >= 10 and data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
            info["width"], info["height"] = int(w), int(h)
        elif ext == ".bmp" and len(data) >= 26 and data[:2] == b"BM":
            w, h = struct.unpack("<ii", data[18:26])
            info["width"], info["height"] = abs(int(w)), abs(int(h))
        elif ext in (".jpg", ".jpeg") and data[:2] == b"\xff\xd8":
            i = 2
            while i < len(data) - 9:
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                i += 2
                if marker in (0xD8, 0xD9):
                    continue
                if i + 2 > len(data):
                    break
                seg_len = struct.unpack(">H", data[i : i + 2])[0]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    if i + 7 <= len(data):
                        h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                        info["width"], info["height"] = int(w), int(h)
                    break
                i += seg_len
        elif ext == ".webp" and len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            chunk = data[12:16]
            if chunk == b"VP8X" and len(data) >= 30:
                w = 1 + int.from_bytes(data[24:27], "little")
                h = 1 + int.from_bytes(data[27:30], "little")
                info["width"], info["height"] = w, h
            elif chunk == b"VP8L" and len(data) >= 25:
                bits = int.from_bytes(data[21:25], "little")
                info["width"] = (bits & 0x3FFF) + 1
                info["height"] = ((bits >> 14) & 0x3FFF) + 1
            elif chunk == b"VP8 " and len(data) >= 30:
                w, h = struct.unpack("<HH", data[26:30])
                info["width"] = w & 0x3FFF
                info["height"] = h & 0x3FFF
    except Exception as exc:
        info["metadata_warning"] = str(exc)
    return info


# ---------- Unicode / 隐形字符 / 混淆字符检测 ----------

INVISIBLE_CHARS = {
    "\u200b": "ZWSP",
    "\u200c": "ZWNJ",
    "\u200d": "ZWJ",
    "\u2060": "WORD_JOINER",
    "\ufeff": "BOM_FEFF",
    "\u00ad": "SOFT_HYPHEN",
    "\u202a": "LRE",
    "\u202b": "RLE",
    "\u202c": "PDF",
    "\u202d": "LRO",
    "\u202e": "RLO",
}

SUP_MAP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ", "0123456789+-=()ni")
SUB_MAP = str.maketrans("₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎", "0123456789+-=()")

# 常见拉丁/希腊/西里尔易混淆字母（仅报告风险，不静默替换）
GREEK_HOMOGLYPHS = {
    "\u0391": "A",
    "\u0392": "B",
    "\u0395": "E",
    "\u0396": "Z",
    "\u0397": "H",
    "\u0399": "I",
    "\u039a": "K",
    "\u039c": "M",
    "\u039d": "N",
    "\u039f": "O",
    "\u03a1": "P",
    "\u03a4": "T",
    "\u03a5": "Y",
    "\u03a7": "X",
}

MICRO_CHARS = ("\u00b5", "\u03bc")  # µ (MICRO SIGN), μ (GREEK SMALL LETTER MU)

GREEK_ALL = set("αβγδεζηθικλμµνξοπρστυφχψωΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ")


def normalize_nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


def strip_markup_tags(text: str) -> str:
    """将 <sup>/<sub> 标签转成规范标记 ^{...}/_{...} 以便语义检查，其他标签剥离。"""
    s = re.sub(r"<\s*sup\s*>(.*?)<\s*/\s*sup\s*>", r"^{\1}", text, flags=re.I | re.S)
    s = re.sub(r"<\s*sub\s*>(.*?)<\s*/\s*sub\s*>", r"_{\1}", s, flags=re.I | re.S)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return s


def collapse_ws(text: str) -> str:
    """仅折叠换行与连续空白（保留 NBSP/thin space 转普通空格），用于逐字比对。"""
    s = text.replace("\r\n", "\n").replace("\r", "\n")
    s = s.replace("\u00a0", " ").replace("\u2009", " ").replace("\u202f", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def detect_invisible_chars(text: str) -> List[Dict[str, Any]]:
    hits: List[Dict[str, Any]] = []
    for idx, ch in enumerate(text):
        if ch in INVISIBLE_CHARS:
            hits.append({"index": idx, "codepoint": f"U+{ord(ch):04X}", "name": INVISIBLE_CHARS[ch]})
        elif ch == "\u00a0":
            hits.append({"index": idx, "codepoint": "U+00A0", "name": "NBSP"})
    return hits


def detect_confusables(text: str) -> List[Dict[str, str]]:
    """检测科研标签中常见的符号/单位/全半角混淆风险（只报告不自动篡改）。"""
    issues: List[Dict[str, str]] = []
    if re.search(r"(?<![A-Za-z])u(M|m|g|L|l|s|mol|mL)\b", text):
        issues.append({"code": "ASCII_U_FOR_MICRO", "detail": "检测到 ASCII 'u' 作微单位前缀，建议使用 'µ'/'μ'"})
    if re.search(r"\+/-", text):
        issues.append({"code": "ASCII_PLUS_MINUS", "detail": "检测到 '+/-'，科研规范建议使用 '±' (U+00B1)"})
    if re.search(r"(?:^|[\s(=<>±,;\[])-\d", text):
        issues.append({"code": "ASCII_HYPHEN_MINUS", "detail": "检测到 ASCII 连字符 '-' 充当负号，建议使用 '−' (U+2212)"})
    if re.search(r"(?<![A-Za-z°])(?:degC|deg\s*C|oC)\b", text):
        issues.append({"code": "NONSTD_CELSIUS", "detail": "检测到非标准摄氏度写法，建议使用 '°C'"})
    if re.search(r"\d\s*[xX]\s*10(?:\^|⁻|−|-)\d", text):
        issues.append({"code": "ASCII_X_MULTIPLY", "detail": "科学计数法建议使用 '×' (U+00D7)"})
    if re.search(r"[\u00a0]|\u3000", text):
        issues.append({"code": "SPECIAL_SPACE", "detail": "包含不换行空格或全角空格，排版时注意宽度一致"})
    if re.search(r"[\uff01-\uff5e]", text):
        issues.append({"code": "FULLWIDTH_ASCII", "detail": "包含全角 ASCII 字符/括号/数字，请确认符合目标语言规范"})
    if re.search(r"[A-Za-z]\^\{?-?[0-9]+\}?|\^2|\^3", text):
        issues.append({"code": "CARET_SUPERSCRIPT", "detail": "检测到 '^' 上标写法，可核查是否应渲染为 Unicode 上标或 <sup>"})
    if re.search(r"\b(?:CO2|H2O|CH4|NO2|SO2|O2|N2|NH3)\b", text):
        issues.append({"code": "UNSUBSCRIPTED_FORMULA", "detail": "化学式未见下标格式，请核查是否应使用 CO₂/H₂O 等下标"})
    if re.search(r"(?<!\d)\.\d", text):
        issues.append({"code": "MISSING_LEADING_ZERO", "detail": "小数点前缺少前导 0"})
    for ch, lat in GREEK_HOMOGLYPHS.items():
        if ch in text and re.search(r"[A-Za-z]", text):
            issues.append(
                {
                    "code": "GREEK_LATIN_HOMOGLYPH",
                    "detail": f"检测到易混淆大写希腊字母 U+{ord(ch):04X}（形似拉丁 '{lat}'）",
                }
            )
            break
    # 微符号编码提示（仅风格提示，语义等价）
    if "\u00b5" in text and "\u03bc" in text:
        issues.append({"code": "MIXED_MICRO_CODEPOINTS", "detail": "同一文本混用 U+00B5 (µ) 与 U+03BC (μ)"})
    return issues


# ---------- 语言检测 ----------

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")


def has_cjk(text: str) -> bool:
    return bool(CJK_RE.search(text or ""))


def count_cjk(text: str) -> int:
    return len(CJK_RE.findall(text or ""))


def count_latin_alpha(text: str) -> int:
    return len(re.findall(r"[A-Za-z]", text or ""))


# 常见允许在纯中文科研标签中出现的英文单位/符号/缩写
ALLOWED_EN_IN_ZH = {
    "pH", "SD", "SE", "SEM", "CI", "IQR", "FDR", "BH", "ANOVA", "OLS", "DNA", "RNA", "PCR",
    "mRNA", "ATP", "ADP", "NAD", "NADH", "CO", "H", "O", "N", "Ca", "Mg", "Fe", "Na", "K", "Cl",
    "Zn", "Cu", "SO", "NO", "NH", "CH", "UV", "IR", "NMR", "MS", "LC", "GC", "HPLC", "ELISA",
    "WT", "KO", "OE", "CK", "Ctrl", "NC", "PC", "n", "p", "q", "r", "R", "F", "t", "z", "df",
    "IC", "EC", "LD", "MIC", "OD", "AUC", "ROC", "RMSE", "MAE", "CV", "PBS", "DMSO", "BSA",
    "kg", "mg", "ug", "ng", "pg", "g", "mL", "uL", "nL", "L", "mm", "um", "nm", "pm", "cm", "m",
    "km", "mM", "uM", "nM", "pM", "fM", "M", "mol", "mmol", "umol", "nmol", "Hz", "kHz", "MHz",
    "GHz", "Pa", "kPa", "MPa", "GPa", "eV", "keV", "MeV", "Da", "kDa", "MDa", "bp", "kb", "Mb",
    "Gb", "rpm", "dB", "mV", "kV", "V", "mA", "uA", "A", "mW", "kW", "W", "mJ", "kJ", "MJ", "J",
    "cal", "kcal", "min", "sec", "ms", "us", "ns", "ps", "h", "hr", "hrs", "s", "d", "wk", "yr",
    "a", "u", "au", "AU", "K", "C", "wt", "vol", "w", "v", "dpi", "px", "pt", "pp", "ppm", "ppb",
    "ppt", "log", "ln", "exp", "vs", "ref", "id", "ID", "No", "Fig", "Eq", "Table",
}


def detect_text_language(text: str) -> str:
    """判定单段标签文本语言：en / zh / bilingual / neutral。"""
    clean = strip_markup_tags(text or "")
    cjk_n = count_cjk(clean)
    # 排除纯粹单字母符号和常见单位缩写后再看是否包含英文语义词
    latin_words = [w for w in LATIN_WORD_RE.findall(clean) if w not in ALLOWED_EN_IN_ZH]
    has_en_words = len(latin_words) > 0
    has_any_latin = count_latin_alpha(clean) > 0

    if cjk_n > 0 and has_en_words:
        return "bilingual"
    if cjk_n > 0:
        return "zh"
    if has_en_words or (has_any_latin and cjk_n == 0):
        # 只有纯数字/符号才算 neutral；纯化学式或单位记为 neutral 以便在任何语言版本中放行
        only_units_or_formulas = True
        for w in re.findall(r"[A-Za-z]+", clean):
            if w not in ALLOWED_EN_IN_ZH:
                only_units_or_formulas = False
                break
        return "neutral" if only_units_or_formulas and not has_en_words else "en"
    return "neutral"


def normalize_lang_code(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = str(raw).strip().lower()
    mapping = {
        "en": "en",
        "eng": "en",
        "english": "en",
        "en-us": "en",
        "en-gb": "en",
        "英文": "en",
        "纯英文": "en",
        "英语": "en",
        "仅英文": "en",
        "保持英文": "en",
        "zh": "zh",
        "cn": "zh",
        "zh-cn": "zh",
        "zh-hans": "zh",
        "chinese": "zh",
        "中文": "zh",
        "纯中文": "zh",
        "简体中文": "zh",
        "仅中文": "zh",
        "bilingual": "bilingual",
        "zh-en": "bilingual",
        "en-zh": "bilingual",
        "zh+en": "bilingual",
        "en+zh": "bilingual",
        "both": "bilingual",
        "双语": "bilingual",
        "中英双语": "bilingual",
        "英中双语": "bilingual",
        "中英文": "bilingual",
        "中英": "bilingual",
    }
    return mapping.get(s)


def detect_case_language(case_data: Dict[str, Any], task_text: str = "") -> Dict[str, Any]:
    """严格判定目标输出语言。绝不因 task.md 使用中文提问而擅自将英文图稿改为中文！"""
    warnings: List[str] = []
    candidates: List[Tuple[str, str]] = []

    for key in (
        "target_language",
        "output_language",
        "language_version",
        "target_lang",
        "output_lang",
        "lang_version",
        "language",
        "lang",
    ):
        val = case_data.get(key)
        if isinstance(val, str):
            norm = normalize_lang_code(val)
            if norm:
                candidates.append((f"case.{key}", norm))
        elif isinstance(val, dict):
            for sk in ("target", "output", "version", "code"):
                sv = normalize_lang_code(val.get(sk))
                if sv:
                    candidates.append((f"case.{key}.{sk}", sv))

    # 检查嵌套的 requirements / constraints / specs
    for section in ("requirements", "constraints", "layout_requirements", "specs", "metadata"):
        sec = case_data.get(section)
        if isinstance(sec, dict):
            for key in ("target_language", "output_language", "language_version", "language"):
                sv = normalize_lang_code(sec.get(key))
                if sv:
                    candidates.append((f"case.{section}.{key}", sv))

    if candidates:
        primary_source, primary_lang = candidates[0]
        distinct = sorted({lang for _, lang in candidates})
        if len(distinct) > 1:
            warnings.append(f"conflicting_language_fields:{candidates}")
        return {
            "target_language": primary_lang,
            "source": primary_source,
            "candidates": candidates,
            "warnings": warnings,
        }

    # 若 case.json 未显式声明，再从 task.md 中匹配“明确指令句式”，绝不按整篇提问语言猜测！
    directive_patterns = [
        ("bilingual", r"(?:输出|制作|改为|采用|生成|要求)(?:版本|为|成|：|:|\s)*(?:中英双语|英中双语|双语版|中英文双语)|\bbilingual\b|\bzh[-+/]en\b|\ben[-+/]zh\b"),
        ("en", r"(?:保持英文|仅英文|纯英文|输出英文|英文版(?:本)?|保留英文|不要(?:翻译|改)成中文|keep\s+(?:in\s+)?english|english\s+only|target\s+language\s*[:=]\s*en\b)"),
        ("zh", r"(?:仅中文|纯中文|输出中文|中文版(?:本)?|全部(?:改为|使用)中文|chinese\s+only|target\s+language\s*[:=]\s*zh\b)"),
    ]
    matched_dirs: List[str] = []
    for lang, pat in directive_patterns:
        if re.search(pat, task_text or "", flags=re.I):
            matched_dirs.append(lang)
    if len(matched_dirs) == 1:
        return {
            "target_language": matched_dirs[0],
            "source": "task_md_explicit_directive",
            "candidates": [("task_md_directive", matched_dirs[0])],
            "warnings": warnings,
        }
    if len(matched_dirs) > 1:
        warnings.append(f"ambiguous_task_md_language_directives:{matched_dirs}")

    # 如果标签本身全部明确指定了同一种语言或双语字段，仅作为弱提示并记录 warning
    warnings.append("target_language_unspecified_in_case_json_and_task_md")
    return {
        "target_language": "unspecified",
        "source": "none",
        "candidates": [],
        "warnings": warnings,
    }


# ---------- 科学 Token 提取与硬校验 ----------

# 按长度降序排列的常见 SI 及科研单位
UNIT_CORE = (
    r"kg·m⁻³|kg\s*m⁻³|kg/m³|kg/m3|g·cm⁻³|g\s*cm⁻³|g/cm³|g/cm3|"
    r"mol·L⁻¹|mol\s*L⁻¹|mol/L|mmol/L|µmol/L|μmol/L|nmol/L|"
    r"mg·mL⁻¹|mg/mL|µg/mL|μg/mL|ng/mL|mg/L|µg/L|μg/L|g/L|"
    r"m·s⁻¹|m\s*s⁻¹|m/s|km/h|cm/s|mm/s|s⁻¹|"
    r"W·m⁻²|W\s*m⁻²|W/m²|W/m2|"
    r"°C|°F|℃|"
    r"a\.u\.|arb\.\s*units?|"
    r"wt%|vol%|w/v|v/v|"
    r"µM|μM|mM|nM|pM|fM|M|"
    r"µmol|μmol|mmol|nmol|pmol|mol|"
    r"µL|μL|mL|nL|pL|dL|L|"
    r"µg|μg|mg|kg|ng|pg|g|"
    r"µm|μm|nm|pm|mm|cm|km|m|"
    r"kHz|MHz|GHz|Hz|"
    r"kPa|MPa|GPa|hPa|Pa|"
    r"keV|MeV|GeV|eV|"
    r"kDa|MDa|Da|"
    r"kV|mV|V|µA|μA|mA|kA|A|"
    r"kW|mW|MW|GW|W|kJ|MJ|J|kcal|cal|"
    r"MΩ|kΩ|Ω|"
    r"dB|ppm|ppb|ppt|rpm|bp|kb|Mb|Gb|"
    r"min|sec|ms|µs|μs|ns|ps|hr|hrs|h|s|"
    r"K|%"
)

# 科学单位正则：严格区分大小写（µM != mM, mL != ML）
UNIT_RE = re.compile(
    rf"(?:(?<=\d)|(?<=\s)|(?<=\()|(?<=\[)|(?<=^))({UNIT_CORE})(?=$|[\s)\],;:/·×•。，；：！？])"
)

# 数字（含负号/正号/小数/科学计数法）
NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_])([−\-+]?\d+(?:\.\d+)?(?:\s*[×xX]\s*10(?:\^\{?[−\-]?\d+\}?|[⁻−\-]?\d+|[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]+))?)"
)

OPERATORS_SET = set("<>≤≥=±≈≠×÷→←↔°·∓∝∞")
MULTI_OPS = ("<=", ">=", "!=", "+/-", "±")

EN_QUALIFIERS = [
    "non-significant",
    "not significant",
    "significantly",
    "significant",
    "approximately",
    "approximate",
    "approx.",
    "estimated",
    "preliminary",
    "putative",
    "predicted",
    "measured",
    "observed",
    "modeled",
    "modelled",
    "simulated",
    "calculated",
    "derived",
    "normalized",
    "normalised",
    "uncorrected",
    "corrected",
    "relative",
    "absolute",
    "nominal",
    "baseline",
    "control",
    "in vitro",
    "in vivo",
    "ex vivo",
    "in silico",
    "in situ",
    "ex situ",
    "dry weight",
    "wet weight",
    "fresh weight",
    "mean",
    "median",
    "SEM",
    "SD",
    "SE",
    "IQR",
    "CI",
    "FDR",
    "BH",
    "p-value",
    "a.u.",
    "arb. units",
    "wt%",
    "vol%",
    "w/v",
    "v/v",
]

ZH_QUALIFIERS = [
    "不显著",
    "非显著",
    "显著",
    "近似",
    "约",
    "估计",
    "初步",
    "预测",
    "实测",
    "观察",
    "观测",
    "模拟",
    "计算",
    "推导",
    "归一化",
    "未校正",
    "校正",
    "相对",
    "绝对",
    "标称",
    "基线",
    "对照",
    "体外",
    "体内",
    "离体",
    "原位",
    "异位",
    "干重",
    "湿重",
    "鲜重",
    "均值",
    "平均值",
    "中位数",
    "标准差",
    "标准误",
    "置信区间",
    "四分位距",
    "任意单位",
    "质量分数",
    "体积分数",
]

# 上下标抽取
SUP_SUB_UNICODE_RE = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ]+|[₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎]+")
SUP_SUB_TAG_RE = re.compile(r"<\s*(sup|sub)\s*>(.*?)<\s*/\s*\1\s*>", re.I | re.S)
SUP_SUB_LATEX_RE = re.compile(r"(\^|_)\{([^}]+)\}|(\^|_)([−\-+]?[0-9A-Za-z]+)")

STAT_CLAUSE_RE = re.compile(
    r"(?:\b[pqrtzF]\s*[<>≤≥=]\s*[−\-]?\d+(?:\.\d+)?|\bn\s*=\s*\d+|\bR[²2]\s*=\s*\d+(?:\.\d+)?|\b95%\s*CI\b|\bmean\s*[±]\s*SD\b|\bmean\s*\+/-\s*SD\b)",
    re.I,
)


def _norm_micro_for_equiv(s: str) -> str:
    """将 U+03BC (μ) 统一为 U+00B5 (µ) 仅用于语义等价对比；不影响 m/u 错误拦截！"""
    return s.replace("\u03bc", "\u00b5").replace("℃", "°C")


def _norm_script_item(kind: str, val: str) -> str:
    cleaned = val.translate(SUP_MAP).translate(SUB_MAP).replace("−", "-")
    return f"{kind}:{cleaned}"


def extract_scripts(text: str) -> List[str]:
    """抽取所有上下标结构，标准化为 ['sup:2', 'sub:2', ...]，以便区分 CO₂ 与 CO2！"""
    found: List[str] = []
    # 1. HTML 标签
    for m in SUP_SUB_TAG_RE.finditer(text):
        found.append(_norm_script_item(m.group(1).lower(), m.group(2).strip()))
    # 去除 HTML 后再扫 Unicode 与 LaTeX，防止重复
    no_html = SUP_SUB_TAG_RE.sub("", text)
    # 2. Unicode 上下标
    for m in SUP_SUB_UNICODE_RE.finditer(no_html):
        s = m.group(0)
        if any(c in "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ" for c in s):
            found.append(_norm_script_item("sup", s))
        else:
            found.append(_norm_script_item("sub", s))
    # 3. LaTeX / caret / underscore
    for m in SUP_SUB_LATEX_RE.finditer(no_html):
        op = m.group(1) or m.group(3)
        val = m.group(2) if m.group(2) is not None else m.group(4)
        kind = "sup" if op == "^" else "sub"
        found.append(_norm_script_item(kind, val))
    return sorted(found)


def extract_scientific_tokens(text: str) -> Dict[str, List[str]]:
    """提取文本中的科学要素用于零篡改/零遗漏硬校验。"""
    raw_nfc = normalize_nfc(text or "")
    plain = strip_markup_tags(raw_nfc)
    plain_no_micro_diff = _norm_micro_for_equiv(plain)

    # 1. 数字（区分 Unicode 负号与 ASCII 负号，统一负号符号以便校验数值本身，另存 raw_minus 风格）
    # 注意：不要把上标/下标数字（如 CO₂ 中的 2）与普通数值混在一起；先去 ^{...}/_{...} 再抽数字，上下标由 scripts 单独严格校验！
    plain_for_nums = re.sub(r"[\^_]\{[^}]*\}", "", plain_no_micro_diff)
    plain_for_nums = SUP_SUB_UNICODE_RE.sub("", plain_for_nums)
    numbers: List[str] = []
    for m in NUMBER_RE.finditer(plain_for_nums):
        num = m.group(1).replace("−", "-").replace(" ", "")
        numbers.append(num)

    # 2. 单位（严格保留大小写与词头 µ vs m）
    units = [_norm_micro_for_equiv(m.group(1)).replace(" ", "") for m in UNIT_RE.finditer(plain_no_micro_diff)]

    # 3. 希腊字母（保留 µ/μ 统一等价）
    greek = sorted({_norm_micro_for_equiv(ch) for ch in plain_no_micro_diff if ch in GREEK_ALL})

    # 4. 关键运算符（区分正负/不等/乘除/度/箭头；ASCII - 不算作有效数学负号除非前面紧邻数字校验）
    ops_list: List[str] = []
    for ch in plain_no_micro_diff:
        if ch in OPERATORS_SET:
            ops_list.append(ch)
    if "<=" in plain_no_micro_diff:
        ops_list.append("<=")
    if ">=" in plain_no_micro_diff:
        ops_list.append(">=")
    if "!=" in plain_no_micro_diff:
        ops_list.append("!=")
    if "+/-" in plain_no_micro_diff:
        ops_list.append("+/-")
    # 单独把 '−' (U+2212) 作为符号记录；保留数量
    operators = sorted(ops_list)
    minus_signs = plain_no_micro_diff.count("−")

    # 5. 上下标
    scripts = extract_scripts(raw_nfc)

    # 6. 统计短语
    stat_clauses = [collapse_ws(m.group(0)).lower() for m in STAT_CLAUSE_RE.finditer(plain_no_micro_diff)]

    # 7. 科学限定语（保留长词优先，防止重复误判如 non-significant vs significant）
    qualifiers: List[str] = []
    low = plain_no_micro_diff.lower()
    masked_en = low
    for q in EN_QUALIFIERS:
        ql = q.lower()
        if re.match(r"^[a-z]", ql) and re.search(r"[a-z]$", ql):
            pat = rf"(?<![a-z]){re.escape(ql)}(?![a-z])"
        else:
            pat = re.escape(ql)
        if re.search(pat, masked_en):
            qualifiers.append(ql)
            masked_en = re.sub(pat, " " * len(ql), masked_en)

    masked_zh = plain_no_micro_diff
    for q in ZH_QUALIFIERS:
        if q in masked_zh:
            qualifiers.append(q)
            masked_zh = masked_zh.replace(q, " " * len(q))

    # 8. 负号敏感的数字（用于拦截 -2.5 -> 2.5 或 −2.5 -> +2.5）
    signed_numbers = sorted(numbers)

    return {
        "numbers": signed_numbers,
        "units": sorted(units),
        "greek": greek,
        "operators": operators,
        "minus_count": [str(minus_signs)] if minus_signs else [],
        "scripts": scripts,
        "stat_clauses": sorted(stat_clauses),
        "qualifiers": sorted(set(qualifiers)),
    }


def _multiset_diff(expected: Sequence[str], actual: Sequence[str]) -> Tuple[List[str], List[str]]:
    """返回 (missing, extra) 多重集合差异。"""
    from collections import Counter

    ce = Counter(expected)
    ca = Counter(actual)
    missing: List[str] = []
    extra: List[str] = []
    for k, v in sorted(ce.items()):
        if ca.get(k, 0) < v:
            missing.extend([k] * (v - ca.get(k, 0)))
    for k, v in sorted(ca.items()):
        if ce.get(k, 0) < v:
            extra.extend([k] * (v - ce.get(k, 0)))
    return missing, extra


def compare_scientific_tokens(expected_text: str, actual_text: str) -> Dict[str, Any]:
    """逐项对比目标文本与实测文本的科学 token（严防漏掉任何数字/单位/上下标/符号/限定语）。"""
    et = extract_scientific_tokens(expected_text)
    at = extract_scientific_tokens(actual_text)
    diffs: Dict[str, Dict[str, List[str]]] = {}
    ok = True
    for key in ("numbers", "units", "greek", "operators", "scripts", "stat_clauses", "qualifiers"):
        miss, extra = _multiset_diff(et[key], at[key])
        if miss or extra:
            ok = False
            diffs[key] = {"missing": miss, "extra": extra}
    # 负号风格警告：若 expected 用 '−' 而 actual 改为 ASCII '-'，数字相同但仍提示符号精度
    minus_style_ok = et["minus_count"] == at["minus_count"]
    return {
        "ok": ok,
        "diffs": diffs,
        "minus_style_ok": minus_style_ok,
        "expected": et,
        "actual": at,
    }


# ---------- result.json 契约解析与初始化 ----------


def extract_output_contract_keys(case_data: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    """返回 (required_field_keys, required_file_keys)。"""
    oc = case_data.get("output_contract")
    field_keys: List[str] = []
    file_keys: List[str] = []
    if not oc:
        return field_keys, file_keys

    if isinstance(oc, dict):
        for k in ("required_fields", "fields", "keys", "metadata_fields"):
            v = oc.get(k)
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        field_keys.append(item)
                    elif isinstance(item, dict) and item.get("name"):
                        field_keys.append(str(item["name"]))
            elif isinstance(v, dict):
                field_keys.extend(str(name) for name in v.keys())
        for k in ("required_files", "files", "artifacts", "outputs"):
            v = oc.get(k)
            if isinstance(v, list):
                for item in v:
                    if isinstance(item, str):
                        file_keys.append(item)
                    elif isinstance(item, dict):
                        nm = item.get("path") or item.get("name") or item.get("key")
                        if nm:
                            file_keys.append(str(nm))
            elif isinstance(v, dict):
                field_keys.extend(str(name) for name in v.keys())
        # 如果 output_contract 本身是 {field_name: type_or_desc} 的直接字典
        reserved = {
            "required_fields", "fields", "keys", "metadata_fields",
            "required_files", "files", "artifacts", "outputs",
            "description", "version", "notes", "format",
        }
        for k in oc.keys():
            if k not in reserved:
                field_keys.append(str(k))
    elif isinstance(oc, list):
        for item in oc:
            if isinstance(item, str):
                field_keys.append(item)
            elif isinstance(item, dict):
                nm = item.get("key") or item.get("name") or item.get("field")
                if nm:
                    field_keys.append(str(nm))

    # 保序去重
    def _dedup(seq: List[str]) -> List[str]:
        seen = set()
        out = []
        for x in seq:
            if x not in seen:
                seen.add(x)
                out.append(x)
        return out

    return _dedup(field_keys), _dedup(file_keys)


def build_safe_result_json(
    case_data: Dict[str, Any],
    status: str = "partial",
    target_language: str = "unspecified",
    artifacts: Optional[Dict[str, Any]] = None,
    uncertainty: Optional[List[str]] = None,
    limitations: Optional[List[str]] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """构建诚实的 result.json，保留原始 case_id 并补齐 output_contract 全部键。"""
    case_id = case_data.get("case_id", case_data.get("id", "unknown_case"))
    field_keys, file_keys = extract_output_contract_keys(case_data)

    result: Dict[str, Any] = {
        "case_id": case_id,
        "skill": "bilingual-figure-text-correction",
        "status": status,
        "target_language": target_language,
        "generated_languages": [],
        "artifacts": dict(artifacts or {}),
        "required_files": file_keys,
        "uncertainty": list(uncertainty or []),
        "limitations": list(limitations or []),
        "verification_status": "not_run",
    }
    # 保证 output_contract 中每个要求的键都存在（未生成时诚实置为 None 或空列表）
    for key in field_keys:
        if key not in result:
            result[key] = None
    if extra:
        for k, v in extra.items():
            if k == "case_id":
                # 严禁覆盖原始 case_id
                continue
            result[k] = v
    return result


# ---------- SVG 规范化非文本结构哈希（确保非目标图形零改动） ----------

_SVG_TEXT_TAGS = {"text", "tspan", "textPath", "title", "desc", "metadata"}


def _local_svg_tag(tag: str) -> str:
    return tag.split("}", 1)[-1] if "}" in tag else tag


def _canonicalize_svg_nontext_elem(elem: ET.Element) -> Optional[Any]:
    tag = _local_svg_tag(elem.tag)
    if tag in _SVG_TEXT_TAGS:
        return None
    attrs: List[Tuple[str, str]] = []
    for k, v in sorted(elem.attrib.items()):
        lk = _local_svg_tag(k)
        # 仅忽略純排版空白差异，严格保留 d/points/x/y/cx/cy/r/rx/ry/fill/stroke/transform/opacity/marker 等所有图形属性
        attrs.append((lk, re.sub(r"\s+", " ", str(v).strip())))
    children = []
    for child in elem:
        c = _canonicalize_svg_nontext_elem(child)
        if c is not None:
            children.append(c)
    return [tag, attrs, children]


def canonical_svg_nontext_hash(svg_text: str) -> str:
    """对 SVG 中全部非文本图形节点（结构、坐标、颜色、样式、箭头等）计算规范化 SHA-256。"""
    root = ET.fromstring(svg_text)
    struct_obj = _canonicalize_svg_nontext_elem(root)
    payload = json.dumps(struct_obj, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def extract_svg_text_nodes(svg_text: str) -> List[Dict[str, Any]]:
    """读取 SVG 所有 <text> 节点的文本内容（还原 baseline-shift 上下标标记以便核验）。"""
    root = ET.fromstring(svg_text)
    nodes: List[Dict[str, Any]] = []
    for elem in root.iter():
        if _local_svg_tag(elem.tag) != "text":
            continue
        # 跳过纯容器嵌套（极少见）
        parts: List[str] = []
        lines: List[str] = []
        cur_line: List[str] = []
        if elem.text:
            parts.append(elem.text)
            cur_line.append(elem.text)
        for child in elem:
            ctag = _local_svg_tag(child.tag)
            ctext = "".join(child.itertext())
            if ctag == "tspan":
                dy = child.attrib.get("dy")
                is_new_line = False
                if child.attrib.get("data-newline") == "1":
                    is_new_line = True
                elif dy and child.attrib.get("baseline-shift") not in ("super", "sub"):
                    try:
                        if float(re.sub(r"[a-zA-Z%]+", "", dy)) > 0 and cur_line:
                            is_new_line = True
                    except ValueError:
                        pass
                if is_new_line:
                    lines.append("".join(cur_line))
                    cur_line = []
                bshift = (child.attrib.get("baseline-shift") or "").lower()
                if bshift == "super":
                    seg = f"<sup>{ctext}</sup>"
                elif bshift == "sub":
                    seg = f"<sub>{ctext}</sub>"
                else:
                    seg = ctext
                parts.append(seg)
                cur_line.append(seg)
            else:
                parts.append(ctext)
                cur_line.append(ctext)
            if child.tail:
                parts.append(child.tail)
                cur_line.append(child.tail)
        if cur_line:
            lines.append("".join(cur_line))
        full_text = "\n".join(ln.strip() for ln in lines if ln.strip()) if len(lines) > 1 else "".join(parts).strip()
        nodes.append(
            {
                "id": elem.attrib.get("id") or elem.attrib.get("data-label-id") or "",
                "text": full_text,
                "plain_text": strip_markup_tags(full_text),
                "x": elem.attrib.get("x"),
                "y": elem.attrib.get("y"),
                "font_size": elem.attrib.get("font-size"),
                "font_family": elem.attrib.get("font-family"),
            }
        )
    return nodes

